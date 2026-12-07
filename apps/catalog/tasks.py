"""Zadania w tle modułu katalogu (Celery).

Celery znajduje ten plik samo (``autodiscover_tasks`` w ``config/celery.py``).
"""
from __future__ import annotations

import logging

from celery import shared_task
from celery.signals import worker_ready
from django.db import transaction
from django.utils import timezone

from apps.catalog.models import DatasetColumn, DatasetVersion
from apps.catalog.profiling import ColumnProfile, ProfilingError, profile_csv
from apps.catalog.storage import open_dataset_file

logger = logging.getLogger(__name__)

Status = DatasetVersion.ProcessingStatus
ClassifiedBy = DatasetColumn.ClassifiedBy
PERSONAL_DATA = frozenset({DatasetColumn.Classification.PII, DatasetColumn.Classification.SENSITIVE})

FILE_MISSING_ERROR = "Plik zbioru nie istnieje w magazynie."
UNEXPECTED_ERROR = "Nieoczekiwany błąd przetwarzania pliku ({error_type})."


@shared_task
def profile_dataset_version(version_id: int) -> str | None:
    """Profiluje wersję zbioru: zapisuje liczbę wierszy oraz kolumny (nazwa, typ, klasyfikacja).

    Statusy (IAP-72): PENDING -> RUNNING -> DONE albo FAILED.
      * DONE: ``row_count`` i ``DatasetColumn`` zapisane w jednej transakcji.
      * FAILED: zapisana przyczyna w ``processing_error``; żadnych kolumn ani ``row_count``
        (brak częściowego wyniku).
    Zadanie uruchamia się tylko dla wersji w stanie PENDING, więc ponowne dostarczenie
    tej samej wiadomości przez brokera niczego nie nadpisze. Do bazy i logów trafiają
    wyłącznie identyfikatory, liczby, nazwy kolumn i typy, nigdy wartości z pliku.
    Klasyfikacja (IAP-11): każda kolumna dostaje ``classification`` i ``classified_by=AUTO``;
    ``contains_pii`` jest ustawiane, gdy co najmniej jedna kolumna to PII albo SENSITIVE.

    Zwraca końcowy status albo ``None``, gdy zadanie zostało pominięte.
    """
    started = DatasetVersion.objects.filter(pk=version_id, processing_status=Status.PENDING).update(
        processing_status=Status.RUNNING, processing_error="", processing_started_at=timezone.now()
    )
    if not started:
        logger.warning(
            "Pominięto profilowanie wersji zbioru id=%s: wersja nie istnieje albo nie jest w stanie PENDING.",
            version_id,
        )
        return None

    logger.info("Profilowanie wersji zbioru id=%s: RUNNING.", version_id)
    try:
        version = DatasetVersion.objects.get(pk=version_id)
        with open_dataset_file(version.file_path, mode="rb") as stream:
            profile = profile_csv(stream)
        with transaction.atomic():
            DatasetColumn.objects.filter(version_id=version_id).delete()
            columns = DatasetColumn.objects.bulk_create(
                _column_from_profile(version_id, column) for column in profile.columns
            )
            contains_pii = any(column.classification in PERSONAL_DATA for column in columns)
            DatasetVersion.objects.filter(pk=version_id).update(
                processing_status=Status.DONE,
                row_count=profile.row_count,
                contains_pii=contains_pii,
                processing_error="",
            )
    except ProfilingError as exc:
        return _mark_failed(version_id, str(exc))
    except FileNotFoundError:
        return _mark_failed(version_id, FILE_MISSING_ERROR)
    except Exception as exc:  # noqa: BLE001 - każdy błąd kończy się statusem FAILED
        return _mark_failed(version_id, UNEXPECTED_ERROR.format(error_type=type(exc).__name__))

    logger.info(
        "Profilowanie wersji zbioru id=%s: DONE (wiersze=%s, kolumny=%s, kolumny PII/SENSITIVE=%s).",
        version_id,
        profile.row_count,
        len(profile.columns),
        sum(column.classification in PERSONAL_DATA for column in profile.columns),
    )
    return Status.DONE


def _column_from_profile(version_id: int, column: ColumnProfile) -> DatasetColumn:
    return DatasetColumn(
        version_id=version_id,
        name=column.name,
        dtype=column.dtype,
        classification=column.classification,
        detected_type=column.detected_type,
        detection_confidence=column.detection_confidence,
        classified_by=ClassifiedBy.AUTO if column.classification else None,
    )


def _mark_failed(version_id: int, reason: str) -> str:
    """Zapisuje FAILED z przyczyną i usuwa ewentualny częściowy wynik.

    Celowo bez ``exc_info``: treść wyjątku i traceback mogą zawierać wartości z pliku.
    """
    with transaction.atomic():
        DatasetColumn.objects.filter(version_id=version_id).delete()
        DatasetVersion.objects.filter(pk=version_id).update(
            processing_status=Status.FAILED,
            row_count=None,
            contains_pii=False,
            processing_error=reason,
        )
    logger.error("Profilowanie wersji zbioru id=%s: FAILED (%s).", version_id, reason)
    return Status.FAILED


@worker_ready.connect
def requeue_stuck_versions_on_worker_ready(sender=None, **kwargs) -> None:
    """IAP-79: po starcie workera ponawia profilowanie wersji zawieszonych w PENDING/RUNNING.

    Błąd (np. baza chwilowo niedostępna) jest tylko logowany - nie może zatrzymać workera.
    """
    from apps.catalog.recovery import requeue_stuck_versions

    try:
        requeue_stuck_versions()
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "Nie udało się ponowić profilowania zawieszonych wersji przy starcie workera (%s).",
            type(exc).__name__,
        )
