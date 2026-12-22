"""Składanie wniosku o dostęp do wersji zbioru (IAP-18 / FR-4.1).

Wniosek, ocena ryzyka, ewentualna decyzja automatyczna i wpisy audit logu powstają
w jednej transakcji: albo jest cały zapis, albo nic. Klasę ryzyka liczy serwis z odpowiedzi
kwestionariusza (a nie przyjmuje jej od wołającego), żeby nie dało się jej podstawić.
"""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import get_client_ip, log_audit_event
from apps.catalog.models import Dataset, DatasetVersion
from apps.compliance.models import AIRiskAssessment, RiskLevel
from apps.compliance.risk import classify_risk

from .audit import decision_audit_state, request_audit_state
from .models import AccessRequest, ApprovalDecision

PAST_DATE_MESSAGE = "Okres ważności musi kończyć się w przyszłości."
VERSION_UNAVAILABLE_MESSAGE = (
    "Wniosek można złożyć tylko dla przetworzonej wersji aktywnego zbioru."
)


class AccessRequestError(ValueError):
    """Wniosek nie spełnia warunków złożenia (dane po stronie użytkownika)."""


def requestable_versions():
    """Wersje, o dostęp do których można wnioskować: zbiór ACTIVE, wersja DONE."""
    return DatasetVersion.objects.filter(
        dataset__status=Dataset.Status.ACTIVE,
        processing_status=DatasetVersion.ProcessingStatus.DONE,
    ).select_related("dataset")


def ensure_future_date(valid_until):
    """Okres ważności musi być po dzisiejszej dacie (dziś już odrzucamy)."""
    if valid_until <= timezone.localdate():
        raise AccessRequestError(PAST_DATE_MESSAGE)


def _auto_rejection_text(risk_level: str) -> str:
    """Stałe uzasadnienie systemowe: bez treści wpisanej przez użytkownika."""
    label = RiskLevel(risk_level).label
    return (
        f"Odrzucenie automatyczne: kwestionariusz ryzyka wskazał klasę „{label}” "
        "(praktyka zakazana przez AI Act, art. 5)."
    )


def record_auto_rejection(access_request: AccessRequest, risk_level: str, *, request=None):
    """Zapisz decyzję systemu dla wniosku odrzuconego z powodu klasy ryzyka.

    Decyzja nie ma oceniającego (`reviewer` NULL), a wpis audit logu nie ma aktora.
    Wpis ma ten sam kształt co decyzja recenzenta (`transitions.decide`): obiektem jest
    wniosek, a decyzja jest zagnieżdżona w `after`. Wołać w transakcji zapisu wniosku.
    """
    decision = ApprovalDecision.objects.create(
        request=access_request,
        stage=ApprovalDecision.Stage.OWNER,
        reviewer=None,  # decyzja systemu: wnioskodawca nie decyduje o własnym wniosku
        decision=ApprovalDecision.Decision.REJECT,
        justification=_auto_rejection_text(risk_level),
    )
    log_audit_event(
        action=AuditAction.APPROVAL_DECISION_MADE,
        object_type="access_request",
        object_id=access_request.pk,
        actor=None,
        ip=get_client_ip(request),
        after={**request_audit_state(access_request), "decision": decision_audit_state(decision)},
    )
    return decision


def submit_access_request(
    *,
    requester,
    dataset_version: DatasetVersion,
    ai_project_name: str,
    purpose: str,
    valid_until,
    answers: dict,
    request=None,
) -> AccessRequest:
    ensure_future_date(valid_until)
    risk_level = classify_risk(answers)

    with transaction.atomic():
        # Blokada wersji i zbioru: stan sprawdzamy ponownie, bo mógł się zmienić po wyświetleniu formularza.
        locked = (
            requestable_versions()
            .select_for_update(of=("self", "dataset"))
            .filter(pk=dataset_version.pk)
            .first()
        )
        if locked is None:
            raise AccessRequestError(VERSION_UNAVAILABLE_MESSAGE)

        rejected = risk_level == RiskLevel.UNACCEPTABLE
        access_request = AccessRequest.objects.create(
            dataset_version=locked,
            requester=requester,
            ai_project_name=ai_project_name,
            purpose=purpose,
            valid_until=valid_until,
            state=AccessRequest.State.REJECTED if rejected else AccessRequest.State.OWNER_REVIEW,
        )
        AIRiskAssessment.objects.create(
            request=access_request, answers=answers, risk_level=risk_level
        )
        log_audit_event(
            action=AuditAction.ACCESS_REQUEST_SUBMITTED,
            object_type="access_request",
            object_id=access_request.pk,
            actor=requester,
            request=request,
            after=request_audit_state(access_request),
        )
        if rejected:
            record_auto_rejection(access_request, risk_level, request=request)
    return access_request
