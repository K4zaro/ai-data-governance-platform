"""Maszyna stanów wniosku o dostęp (FR-4.2, ADR-05, IAP-19).

Kolejność etapów: Właściciel → Steward → Compliance → IOD. Etap IOD jest tylko
wtedy, gdy wersja zbioru ma `contains_pii`. Na każdym etapie recenzent może
zatwierdzić, odrzucić albo zwrócić wniosek do poprawy.

Uprawnienia (strona „Role systemowe i uprawnienia (RBAC)”):
- etap Właściciela i Stewarda: osoba przypisana do zbioru, która nadal ma
  odpowiednią rolę globalną; Administrator nie ma obejścia;
- etap Compliance i IOD: osoba w grupie COMPLIANCE_OFFICER albo DPO. Sprawdzamy
  samą grupę, bez `has_any_role`, żeby superuser nie przechodził automatycznie;
- nikt nie decyduje o własnym wniosku, także superuser.

Zwrócony wniosek (RETURNED) wnioskodawca poprawia i składa ponownie; wraca on wtedy do
etapu Właściciela, a nie do etapu, który go zwrócił („Modele Danych”, zasada 5).
"""

from __future__ import annotations

from django.db import transaction

from apps.accounts.permissions import has_any_role
from apps.accounts.roles import Role
from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event
from apps.catalog.models import DatasetAssignment
from apps.compliance.models import AIRiskAssessment, RiskLevel
from apps.compliance.risk import classify_risk

from .audit import decision_audit_state, request_audit_state
from .models import AccessRequest, ApprovalDecision
from .services import (
    VERSION_UNAVAILABLE_MESSAGE,
    AccessRequestError,
    ensure_future_date,
    record_auto_rejection,
    requestable_versions,
)

State = AccessRequest.State
Stage = ApprovalDecision.Stage
Decision = ApprovalDecision.Decision

STAGE_BY_STATE = {
    State.OWNER_REVIEW: Stage.OWNER,
    State.STEWARD_REVIEW: Stage.STEWARD,
    State.COMPLIANCE_REVIEW: Stage.COMPLIANCE,
    State.DPO_REVIEW: Stage.DPO,
}

# Etapy zatwierdzane przez osobę przypisaną do zbioru: rola przy zbiorze i rola globalna.
_ASSIGNED_STAGES = {
    Stage.OWNER: (DatasetAssignment.Role.OWNER, Role.DATA_OWNER),
    Stage.STEWARD: (DatasetAssignment.Role.STEWARD, Role.DATA_STEWARD),
}
# Etapy zatwierdzane przez dowolną osobę z rolą globalną.
_ROLE_STAGES = {
    Stage.COMPLIANCE: Role.COMPLIANCE_OFFICER,
    Stage.DPO: Role.DPO,
}


class WorkflowError(Exception):
    """Naruszenie reguły procesu; komunikat jest pokazywany użytkownikowi."""


class TransitionError(WorkflowError):
    """Niedozwolone przejście między stanami wniosku."""


class DecisionPermissionError(WorkflowError):
    """Użytkownik nie może podjąć decyzji na tym etapie (403)."""


def stage_for(state: str) -> str | None:
    """Etap, na którym wniosek czeka na decyzję; None dla stanów bez decyzji."""
    return STAGE_BY_STATE.get(state)


def next_state(access_request: AccessRequest, decision: str) -> str:
    """Stan po decyzji. Rzuca TransitionError, gdy wniosek nie czeka na decyzję."""
    stage = stage_for(access_request.state)
    if stage is None:
        label = State(access_request.state).label
        raise TransitionError(f"Wniosek w stanie „{label}” nie czeka na decyzję.")
    if decision == Decision.REJECT:
        return State.REJECTED
    if decision == Decision.RETURN:
        return State.RETURNED
    if decision != Decision.APPROVE:
        raise TransitionError("Nieznany rodzaj decyzji.")
    if stage == Stage.OWNER:
        return State.STEWARD_REVIEW
    if stage == Stage.STEWARD:
        return State.COMPLIANCE_REVIEW
    if stage == Stage.COMPLIANCE and access_request.dataset_version.contains_pii:
        return State.DPO_REVIEW
    return State.APPROVED


def _in_group(user, role: Role) -> bool:
    return user.groups.filter(name=role.value).exists()


def _is_assigned_reviewer(user, access_request: AccessRequest, stage: str) -> bool:
    """Osoba przypisana do zbioru w roli z danego etapu, która nadal ma odpowiednią rolę globalną."""
    assignment_role, global_role = _ASSIGNED_STAGES[stage]
    return _in_group(user, global_role) and DatasetAssignment.objects.filter(
        dataset_id=access_request.dataset_version.dataset_id,
        user=user,
        role=assignment_role,
    ).exists()


def can_view(user, access_request: AccessRequest) -> bool:
    """Czy użytkownik może otworzyć kartę wniosku.

    Widzi ją składający, Właściciel i Steward przypisani do zbioru oraz role
    Compliance, IOD i Administrator, które nie są przypisywane do zbiorów.
    """
    if not user.is_authenticated or not user.is_active:
        return False
    if access_request.requester_id == user.pk:
        return True
    if has_any_role(user, Role.COMPLIANCE_OFFICER, Role.DPO, Role.ADMIN):
        return True
    return any(_is_assigned_reviewer(user, access_request, stage) for stage in _ASSIGNED_STAGES)


