"""Ponawianie profilowania wersji zawieszonych w PENDING albo RUNNING (IAP-79).

Wersja może utknąć, gdy:
  * kolejka (Redis) była niedostępna przy rejestracji - wersja zostaje w PENDING
    (``services._enqueue_profiling`` tylko loguje błąd),
  * worker padł w trakcie profilowania - wersja zostaje w RUNNING.

``requeue_stuck_versions`` szuka takich wersji starszych niż próg
(``DATASET_PROFILING_STUCK_MINUTES``, domyślnie 15), cofa RUNNING do PENDING i zleca
ponownie ``profile_dataset_version``. Zadanie startuje tylko z PENDING, więc nadmiarowa
wiadomość w kolejce niczego nie przetworzy drugi raz.

Wiek wersji:
  * PENDING - od ``uploaded_at``,
  * RUNNING - od ``processing_started_at`` (dla starszych wierszy bez tej daty: od ``uploaded_at``).

Uruchamiane przy starcie workera (sygnał ``worker_ready``, patrz ``tasks.py``) i ręcznie:
``python manage.py requeue_stuck_versions``. W logach tylko identyfikatory i liczby.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.catalog.models import DatasetVersion
from apps.catalog.tasks import profile_dataset_version

logger = logging.getLogger(__name__)

Status = DatasetVersion.ProcessingStatus


@dataclass(frozen=True)
class RequeueResult:
    """Wynik jednego przebiegu (same liczby i identyfikatory, bez danych z plików)."""

    threshold_minutes: float
    reset_running_ids: list[int] = field(default_factory=list)
    requeued_ids: list[int] = field(default_factory=list)
    failed_ids: list[int] = field(default_factory=list)

    @property
    def found(self) -> int:
        return len(self.requeued_ids) + len(self.failed_ids)


def default_threshold() -> timedelta:
    return timedelta(minutes=settings.DATASET_PROFILING_STUCK_MINUTES)


def _pending_stuck(cutoff: datetime) -> Q:
    return Q(processing_status=Status.PENDING, uploaded_at__lt=cutoff)


def _running_stuck(cutoff: datetime) -> Q:
    return Q(processing_status=Status.RUNNING) & (
        Q(processing_started_at__lt=cutoff)
        | Q(processing_started_at__isnull=True, uploaded_at__lt=cutoff)
    )


def find_stuck_versions(threshold: timedelta | None = None, now: datetime | None = None) -> QuerySet:
    """Wersje w PENDING albo RUNNING dłużej niż próg."""
    cutoff = (now or timezone.now()) - (threshold or default_threshold())
    return DatasetVersion.objects.filter(_pending_stuck(cutoff) | _running_stuck(cutoff))


def requeue_stuck_versions(threshold: timedelta | None = None) -> RequeueResult:
    """Cofa zawieszone RUNNING do PENDING i ponownie zleca profilowanie zawieszonych wersji.

    Nigdy nie rzuca wyjątku z powodu niedostępnej kolejki: taka wersja zostaje w PENDING
    i zostanie podjęta przy następnym uruchomieniu.
    """
    threshold = threshold or default_threshold()
    cutoff = timezone.now() - threshold

    with transaction.atomic():
        # Blokada wierszy: worker nie zmieni statusu między odczytem a cofnięciem do PENDING.
        running_ids = list(
            DatasetVersion.objects.select_for_update()
            .filter(_running_stuck(cutoff))
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        if running_ids:
            DatasetVersion.objects.filter(pk__in=running_ids).update(
                processing_status=Status.PENDING,
                processing_started_at=None,
            )
        pending_ids = list(
            DatasetVersion.objects.filter(_pending_stuck(cutoff))
            .exclude(pk__in=running_ids)
            .order_by("pk")
            .values_list("pk", flat=True)
        )

    to_enqueue = sorted({*running_ids, *pending_ids})
    requeued: list[int] = []
    failed: list[int] = []
    for version_id in to_enqueue:
        if version_id in running_ids:
            logger.warning(
                "Wersja zbioru id=%s była w RUNNING dłużej niż próg; cofnięto do PENDING.", version_id
            )
        try:
            profile_dataset_version.delay(version_id)
        except Exception as exc:  # noqa: BLE001 - kolejka niedostępna: wersja zostaje w PENDING
            failed.append(version_id)
            logger.error(
                "Nie udało się ponownie zlecić profilowania wersji zbioru id=%s (%s); "
                "wersja zostaje w stanie PENDING.",
                version_id,
                type(exc).__name__,
            )
        else:
            requeued.append(version_id)
            logger.info("Ponownie zlecono profilowanie wersji zbioru id=%s.", version_id)

    result = RequeueResult(
        threshold_minutes=threshold.total_seconds() / 60,
        reset_running_ids=running_ids,
        requeued_ids=requeued,
        failed_ids=failed,
    )
    logger.info(
        "Ponawianie profilowania (próg %s min): znaleziono=%s, RUNNING->PENDING=%s, "
        "zlecono=%s, błędy kolejki=%s.",
        f"{result.threshold_minutes:g}",
        result.found,
        len(running_ids),
        len(requeued),
        len(failed),
    )
    return result
