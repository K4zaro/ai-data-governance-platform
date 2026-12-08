"""Zbiór w statusie ARCHIVED nie przyjmuje nowych wersji (decyzja zespołu, IAP-10)."""
from __future__ import annotations

from unittest.mock import patch

from django.urls import reverse

from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog
from apps.catalog.assignments import CatalogRuleError
from apps.catalog.models import Dataset
from apps.catalog.services import ARCHIVED_MESSAGE, register_new_version
from apps.catalog.test_versions import VersioningTestCase


class ArchivedDatasetTests(VersioningTestCase):
    def set_status(self, status: str) -> None:
        Dataset.objects.filter(pk=self.dataset.pk).update(status=status)

    def stored_files(self) -> list[str]:
        return sorted(p.name for p in self.storage_root.iterdir())

    def assertNoNewVersion(self) -> None:
        self.assertEqual(self.dataset.versions.count(), 1)
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.DATASET_VERSION_CREATED).exists())

    # --- serwis

    def test_service_refuses_archived_dataset_and_stores_nothing(self) -> None:
        self.set_status(Dataset.Status.ARCHIVED)
        self.dataset.refresh_from_db()
        files_before = self.stored_files()

        with self.assertRaisesMessage(CatalogRuleError, "zarchiwizowany"):
            register_new_version(user=self.owner, dataset=self.dataset, uploaded_file=self.upload())

        self.assertNoNewVersion()
        self.assertEqual(self.stored_files(), files_before)

    def test_service_rechecks_status_under_lock_when_object_is_stale(self) -> None:
        self.set_status(Dataset.Status.ARCHIVED)  # self.dataset nadal myśli, że zbiór nie jest zarchiwizowany
        files_before = self.stored_files()

        with self.assertRaises(CatalogRuleError):
            register_new_version(user=self.owner, dataset=self.dataset, uploaded_file=self.upload())

        self.assertNoNewVersion()
        self.assertEqual(self.stored_files(), files_before)

    def test_draft_and_active_datasets_accept_new_versions(self) -> None:
        for number, status in enumerate((Dataset.Status.DRAFT, Dataset.Status.ACTIVE), start=2):
            with self.subTest(status=status):
                self.set_status(status)
                self.dataset.refresh_from_db()

                version = register_new_version(user=self.owner, dataset=self.dataset, uploaded_file=self.upload())

                self.assertEqual(version.version_no, number)

    # --- widok

    def test_owner_is_redirected_with_message_instead_of_the_form(self) -> None:
        self.set_status(Dataset.Status.ARCHIVED)
        self.client.force_login(self.owner)

        response = self.client.get(
            reverse("catalog:dataset_new_version", args=[self.dataset.pk]), follow=True
        )

        self.assertRedirects(response, reverse("catalog:dataset_versions", args=[self.dataset.pk]))
        self.assertContains(response, "zarchiwizowany")
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).exists())

    def test_posting_a_file_to_archived_dataset_is_refused(self) -> None:
        self.set_status(Dataset.Status.ARCHIVED)
        self.client.force_login(self.owner)
        files_before = self.stored_files()

        response = self.client.post(
            reverse("catalog:dataset_new_version", args=[self.dataset.pk]),
            {"file": self.upload()},
            follow=True,
        )

        self.assertRedirects(response, reverse("catalog:dataset_versions", args=[self.dataset.pk]))
        self.assertContains(response, "zarchiwizowany")
        self.assertNoNewVersion()
        self.assertEqual(self.stored_files(), files_before)

    def test_status_change_during_upload_gives_message_not_server_error(self) -> None:
        self.set_status(Dataset.Status.ARCHIVED)
        self.client.force_login(self.owner)

        with patch("apps.catalog.views.accepts_new_versions", return_value=True):  # widok „nie wie” o archiwizacji
            response = self.client.post(
                reverse("catalog:dataset_new_version", args=[self.dataset.pk]),
                {"file": self.upload()},
                follow=True,
            )

        self.assertRedirects(response, reverse("catalog:dataset_versions", args=[self.dataset.pk]))
        self.assertContains(response, "zarchiwizowany")
        self.assertNoNewVersion()

    def test_non_owner_still_gets_403_for_archived_dataset(self) -> None:
        self.set_status(Dataset.Status.ARCHIVED)
        self.client.force_login(self.make_user("obcy_owner", Role.DATA_OWNER))

        response = self.client.get(reverse("catalog:dataset_new_version", args=[self.dataset.pk]))

        self.assertEqual(response.status_code, 403)

    def test_upload_button_is_replaced_by_a_note_for_archived_dataset(self) -> None:
        upload_url = reverse("catalog:dataset_new_version", args=[self.dataset.pk])
        pages = (
            reverse("catalog:dataset_versions", args=[self.dataset.pk]),
            reverse("catalog:dataset_assignments", args=[self.dataset.pk]),
        )
        self.client.force_login(self.owner)
        for page in pages:
            with self.subTest(page=page, status="ACTIVE"):
                response = self.client.get(page)
                self.assertContains(response, upload_url)
                self.assertNotContains(response, "nowe wersje nie są przyjmowane")

        self.set_status(Dataset.Status.ARCHIVED)
        for page in pages:
            with self.subTest(page=page, status="ARCHIVED"):
                response = self.client.get(page)
                self.assertNotContains(response, upload_url)
                self.assertContains(response, "nowe wersje nie są przyjmowane")

    def test_message_text_is_the_same_everywhere(self) -> None:
        self.assertIn("zarchiwizowany", ARCHIVED_MESSAGE)