def can_decide(user, access_request: AccessRequest) -> bool:
    """Czy użytkownik może teraz podjąć decyzję o wniosku."""
    if not user.is_authenticated or not user.is_active:
        return False
    # Rozdział obowiązków: sprawdzane przed rolami, także dla superusera.
    if access_request.requester_id == user.pk:
        return False
    stage = stage_for(access_request.state)
    if stage is None:
        return False
    if stage in _ASSIGNED_STAGES:
        return _is_assigned_reviewer(user, access_request, stage)
    return _in_group(user, _ROLE_STAGES[stage])


def decide(
    access_request: AccessRequest,
    *,
    user,
    decision: str,
    justification: str,
    expected_state: str,
    http_request=None,
) -> ApprovalDecision:
    """Zapisz decyzję, zmień stan wniosku i dodaj wpis do audit logu.

    `expected_state` to stan, który użytkownik widział w formularzu. Jeśli wniosek
    zmienił stan w międzyczasie, decyzja jest odrzucana, żeby jedno kliknięcie nie
    zatwierdziło kolejnego etapu.
    """
    with transaction.atomic():
        locked = (
            AccessRequest.objects.select_for_update(of=("self",))
            .select_related("dataset_version")
            .get(pk=access_request.pk)
        )
        if locked.state != expected_state:
            raise TransitionError(
                "Wniosek zmienił stan od otwarcia strony. Odśwież kartę wniosku."
            )
        new_state = next_state(locked, decision)
        if locked.requester_id == user.pk:
            raise DecisionPermissionError("Nie możesz podjąć decyzji o własnym wniosku.")
        if not can_decide(user, locked):
            raise DecisionPermissionError("Nie możesz podjąć decyzji na tym etapie wniosku.")
        if not (justification or "").strip():
            raise WorkflowError("Uzasadnienie decyzji jest wymagane.")

        before = request_audit_state(locked)
        approval = ApprovalDecision.objects.create(
            request=locked,
            stage=stage_for(locked.state),
            reviewer=user,
            decision=decision,
            justification=justification,
        )
        locked.state = new_state
        locked.save(update_fields=["state"])
        log_audit_event(
            action=AuditAction.APPROVAL_DECISION_MADE,
            object_type="access_request",
            object_id=locked.pk,
            actor=user,
            request=http_request,
            before=before,
            after={**request_audit_state(locked), "decision": decision_audit_state(approval)},
        )
    access_request.state = new_state
    return approval


def can_resubmit(user, access_request: AccessRequest) -> bool:
    """Czy użytkownik może poprawić i ponownie złożyć wniosek."""
    return (
        user.is_authenticated
        and user.is_active
        and access_request.requester_id == user.pk
        and access_request.state == State.RETURNED
    )


def resubmit(
    access_request: AccessRequest,
    *,
    user,
    ai_project_name: str,
    purpose: str,
    valid_until,
    answers: dict,
    http_request=None,
) -> AccessRequest:
    """Ponowne złożenie zwróconego wniosku z poprawkami i nowym kwestionariuszem.

    Wniosek wraca do OWNER_REVIEW. Klasa ryzyka jest liczona od nowa; przy klasie
    UNACCEPTABLE wniosek jest od razu odrzucany, tak jak przy pierwszym złożeniu (IAP-18).
    Wersja zbioru musi nadal być dostępna do wnioskowania (zbiór ACTIVE, wersja DONE).
    """
    ensure_future_date(valid_until)
    risk_level = classify_risk(answers)

    with transaction.atomic():
        locked = AccessRequest.objects.select_for_update(of=("self",)).get(pk=access_request.pk)
        if locked.requester_id != user.pk:
            raise DecisionPermissionError("Ponownie złożyć wniosek może tylko wnioskodawca.")
        if locked.state != State.RETURNED:
            raise TransitionError("Ponownie złożyć można tylko wniosek zwrócony do poprawy.")
        version_available = (
            requestable_versions()
            .select_for_update(of=("self", "dataset"))
            .filter(pk=locked.dataset_version_id)
            .exists()
        )
        if not version_available:
            raise AccessRequestError(VERSION_UNAVAILABLE_MESSAGE)

        before = request_audit_state(locked)
        rejected = risk_level == RiskLevel.UNACCEPTABLE
        locked.ai_project_name = ai_project_name
        locked.purpose = purpose
        locked.valid_until = valid_until
        locked.state = State.REJECTED if rejected else State.OWNER_REVIEW
        locked.save(update_fields=["ai_project_name", "purpose", "valid_until", "state"])
        AIRiskAssessment.objects.update_or_create(
            request=locked, defaults={"answers": answers, "risk_level": risk_level}
        )
        locked = AccessRequest.objects.select_related("risk_assessment").get(pk=locked.pk)
        log_audit_event(
            action=AuditAction.ACCESS_REQUEST_SUBMITTED,
            object_type="access_request",
            object_id=locked.pk,
            actor=user,
            request=http_request,
            before=before,
            after=request_audit_state(locked),
        )
        if rejected:
            record_auto_rejection(locked, risk_level, request=http_request)
    return locked
