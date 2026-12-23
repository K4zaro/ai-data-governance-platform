"""Ponawianie ocen zawieszonych w PENDING lub RUNNING po awarii workera."""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Callable

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.quality.models import QualityAssessment

logger = logging.getLogger(__name__)
Status = QualityAssessment.Status


def requeue_stuck_assessments(
    threshold: timedelta | None = None, *, enqueue: Callable[[int], None]
) -> list[int]:
    """Cofa stare oceny do PENDING i zleca ich ponowne wykonanie."""
    threshold = threshold or timedelta(minutes=settings.QUALITY_ASSESSMENT_STUCK_MINUTES)
    cutoff = timezone.now() - threshold
    stale = Q(status=Status.PENDING, created_at__lt=cutoff) | Q(
        status=Status.RUNNING, started_at__lt=cutoff
    )
    with transaction.atomic():
        assessments = list(
            QualityAssessment.objects.filter(stale)
            .select_for_update()
            .order_by("pk")
            .values_list("pk", "status")
        )
        running_ids = [pk for pk, status in assessments if status == Status.RUNNING]
        if running_ids:
            QualityAssessment.objects.filter(pk__in=running_ids).update(
                status=Status.PENDING, started_at=None, error=""
            )
    ids = [pk for pk, _ in assessments]
    for pk in ids:
        enqueue(pk)
    logger.info("Ponowiono %s zawieszonych ocen.", len(ids))
    return ids
