"""Testy akceptacyjne FR-1.2 (IAP-10 / IAP-52): wersjonowanie zbiorów.

Kryteria IAP-10 i testy, które je sprawdzają:
* następna wersja = poprzednia + 1, starsze bez zmian
    -> test_versions.py (RegisterNewVersionTests), tutaj: numer nie zależy od danych z formularza
* historia z autorem i datą
    -> test_history.py (VersionHistoryViewTests)
* starsze wersje tylko do odczytu w UI i w adminie, nigdy nie są usuwane
    -> test_history.py (VersionAdminReadOnlyTests), tutaj: blokada działa mimo uprawnień
* tylko przypisany Owner wgrywa wersję, reszta dostaje 403
    -> test_versions.py (NewVersionViewTests, CanUploadVersionTests)
* ta sama walidacja pliku co w IAP-9, audit log i zlecenie profilowania
    -> test_versions.py, tutaj: profilowanie nowej wersji naprawdę się wykonuje
"""
from __future__ import annotations

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.urls import reverse

from apps.accounts.roles import Role
from apps.catalog.models import DatasetColumn, DatasetVersion
from apps.catalog.tasks import profile_dataset_version
from apps.catalog.test_versions import V2_CSV, VersioningTestCase

User = get_user_model()


class VersioningAcceptanceTests(VersioningTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.url = reverse("catalog:dataset_new_version", args=[self.dataset.pk])

    def test_version_number_cannot_be_chosen_in_the_form(self) -> None:
        self.client.force_login(self.owner)

        self.client.post(self.url, {"file": self.upload(), "version_no": "1", "dataset": "x"})

        self.assertEqual(
            list(self.dataset.versions.order_by("version_no").values_list("version_no", flat=True)),
            [1, 2],
        )

    def test_profiling_of_new_version_runs_and_leaves_older_version_untouched(self) -> None:
        self.client.force_login(self.owner)

        with patch("apps.catalog.services.profile_dataset_version.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(self.url, {"file": self.upload(V2_CSV)})
        new_version = self.dataset.versions.get(version_no=2)
        delay.assert_called_once_with(new_version.pk)

        profile_dataset_version(new_version.pk)  # to, co wykonałby worker

        new_version.refresh_from_db()
        self.assertEqual(new_version.processing_status, DatasetVersion.ProcessingStatus.DONE)
        self.assertEqual(new_version.row_count, 2)
        self.assertEqual(
            list(DatasetColumn.objects.filter(version=new_version).values_list("name", flat=True)),
            ["id", "imie"],
        )
        self.version1.refresh_from_db()
        self.assertEqual(self.version1.processing_status, DatasetVersion.ProcessingStatus.PENDING)
        self.assertIsNone(self.version1.row_count)
        self.assertFalse(DatasetColumn.objects.filter(version=self.version1).exists())

    def test_admin_lock_holds_even_for_staff_with_all_model_permissions(self) -> None:
        staff = User.objects.create_user("staff", password="StrongPassword123!", is_staff=True)
        staff.groups.add(Group.objects.get(name=Role.ADMIN.value))
        staff.user_permissions.set(
            Permission.objects.filter(content_type__app_label="catalog", content_type__model="datasetversion")
        )
        self.client.force_login(staff)
        change = reverse("admin:catalog_datasetversion_change", args=[self.version1.pk])
        delete = reverse("admin:catalog_datasetversion_delete", args=[self.version1.pk])

        self.assertEqual(self.client.get(change).status_code, 200)  # podgląd wolno
        self.assertEqual(self.client.post(change, {"version_no": 99}).status_code, 403)
        self.assertEqual(self.client.post(delete, {"post": "yes"}).status_code, 403)

        self.version1.refresh_from_db()
        self.assertEqual(self.version1.version_no, 1)
