"""Ocena jakości przetworzonej wersji zbioru w zadaniu Celery."""
from __future__ import annotations

import logging

from celery import shared_task
from celery.signals import worker_ready
from django.db import transaction
from django.utils import timezone

from apps.catalog.models import DatasetVersion
from apps.catalog.storage import open_dataset_file
from apps.quality.models import QualityAssessment, QualitySettings
from apps.quality.recovery import requeue_stuck_assessments
from apps.quality.scoring import assess_csv

logger = logging.getLogger(__name__)
Status = QualityAssessment.Status
MISSING_FILE = "Plik zbioru nie istnieje w magazynie."
UNEXPECTED_ERROR = "Nieoczekiwany błąd oceny ({error_type})."


def enqueue_assessment(assessment_id: int) -> None:
    """Gdy Redis jest niedostępny, zostawia PENDING do późniejszego ponowienia."""
    try:
        assess_dataset_version.delay(assessment_id)
    except Exception as exc:  # noqa: BLE001
        logger.error("Nie udało się zlecić oceny id=%s (%s).", assessment_id, type(exc).__name__)


def create_assessment(version: DatasetVersion) -> QualityAssessment:
    """Tworzy osobną ocenę; wywołujący może być już w transakcji bazy."""
    if version.processing_status != DatasetVersion.ProcessingStatus.DONE:
        raise ValueError("Można ocenić tylko wersję z zakończonym profilowaniem.")
    with transaction.atomic():
        assessment = QualityAssessment.objects.create(version=version)
        transaction.on_commit(lambda: enqueue_assessment(assessment.pk))
    return assessment


def _owned(assessment_id: int, started_at):
    return QualityAssessment.objects.filter(
        pk=assessment_id, status=Status.RUNNING, started_at=started_at
    )


@shared_task
def assess_dataset_version(assessment_id: int) -> str | None:
    """Przejmuje PENDING i zapisuje wyłącznie wyniki zbiorcze, bez wartości komórek."""
    started_at = timezone.now()
    claimed = QualityAssessment.objects.filter(pk=assessment_id, status=Status.PENDING).update(
        status=Status.RUNNING, started_at=started_at, error=""
    )
    if not claimed:
        return None
    try:
        assessment = QualityAssessment.objects.select_related("version__dataset").get(pk=assessment_id)
        version = assessment.version
        if version.processing_status != DatasetVersion.ProcessingStatus.DONE:
            raise ValueError("Wersja nie ma zakończonego profilowania.")
        dataset = version.dataset
        rules = list(dataset.quality_rules.all())  # tylko reguły tego zbioru, przed otwarciem pliku
        settings = QualitySettings.load()
        with open_dataset_file(version.file_path, mode="rb") as stream:
            result = assess_csv(
                stream,
                key_columns=dataset.key_columns,
                uploaded_at=version.uploaded_at,
                sla_days=dataset.refresh_sla_days,
                weights=settings.weights,
                now=timezone.now(),
                rules=rules,
            )
        with transaction.atomic():
            saved = _owned(assessment_id, started_at).update(
                status=Status.DONE, error="", evaluated_at=timezone.now(),
                **result.as_model_fields(),
            )
        if not saved:
            return None
        logger.info("Ocena id=%s wersji id=%s: DONE.", assessment_id, version.pk)
        return Status.DONE
    except FileNotFoundError:
        reason = MISSING_FILE
    except Exception as exc:  # noqa: BLE001 - treść wyjątku może zawierać wartości z CSV
        reason = UNEXPECTED_ERROR.format(error_type=type(exc).__name__)
    saved = _owned(assessment_id, started_at).update(status=Status.FAILED, error=reason)
    if saved:
        logger.error("Ocena id=%s: FAILED (%s).", assessment_id, reason)
        return Status.FAILED
    return None


@worker_ready.connect
def requeue_stuck_assessments_on_worker_ready(sender=None, **kwargs) -> None:
    try:
        requeue_stuck_assessments(enqueue=enqueue_assessment)
    except Exception as exc:  # noqa: BLE001
        logger.error("Nie udało się ponowić ocen po starcie workera (%s).", type(exc).__name__)
