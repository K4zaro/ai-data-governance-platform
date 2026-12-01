"""Zadania w tle modułu katalogu (Celery).

Celery znajduje ten plik samo (``autodiscover_tasks`` w ``config/celery.py``).
"""
from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task
def profile_dataset_version(version_id: int) -> None:
    """Profilowanie kolumn wersji zbioru (SZKIELET).

    IAP-48 tylko zleca to zadanie po zapisie zbioru. Właściwe profilowanie (wykrywanie
    typów i danych osobowych, tworzenie ``DatasetColumn``) jest w zakresie IAP-11 i to
    ono podmieni treść tej funkcji. Do tego czasu wersja zostaje w stanie PENDING.
    """
    logger.info(
        "Zlecono profilowanie wersji zbioru id=%s (szkielet, właściwa logika w IAP-11).",
        version_id,
    )
