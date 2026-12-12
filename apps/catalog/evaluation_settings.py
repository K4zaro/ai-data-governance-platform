"""Ustawienia oceny zbioru: SLA odświeżania i klucz unikalności (IAP-88 / FR-2.1).

SLA puste (NULL) oznacza, że aktualność jest nieoceniona. Pusty klucz oznacza, że
unikalność liczona jest po całym wierszu (strona „Reguły Wyliczania Jakości”).
Ocena jakości (IAP-87) bierze klucz przez ``uniqueness_key``.
Do audit logu trafia stan przed i po: SLA oraz nazwy kolumn klucza (metadane, bez
wartości z pliku).
"""

from __future__ import annotations

from django.db import transaction

from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event

from .assignments import is_steward_or_admin
from .models import Dataset, DatasetVersion


def can_edit_evaluation_settings(user, dataset: Dataset) -> bool:
    """Ustawienia oceny zmienia Administrator albo Steward przypisany do tego zbioru."""
    return is_steward_or_admin(user, dataset)


def uniqueness_key(dataset: Dataset, columns) -> list[str] | None:
    """Kolumny, po których ocena liczy unikalność wersji o podanych kolumnach.

    Pusty klucz: wszystkie kolumny (cały wiersz). Gdy którejś kolumny klucza nie ma
    w wersji, zwraca None: unikalność jest wtedy nieoceniona, zamiast po cichu liczyć
    ją po innym kluczu niż ustawił Steward.
    """
    if not dataset.key_columns:
        return list(columns)
    if any(name not in columns for name in dataset.key_columns):
        return None
    return list(dataset.key_columns)


def latest_processed_version(dataset: Dataset) -> DatasetVersion | None:
    """Najnowsza wersja z zakończonym profilowaniem; z niej pochodzą kolumny do wyboru klucza."""
    return (
        dataset.versions.filter(processing_status=DatasetVersion.ProcessingStatus.DONE)
        .order_by("-version_no")
        .first()
    )


def available_key_columns(version: DatasetVersion | None) -> list[str]:
    """Nazwy kolumn wersji w kolejności z pliku."""
    if version is None:
        return []
    return list(version.columns.order_by("pk").values_list("name", flat=True))


def _audit_state(dataset: Dataset) -> dict:
    return {
        "refresh_sla_days": dataset.refresh_sla_days,
        "key_columns": list(dataset.key_columns),
    }


def update_evaluation_settings(
    dataset: Dataset,
    *,
    refresh_sla_days: int | None,
    key_columns: list[str] | None,
    by,
    request=None,
) -> bool:
    """Zapisuje SLA i klucz. ``key_columns=None`` zostawia klucz bez zmian.

    Zwraca False, gdy nic się nie zmieniło (wtedy nie ma też wpisu w audit logu).
    """
    with transaction.atomic():
        dataset = Dataset.objects.select_for_update().get(pk=dataset.pk)
        before = _audit_state(dataset)
        dataset.refresh_sla_days = refresh_sla_days
        if key_columns is not None:
            dataset.key_columns = list(key_columns)
        after = _audit_state(dataset)
        if after == before:
            return False
        editable = {"refresh_sla_days", "key_columns"}
        dataset.clean_fields(exclude={f.name for f in Dataset._meta.fields} - editable)
        dataset.save(update_fields=["refresh_sla_days", "key_columns"])
        log_audit_event(
            action=AuditAction.EVALUATION_SETTINGS_CHANGED,
            object_type="dataset",
            object_id=dataset.pk,
            actor=by,
            request=request,
            before=before,
            after=after,
        )
    return True
