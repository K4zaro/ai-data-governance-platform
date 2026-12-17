"""Zadania w tle modułu katalogu (Celery).

Celery znajduje ten plik samo (``autodiscover_tasks`` w ``config/celery.py``).
"""
from __future__ import annotations

import logging

from celery import shared_task
from celery.signals import worker_ready
from django.db import transaction
from django.utils import timezone

from apps.catalog.classification_review import sync_contains_pii
from apps.catalog.models import DatasetColumn, DatasetVersion
from apps.catalog.profiling import ColumnProfile, ProfilingError, profile_csv
from apps.catalog.storage import open_dataset_file
from apps.quality.tasks import create_assessment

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
    tej samej wiadomości przez brokera niczego nie nadpisze.
    Przebieg zapisuje wynik tylko wtedy, gdy wersja jest nadal "jego": RUNNING z tym samym
    ``processing_started_at``, który ustawił na starcie (IAP-79). Jeśli w międzyczasie
    ``requeue_stuck_versions`` cofnęło wersję do PENDING i ruszył nowy przebieg, stary
    niczego nie zapisuje (ani statusu, ani kolumn) i tylko loguje pominięcie. Do bazy i logów trafiają
    wyłącznie identyfikatory, liczby, nazwy kolumn i typy, nigdy wartości z pliku.
    Klasyfikacja (IAP-11): każda kolumna dostaje ``classification`` i ``classified_by=AUTO``;
    kolumny z ``classified_by=MANUAL`` (IAP-83) nie są nadpisywane;
    ``contains_pii`` jest ustawiane, gdy co najmniej jedna kolumna to PII albo SENSITIVE.

    Zwraca końcowy status albo ``None``, gdy zadanie zostało pominięte.
    """
    started_at = timezone.now()
    started = DatasetVersion.objects.filter(pk=version_id, processing_status=Status.PENDING).update(
        processing_status=Status.RUNNING, processing_error="", processing_started_at=started_at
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
            # Najpierw status (warunkowo), potem kolumny: UPDATE blokuje wiersz wersji do końca
            # transakcji, więc nikt nie cofnie jej do PENDING między sprawdzeniem a zapisem kolumn.
            owned = _owned_by(version_id, started_at).update(
                processing_status=Status.DONE,
                row_count=profile.row_count,
                contains_pii=any(column.classification in PERSONAL_DATA for column in profile.columns),
                processing_error="",
            )
            if not owned:
                raise _Superseded
            # IAP-83: kolumny poprawione ręcznie przez Stewarda (MANUAL) zostają bez zmian.
            manual_names = set(
                DatasetColumn.objects.filter(
                    version_id=version_id, classified_by=ClassifiedBy.MANUAL
                ).values_list("name", flat=True)
            )
            DatasetColumn.objects.filter(version_id=version_id).exclude(
                classified_by=ClassifiedBy.MANUAL
            ).delete()
            DatasetColumn.objects.bulk_create(
                _column_from_profile(version_id, column)
                for column in profile.columns
                if column.name not in manual_names
            )
            sync_contains_pii(version_id)  # z kolumn w bazie, razem z ręcznymi
            version.processing_status = Status.DONE
            create_assessment(version)
    except _Superseded:
        return _log_superseded(version_id)
    except ProfilingError as exc:
        return _mark_failed(version_id, started_at, str(exc))
    except FileNotFoundError:
        return _mark_failed(version_id, started_at, FILE_MISSING_ERROR)
    except Exception as exc:  # noqa: BLE001 - każdy błąd kończy się statusem FAILED
        return _mark_failed(
            version_id, started_at, UNEXPECTED_ERROR.format(error_type=type(exc).__name__)
        )

    logger.info(
        "Profilowanie wersji zbioru id=%s: DONE (wiersze=%s, kolumny=%s, kolumny PII/SENSITIVE=%s).",
        version_id,
        profile.row_count,
        len(profile.columns),
        sum(column.classification in PERSONAL_DATA for column in profile.columns),
    )
    return Status.DONE


class _Superseded(Exception):
    """Wersję przejął nowszy przebieg; wycofuje transakcję tego przebiegu."""


def _owned_by(version_id: int, started_at):
    """Wersja, o ile nadal jest RUNNING w przebiegu rozpoczętym o ``started_at``."""
    return DatasetVersion.objects.filter(
        pk=version_id, processing_status=Status.RUNNING, processing_started_at=started_at
    )


def _log_superseded(version_id: int) -> None:
    logger.warning(
        "Pominięto zapis wyniku profilowania wersji zbioru id=%s: wersję przejął nowszy przebieg.",
        version_id,
    )
    return None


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


def _mark_failed(version_id: int, started_at, reason: str) -> str | None:
    """Zapisuje FAILED z przyczyną i usuwa ewentualny częściowy wynik.

    Tylko gdy wersja nadal należy do tego przebiegu (patrz ``_owned_by``); inaczej nic nie
    zmienia i zwraca ``None``. Celowo bez ``exc_info``: treść wyjątku i traceback mogą
    zawierać wartości z pliku.
    """
    try:
        with transaction.atomic():
            owned = _owned_by(version_id, started_at).update(
                processing_status=Status.FAILED,
                row_count=None,
                contains_pii=False,
                processing_error=reason,
            )
            if not owned:
                raise _Superseded
            DatasetColumn.objects.filter(version_id=version_id).delete()
    except _Superseded:
        return _log_superseded(version_id)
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
