from __future__ import annotations

import tempfile
from datetime import datetime
from datetime import timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.catalog.models import Dataset, DatasetColumn, DatasetVersion
from apps.catalog.profiling import DTYPE_FLOAT, DTYPE_INTEGER, DTYPE_STRING
from apps.catalog.services import register_dataset
from apps.catalog.tasks import profile_dataset_version

User = get_user_model()

Status = DatasetVersion.ProcessingStatus


class DatasetDetailTests(TestCase):
    """Karta zbioru: metadane, wersje i kolumny (IAP-75)."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.owner = User.objects.create_user(username="owner", password="StrongPassword123!")
        cls.owner.groups.add(Group.objects.get(name=Role.DATA_OWNER.value))
        cls.engineer = User.objects.create_user(username="engineer", password="StrongPassword123!")
        cls.engineer.groups.add(Group.objects.get(name=Role.AI_ENGINEER.value))
        cls.dataset = Dataset.objects.create(
            name="Wnioski kredytowe", description="Dane z wniosków o kredyt", tags=["bank", "kredyty"]
        )
        cls.dataset.assignments.create(user=cls.owner, role="OWNER", assigned_by=cls.owner)
        cls.v1 = DatasetVersion.objects.create(
            dataset=cls.dataset,
            version_no=1,
            file_path="v1.csv",
            uploaded_by=cls.owner,
            row_count=10,
            processing_status=Status.DONE,
        )
        cls.v2 = DatasetVersion.objects.create(
            dataset=cls.dataset,
            version_no=2,
            file_path="v2.csv",
            uploaded_by=cls.engineer,
            row_count=12,
            processing_status=Status.DONE,
        )
        DatasetColumn.objects.create(version=cls.v1, name="kolumna_v1", dtype=DTYPE_INTEGER)
        DatasetColumn.objects.create(version=cls.v2, name="dochod", dtype=DTYPE_FLOAT)
        DatasetColumn.objects.create(version=cls.v2, name="wiek", dtype=DTYPE_INTEGER)
        DatasetColumn.objects.create(version=cls.v2, name="miasto", dtype=DTYPE_STRING)
        cls.url = reverse("catalog:dataset_detail", args=[cls.dataset.pk])

    def setUp(self) -> None:
        self.client.force_login(self.engineer)

    def test_anonymous_user_is_redirected_to_login(self) -> None:
        self.client.logout()

        response = self.client.get(self.url)

        self.assertRedirects(response, f"{reverse('login')}?next={self.url}", fetch_redirect_response=False)

    def test_unknown_dataset_returns_404(self) -> None:
        response = self.client.get(
            reverse("catalog:dataset_detail", args=["3f1c2f0e-6c9a-4a49-9d3e-1b2f4c5d6e7f"])
        )

        self.assertEqual(response.status_code, 404)

    def test_shows_metadata_and_status(self) -> None:
        response = self.client.get(self.url)

        self.assertContains(response, "Wnioski kredytowe")
        self.assertContains(response, "Dane z wniosków o kredyt")
        self.assertContains(response, "kredyty")
        self.assertContains(response, self.dataset.get_status_display())

    def test_lists_versions_newest_first_with_author_and_status(self) -> None:
        response = self.client.get(self.url)

        versions = response.context["versions"]
        self.assertEqual([v.version_no for v in versions], [2, 1])
        self.assertEqual([v.uploaded_by.username for v in versions], ["engineer", "owner"])
        self.assertContains(response, timezone.localtime(self.v2.uploaded_at).strftime("%d.%m.%Y %H:%M"))
        self.assertContains(response, self.v1.get_processing_status_display())

    def test_upload_date_is_shown_in_local_time(self) -> None:
        late_utc = datetime(2026, 12, 7, 23, 30, tzinfo=dt_timezone.utc)
        DatasetVersion.objects.filter(pk=self.v2.pk).update(uploaded_at=late_utc)

        response = self.client.get(self.url)

        self.assertContains(response, "08.12.2026 00:30")

    def test_shows_columns_of_latest_version_by_default(self) -> None:
        response = self.client.get(self.url)

        self.assertEqual(response.context["selected"], self.v2)
        self.assertEqual([c.name for c in response.context["columns"]], ["dochod", "wiek", "miasto"])
        self.assertNotContains(response, "kolumna_v1")

    def test_column_types_have_polish_labels(self) -> None:
        response = self.client.get(self.url)

        for label in ("liczba", "liczba całkowita", "tekst"):
            with self.subTest(label=label):
                self.assertContains(response, f"<td>{label}</td>", html=True)
        for raw in (DTYPE_FLOAT, DTYPE_INTEGER, DTYPE_STRING):
            with self.subTest(raw=raw):
                self.assertNotContains(response, f"<td>{raw}</td>", html=True)

    def test_unknown_dtype_is_shown_as_is(self) -> None:
        DatasetColumn.objects.create(version=self.v2, name="inna", dtype="nowy_typ")

        response = self.client.get(self.url)

        self.assertContains(response, "<td>nowy_typ</td>", html=True)

    def test_archived_dataset_hides_upload_link_for_owner(self) -> None:
        Dataset.objects.filter(pk=self.dataset.pk).update(status=Dataset.Status.ARCHIVED)
        self.client.force_login(self.owner)

        response = self.client.get(self.url)

        self.assertNotContains(response, reverse("catalog:dataset_new_version", args=[self.dataset.pk]))
        self.assertContains(response, "Zbiór jest zarchiwizowany")

    def test_shows_columns_of_selected_version(self) -> None:
        response = self.client.get(self.url, {"wersja": 1})

        self.assertEqual(response.context["selected"], self.v1)
        self.assertContains(response, "kolumna_v1")
        self.assertNotContains(response, "dochod")

    def test_unknown_or_invalid_version_returns_404(self) -> None:
        for value in ("99", "abc"):
            with self.subTest(wersja=value):
                self.assertEqual(self.client.get(self.url, {"wersja": value}).status_code, 404)

    def test_columns_are_hidden_until_processing_is_done(self) -> None:
        for status in (Status.PENDING, Status.RUNNING, Status.FAILED):
            with self.subTest(status=status):
                DatasetVersion.objects.filter(pk=self.v2.pk).update(processing_status=status)

                response = self.client.get(self.url)

                self.assertEqual(response.context["columns"], [])
                self.assertNotContains(response, "dochod")

    def test_pending_version_shows_processing_message(self) -> None:
        DatasetVersion.objects.filter(pk=self.v2.pk).update(processing_status=Status.PENDING)

        response = self.client.get(self.url)

        self.assertContains(response, "Plik jest jeszcze przetwarzany.")

    def test_dataset_without_versions_shows_message(self) -> None:
        empty = Dataset.objects.create(name="Pusty zbiór")

        response = self.client.get(reverse("catalog:dataset_detail", args=[empty.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Zbiór nie ma jeszcze żadnej wersji.")

    def test_upload_link_is_shown_only_to_dataset_owner(self) -> None:
        new_version_url = reverse("catalog:dataset_new_version", args=[self.dataset.pk])

        self.assertNotContains(self.client.get(self.url), new_version_url)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(self.url), new_version_url)

    def test_links_to_assignments_and_history(self) -> None:
        response = self.client.get(self.url)

        self.assertContains(response, reverse("catalog:dataset_assignments", args=[self.dataset.pk]))
        self.assertContains(response, reverse("catalog:dataset_versions", args=[self.dataset.pk]))

    def test_history_page_links_back_to_card(self) -> None:
        response = self.client.get(reverse("catalog:dataset_versions", args=[self.dataset.pk]))

        self.assertContains(response, self.url)


class DatasetDetailHidesFileValuesTests(TestCase):
    """Karta pokazuje profil kolumn z prawdziwego pliku, ale żadnej wartości z niego (IAP-75)."""

    CSV = "imie,nazwisko,pesel,dochod\nJan,Kowalski,44051401458,5200\nAnna,Nowak,02070803628,6100\n"

    def setUp(self) -> None:
        super().setUp()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        override = override_settings(
            STORAGES={
                **settings.STORAGES,
                "datasets": {
                    "BACKEND": "apps.catalog.storage.DatasetFileSystemStorage",
                    "OPTIONS": {"location": Path(temp_dir.name).resolve()},
                },
            }
        )
        override.enable()
        self.addCleanup(override.disable)
        owner = User.objects.create_user(username="owner", password="StrongPassword123!")
        owner.groups.add(Group.objects.get(name=Role.DATA_OWNER.value))
        version = register_dataset(
            user=owner,
            name="Klienci",
            uploaded_file=SimpleUploadedFile("klienci.csv", self.CSV.encode(), content_type="text/csv"),
        )
        profile_dataset_version(version.pk)
        self.client.force_login(owner)
        self.response = self.client.get(reverse("catalog:dataset_detail", args=[version.dataset.pk]))

    def test_column_names_are_shown(self) -> None:
        for name in ("imie", "nazwisko", "pesel", "dochod"):
            with self.subTest(column=name):
                self.assertContains(self.response, name)

    def test_no_value_from_file_is_shown(self) -> None:
        for value in ("Jan", "Kowalski", "44051401458", "Anna", "Nowak", "02070803628", "5200", "6100"):
            with self.subTest(value=value):
                self.assertNotContains(self.response, value)
