"""Reguły biznesowe katalogu: przypisania Właścicieli i Stewardów (FR-1.4)."""

from __future__ import annotations

from django.db import IntegrityError, transaction

from apps.accounts.permissions import has_any_role
from apps.accounts.roles import Role
from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event

from .models import Dataset, DatasetAssignment

# Rola przy zbiorze -> grupa (rola globalna), w której musi być przypisywana osoba.
REQUIRED_GROUP = {
    DatasetAssignment.Role.OWNER: Role.DATA_OWNER,
    DatasetAssignment.Role.STEWARD: Role.DATA_STEWARD,
}


class CatalogRuleError(Exception):
    """Naruszenie reguły katalogu; komunikat jest pokazywany użytkownikowi."""


def can_manage_assignments(user, dataset: Dataset) -> bool:
    """Przypisaniami zarządza Administrator albo Właściciel przypisany do tego zbioru."""
    if not user.is_authenticated or not user.is_active:
        return False
    if has_any_role(user, Role.ADMIN):
        return True
    return dataset.assignments.filter(user=user, role=DatasetAssignment.Role.OWNER).exists()


def is_steward_or_admin(user, dataset: Dataset) -> bool:
    """Administrator albo Steward przypisany do tego zbioru (klasyfikacja, ustawienia oceny)."""
    if not user.is_authenticated or not user.is_active:
        return False
    if has_any_role(user, Role.ADMIN):
        return True
    return dataset.assignments.filter(user=user, role=DatasetAssignment.Role.STEWARD).exists()


def missing_roles(dataset: Dataset) -> list[str]:
    """Role przy zbiorze, których brakuje do aktywacji (puste = można aktywować)."""
    present = set(dataset.assignments.values_list("role", flat=True))
    return [role for role in DatasetAssignment.Role.values if role not in present]


def _audit_payload(assignment: DatasetAssignment, change: str) -> dict:
    # Tylko identyfikatory: audit log odrzuca dane osobowe (NFR-1, NFR-2).
    return {
        "dataset_id": str(assignment.dataset_id),
        "user_id": assignment.user_id,
        "role": assignment.role,
        "change": change,
    }


def assign_user(dataset: Dataset, user, role: str, *, by, request=None) -> DatasetAssignment:
    if role not in DatasetAssignment.Role.values:
        raise CatalogRuleError("Nieznana rola przy zbiorze.")
    if not user.is_active:
        raise CatalogRuleError("Nie można przypisać nieaktywnego konta.")
    required = REQUIRED_GROUP[role]
    if not user.groups.filter(name=required.value).exists():
        label = DatasetAssignment.Role(role).label
        raise CatalogRuleError(
            f"Użytkownik {user.username} nie ma roli {required.value}, "
            f"więc nie może zostać przypisany jako {label}."
        )

    try:
        with transaction.atomic():
            assignment = DatasetAssignment.objects.create(
                dataset=dataset, user=user, role=role, assigned_by=by
            )
            log_audit_event(
                action=AuditAction.ASSIGNMENT_CHANGED,
                object_type="dataset",
                object_id=dataset.pk,
                actor=by,
                request=request,
                after=_audit_payload(assignment, "added"),
            )
    except IntegrityError as exc:
        raise CatalogRuleError("Ta osoba ma już tę rolę przy tym zbiorze.") from exc
    return assignment


def remove_assignment(assignment: DatasetAssignment, *, by, request=None) -> None:
    with transaction.atomic():
        # Blokada wiersza zbioru: dwa równoległe usunięcia nie mogą zostawić
        # zbioru bez Właściciela (ani aktywnego zbioru bez Stewarda).
        dataset = Dataset.objects.select_for_update().get(pk=assignment.dataset_id)
        is_last = dataset.assignments.filter(role=assignment.role).count() <= 1
        if is_last and assignment.role == DatasetAssignment.Role.OWNER:
            # IAP-82: w każdym statusie, także dla Administratora i usuwania samego siebie.
            # Bez Właściciela zbiorem mógłby zarządzać już tylko Administrator.
            raise CatalogRuleError(
                "Zbiór musi mieć co najmniej jednego Właściciela danych. "
                "Najpierw przypisz nowego Właściciela, potem usuń obecnego."
            )
        if is_last and dataset.status == Dataset.Status.ACTIVE:
            label = DatasetAssignment.Role(assignment.role).label
            raise CatalogRuleError(
                f"Aktywny zbiór musi mieć co najmniej jedną osobę w roli {label}. "
                "Najpierw przypisz kogoś innego."
            )
        before = _audit_payload(assignment, "removed")
        assignment.delete()
        log_audit_event(
            action=AuditAction.ASSIGNMENT_CHANGED,
            object_type="dataset",
            object_id=dataset.pk,
            actor=by,
            request=request,
            before=before,
        )


def activate_dataset(dataset: Dataset, *, by, request=None) -> Dataset:
    with transaction.atomic():
        dataset = Dataset.objects.select_for_update().get(pk=dataset.pk)
        if dataset.status != Dataset.Status.DRAFT:
            raise CatalogRuleError("Aktywować można tylko zbiór w statusie Szkic.")
        missing = missing_roles(dataset)
        if missing:
            labels = ", ".join(DatasetAssignment.Role(r).label for r in missing)
            raise CatalogRuleError(f"Nie można aktywować zbioru. Brakuje: {labels}.")
        before = {"status": dataset.status}
        dataset.status = Dataset.Status.ACTIVE
        dataset.save(update_fields=["status"])
        log_audit_event(
            action=AuditAction.DATASET_STATUS_CHANGED,
            object_type="dataset",
            object_id=dataset.pk,
            actor=by,
            request=request,
            before=before,
            after={"status": dataset.status},
        )
    return dataset
