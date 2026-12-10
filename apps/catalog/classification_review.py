"""Ręczna korekta klasyfikacji kolumny przez Stewarda (IAP-83 / FR-1.3).

Zmiana ustawia ``classified_by=MANUAL``, przelicza ``contains_pii`` wersji i zapisuje wpis
w audit logu (stan przed i po: identyfikator kolumny, klasyfikacja, classified_by; bez wartości
z pliku). Ręczny wybór przetrwa ponowne profilowanie tej samej wersji (patrz ``tasks.py``).
"""
from __future__ import annotations

from django.db import transaction

from apps.accounts.permissions import has_any_role
from apps.accounts.roles import Role
from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event

from .assignments import CatalogRuleError
from .models import Dataset, DatasetAssignment, DatasetColumn, DatasetVersion

PERSONAL_DATA = frozenset({DatasetColumn.Classification.PII, DatasetColumn.Classification.SENSITIVE})


def can_classify(user, dataset: Dataset) -> bool:
    """Klasyfikację zmienia Administrator albo Steward przypisany do tego zbioru."""
    if not user.is_authenticated or not user.is_active:
        return False
    if has_any_role(user, Role.ADMIN):
        return True
    return dataset.assignments.filter(user=user, role=DatasetAssignment.Role.STEWARD).exists()


def sync_contains_pii(version_id: int) -> bool:
    """Ustawia ``contains_pii`` wersji: true, gdy jakakolwiek kolumna to PII albo SENSITIVE."""
    contains_pii = DatasetColumn.objects.filter(
        version_id=version_id, classification__in=PERSONAL_DATA
    ).exists()
    DatasetVersion.objects.filter(pk=version_id).update(contains_pii=contains_pii)
    return contains_pii


def _audit_state(column: DatasetColumn) -> dict:
    # Tylko identyfikatory i etykiety: audit log odrzuca dane osobowe (NFR-1, NFR-2).
    return {
        "column_id": column.pk,
        "version_id": column.version_id,
        "classification": column.classification,
        "classified_by": column.classified_by,
    }


def change_column_classification(
    column: DatasetColumn, new_classification: str, *, by, request=None
) -> bool:
    """Zmienia klasyfikację kolumny ręcznie. Zwraca False, gdy nic się nie zmieniło."""
    if new_classification not in DatasetColumn.Classification.values:
        raise CatalogRuleError("Nieznana klasyfikacja kolumny.")

    with transaction.atomic():
        # Blokada wiersza wersji: nie zmieniamy kolumn równolegle z profilowaniem (tasks.py).
        version = DatasetVersion.objects.select_for_update().get(pk=column.version_id)
        if version.processing_status != DatasetVersion.ProcessingStatus.DONE:
            raise CatalogRuleError(
                "Klasyfikację można zmienić dopiero po zakończeniu przetwarzania wersji."
            )
        try:
            column = DatasetColumn.objects.select_for_update().get(pk=column.pk, version=version)
        except DatasetColumn.DoesNotExist:
            raise CatalogRuleError("Ta kolumna już nie istnieje.") from None

        manual = DatasetColumn.ClassifiedBy.MANUAL
        if column.classification == new_classification and column.classified_by == manual:
            return False

        before = _audit_state(column)
        column.classification = new_classification
        column.classified_by = manual
        column.detection_confidence = None  # pewność dotyczy detekcji automatycznej
        column.save(update_fields=["classification", "classified_by", "detection_confidence"])
        sync_contains_pii(version.pk)
        log_audit_event(
            action=AuditAction.CLASSIFICATION_CHANGED,
            object_type="dataset_column",
            object_id=column.pk,
            actor=by,
            request=request,
            before=before,
            after=_audit_state(column),
        )
    return True
