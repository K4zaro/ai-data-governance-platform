"""Rejestracja zbioru danych (IAP-48, FR-1.1 / IAP-9) i nowych wersji (IAP-50, FR-1.2 / IAP-10).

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
from django.db.models import Max
from django.http import HttpRequest

from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event
from apps.catalog.assignments import CatalogRuleError
from apps.catalog.models import Dataset, DatasetAssignment, DatasetVersion
from apps.catalog.storage import delete_dataset_file, save_dataset_file
from apps.catalog.tasks import profile_dataset_version

logger = logging.getLogger(__name__)

FIRST_VERSION_NO = 1
ARCHIVED_MESSAGE = (
    "Zbiór jest zarchiwizowany, więc nie przyjmuje nowych wersji. "
    "Najpierw przywróć go (zmień status), a potem wgraj plik."
)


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


def can_upload_version(user: Any, dataset: Dataset) -> bool:
    """Nową wersję może wgrać tylko Owner przypisany do tego zbioru (bez wyjątków dla adminów)."""
    if not user.is_authenticated or not user.is_active:
        return False
    return dataset.assignments.filter(user=user, role=DatasetAssignment.Role.OWNER).exists()


def accepts_new_versions(dataset: Dataset) -> bool:
    """Zbiór ARCHIVED jest zamknięty: nowe wersje przyjmują tylko DRAFT i ACTIVE."""
    return dataset.status != Dataset.Status.ARCHIVED


def register_new_version(
    *,
    user: Any,
    dataset: Dataset,
    uploaded_file: File,
    request: HttpRequest | None = None,
) -> DatasetVersion:
    """Dodaje kolejną wersję istniejącego zbioru (numer = największy dotychczasowy + 1).

    Starsze wersje i ich pliki nie są zmieniane ani usuwane. Wpis DATASET_VERSION_CREATED
    w audit logu powstaje w tej samej transakcji, a profilowanie jest zlecane dopiero po jej
    zatwierdzeniu. Jeśli zapis do bazy się nie uda, nowy plik jest usuwany, a błąd leci dalej.
    Uprawnienia (``can_upload_version``) i walidację pliku sprawdza wywołujący.
    Do zbioru ARCHIVED wersji dodać nie można (``CatalogRuleError``): status jest sprawdzany
    jeszcze raz pod blokadą wiersza, więc zmiana statusu w trakcie wgrywania niczego nie psuje.
    """
    if not accepts_new_versions(dataset):
        raise CatalogRuleError(ARCHIVED_MESSAGE)
    file_key = save_dataset_file(uploaded_file, filename=getattr(uploaded_file, "name", None))
    try:
        with transaction.atomic():
            # Blokada wiersza zbioru: dwa równoległe wgrania nie dostaną tego samego numeru.
            locked = Dataset.objects.select_for_update().get(pk=dataset.pk)
            if not accepts_new_versions(locked):
                raise CatalogRuleError(ARCHIVED_MESSAGE)
            last_no = locked.versions.aggregate(last=Max("version_no"))["last"] or 0
            version = DatasetVersion.objects.create(
                dataset=locked,
                version_no=last_no + 1,
                file_path=file_key,
                uploaded_by=user,
            )
            log_audit_event(
                action=AuditAction.DATASET_VERSION_CREATED,
                object_type="dataset",
                object_id=locked.pk,
                actor=user,
                request=request,
                after={
                    "dataset_id": str(locked.pk),
                    "version_id": version.pk,
                    "version_no": version.version_no,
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
