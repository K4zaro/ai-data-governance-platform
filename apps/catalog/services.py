"""Rejestracja zbioru danych (IAP-48, część FR-1.1 / IAP-9).

Funkcje stąd woła widok rejestracji (IAP-46) po tym, jak:
  * rola użytkownika została sprawdzona (DATA_OWNER),
  * plik przeszedł walidację (``apps.catalog.validation.validate_dataset_csv``, IAP-47).
Ten moduł niczego nie waliduje i nie sprawdza ról.
"""
from __future__ import annotations

import logging
from functools import partial
from typing import Any, Iterable

from django.core.files.base import File
from django.db import transaction
from django.http import HttpRequest

from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event
from apps.catalog.models import Dataset, DatasetAssignment, DatasetVersion
from apps.catalog.storage import delete_dataset_file, save_dataset_file
from apps.catalog.tasks import profile_dataset_version

logger = logging.getLogger(__name__)

FIRST_VERSION_NO = 1


def register_dataset(
    *,
    user: Any,
    name: str,
    uploaded_file: File,
    description: str = "",
    tags: Iterable[str] | None = None,
    request: HttpRequest | None = None,
) -> DatasetVersion:
    """Zapisuje nowy zbiór (status DRAFT) z wersją 1 i zleca profilowanie.

    W jednej transakcji bazy: zbiór, wersja 1 (PENDING), przypisanie rejestrującego jako
    OWNER i wpis DATASET_REGISTERED w audit logu. Profilowanie jest zlecane dopiero po
    zatwierdzeniu transakcji. Jeśli zapis do bazy się nie uda, zapisany wcześniej plik
    jest usuwany, a błąd leci dalej.
    """
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Nazwa zbioru jest wymagana.")

    file_key = save_dataset_file(uploaded_file, filename=getattr(uploaded_file, "name", None))
    try:
        with transaction.atomic():
            dataset = Dataset.objects.create(
                name=clean_name,
                description=description or "",
                tags=list(tags or []),
            )
            version = DatasetVersion.objects.create(
                dataset=dataset,
                version_no=FIRST_VERSION_NO,
                file_path=file_key,
                uploaded_by=user,
            )
            DatasetAssignment.objects.create(
                dataset=dataset,
                user=user,
                role=DatasetAssignment.Role.OWNER,
                assigned_by=user,
            )
            # Tylko identyfikatory i liczby: audit log odrzuca tekst podobny do e-maila,
            # PESEL-u lub IBAN-u, a nazwa/opis/tagi pochodzą od użytkownika.
            log_audit_event(
                action=AuditAction.DATASET_REGISTERED,
                object_type="dataset",
                object_id=dataset.pk,
                actor=user,
                request=request,
                after={
                    "dataset_id": str(dataset.pk),
                    "version_no": FIRST_VERSION_NO,
                    "status": dataset.status,
                },
            )
            transaction.on_commit(partial(_enqueue_profiling, version.pk))
    except Exception:
        _discard_file(file_key)
        raise
    return version


def _enqueue_profiling(version_id: int) -> None:
    """Zleca profilowanie. Nigdy nie rzuca wyjątku: zapis zbioru już się udał.

    Gdy kolejka jest niedostępna, wersja zostaje w stanie PENDING.
    """
    try:
        profile_dataset_version.delay(version_id)
    except Exception:
        logger.exception(
            "Nie udało się zlecić profilowania wersji zbioru id=%s; wersja zostaje w stanie PENDING.",
            version_id,
        )


def _discard_file(file_key: str) -> None:
    try:
        delete_dataset_file(file_key)
    except Exception:
        logger.exception(
            "Nie udało się usunąć pliku %s po nieudanej rejestracji zbioru.", file_key
        )
