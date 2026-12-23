from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.views import redirect_to_login
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.roles import Role
from apps.catalog.models import Dataset, DatasetColumn, DatasetVersion
from apps.catalog.profiling import DTYPE_INTEGER, DTYPE_STRING

User = get_user_model()

Status = DatasetVersion.ProcessingStatus
POLLING = 'hx-trigger="every 3s"'


class ProcessingStatusTests(TestCase):
    """Status przetwarzania na karcie zbioru odświeżany przez HTMX (IAP-76)."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username="engineer", password="StrongPassword123!")
        cls.user.groups.add(Group.objects.get(name=Role.AI_ENGINEER.value))
        cls.dataset = Dataset.objects.create(name="Wnioski kredytowe")
        cls.version = DatasetVersion.objects.create(
            dataset=cls.dataset, version_no=1, file_path="v1.csv", uploaded_by=cls.user
        )
        DatasetColumn.objects.create(version=cls.version, name="wiek", dtype=DTYPE_INTEGER)
        DatasetColumn.objects.create(version=cls.version, name="miasto", dtype=DTYPE_STRING)
        cls.card_url = reverse("catalog:dataset_detail", args=[cls.dataset.pk])
        cls.panel_url = reverse("catalog:dataset_processing", args=[cls.dataset.pk])

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def panel(self, **params):
        """Odpytanie fragmentu tak, jak robi to HTMX."""
        return self.client.get(self.panel_url, params, headers={"HX-Request": "true"})

    def set_status(self, status: str, error: str = "") -> None:
        DatasetVersion.objects.filter(pk=self.version.pk).update(
            processing_status=status, processing_error=error
        )

    def test_card_polls_while_version_is_pending_or_running(self) -> None:
        for status in (Status.PENDING, Status.RUNNING):
            with self.subTest(status=status):
                self.set_status(status)

                response = self.client.get(self.card_url)

                self.assertContains(response, POLLING)
                self.assertContains(response, f'hx-get="{self.panel_url}?stan=1%3A{status}&amp;wersja=1"')
                self.assertContains(response, "Plik jest jeszcze przetwarzany.")

    def test_panel_keeps_polling_while_processing(self) -> None:
        for status in (Status.PENDING, Status.RUNNING):
            with self.subTest(status=status):
                self.set_status(status)

                response = self.panel(wersja=1)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, POLLING)
                self.assertContains(response, f"<td>{Status(status).label}</td>", html=True)
                self.assertNotContains(response, "wiek")

    def test_done_stops_polling_and_shows_columns(self) -> None:
        self.set_status(Status.DONE)

        response = self.panel(wersja=1)

        self.assertNotContains(response, "hx-trigger")
        self.assertContains(response, "wiek")
        self.assertContains(response, "<td>liczba całkowita</td>", html=True)
        self.assertContains(response, "<td>tekst</td>", html=True)

    def test_failed_stops_polling_and_shows_reason(self) -> None:
        self.set_status(Status.FAILED, "Plik nie jest poprawnym plikiem CSV.")

        response = self.panel(wersja=1)

        self.assertNotContains(response, "hx-trigger")
        self.assertContains(response, "Przyczyna: Plik nie jest poprawnym plikiem CSV.")
        self.assertNotContains(response, "wiek")

    def test_card_does_not_poll_when_processing_is_finished(self) -> None:
        for status in (Status.DONE, Status.FAILED):
            with self.subTest(status=status):
                self.set_status(status)

                self.assertNotContains(self.client.get(self.card_url), "hx-trigger")

    def test_keeps_polling_while_another_version_is_processed(self) -> None:
        self.set_status(Status.DONE)
        DatasetVersion.objects.create(
            dataset=self.dataset, version_no=2, file_path="v2.csv", uploaded_by=self.user
        )

        response = self.panel(wersja=1)

        self.assertContains(response, POLLING)
        self.assertContains(response, f'hx-get="{self.panel_url}?stan=2%3APENDING%2C1%3ADONE&amp;wersja=1"')
        self.assertContains(response, "wiek")

    def test_error_reason_is_escaped(self) -> None:
        self.set_status(Status.FAILED, "<script>alert(1)</script>")

        response = self.panel(wersja=1)

        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(response, "&lt;script&gt;")

    def test_unchanged_state_returns_204_without_swapping(self) -> None:
        response = self.panel(stan="1:PENDING", wersja=1)

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")

    def test_changed_state_returns_new_panel(self) -> None:
        self.set_status(Status.DONE)

        response = self.panel(stan="1:RUNNING", wersja=1)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "wiek")

    def test_new_version_changes_state(self) -> None:
        DatasetVersion.objects.create(
            dataset=self.dataset, version_no=2, file_path="v2.csv", uploaded_by=self.user
        )

        response = self.panel(stan="1:PENDING")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected"].version_no, 2)

    def test_panel_is_a_fragment_without_page_layout(self) -> None:
        response = self.panel()

        self.assertTemplateUsed(response, "catalog/_versions_panel.html")
        self.assertTemplateNotUsed(response, "base.html")
        self.assertContains(response, 'id="versions-panel"')

    def test_panel_varies_on_htmx_header(self) -> None:
        self.assertIn("HX-Request", self.panel()["Vary"])

    def test_direct_visit_redirects_to_card(self) -> None:
        self.assertRedirects(self.client.get(self.panel_url), self.card_url)
        self.assertRedirects(self.client.get(self.panel_url, {"wersja": 1}), f"{self.card_url}?wersja=1")

    def test_panel_requires_login(self) -> None:
        self.client.logout()

        response = self.client.get(self.panel_url)

        self.assertRedirects(response, f"{reverse('login')}?next={self.panel_url}", fetch_redirect_response=False)

    def test_expired_session_sends_htmx_redirect_to_login(self) -> None:
        self.client.logout()

        response = self.panel(stan="1:PENDING", wersja=1)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["HX-Redirect"], redirect_to_login(f"{self.card_url}?wersja=1").url)
        self.assertEqual(response.content, b"")
        self.assertNotIn("Location", response)

    def test_expired_session_does_not_reveal_whether_dataset_exists(self) -> None:
        self.client.logout()
        unknown = reverse("catalog:dataset_processing", args=["3f1c2f0e-6c9a-4a49-9d3e-1b2f4c5d6e7f"])

        response = self.client.get(unknown, headers={"HX-Request": "true"})

        self.assertEqual(response.status_code, 200)
        self.assertIn("HX-Redirect", response)

    def test_panel_returns_404_for_unknown_dataset_or_version(self) -> None:
        unknown = reverse("catalog:dataset_processing", args=["3f1c2f0e-6c9a-4a49-9d3e-1b2f4c5d6e7f"])
        self.assertEqual(self.client.get(unknown, headers={"HX-Request": "true"}).status_code, 404)
        self.assertEqual(self.panel(wersja=99).status_code, 404)

    def test_panel_accepts_only_get(self) -> None:
        self.assertEqual(self.client.post(self.panel_url, headers={"HX-Request": "true"}).status_code, 405)


class RegistrationShowsProcessingTests(TestCase):
    """Po rejestracji zbioru użytkownik trafia na kartę ze statusem przetwarzania (IAP-76)."""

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
        self.client.force_login(owner)

    def test_upload_returns_at_once_and_card_shows_pending_status(self) -> None:
        upload = SimpleUploadedFile("dane.csv", b"id,wiek\n1,30\n", content_type="text/csv")

        with (
            patch("apps.catalog.services.profile_dataset_version.delay") as enqueue,
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self.client.post(
                reverse("catalog:dataset_upload"), {"name": "Nowy zbiór", "file": upload}, follow=True
            )

        dataset = Dataset.objects.get()
        self.assertRedirects(response, reverse("catalog:dataset_detail", args=[dataset.pk]))
        enqueue.assert_called_once()
        self.assertEqual(dataset.versions.get().processing_status, Status.PENDING)
        self.assertContains(response, "został zarejestrowany")
        self.assertContains(response, "<td>Oczekuje</td>", html=True)
        self.assertContains(response, POLLING)
