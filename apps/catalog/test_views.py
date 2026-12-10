from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog
from apps.catalog.models import Dataset, DatasetAssignment, DatasetVersion
from apps.catalog.storage import dataset_file_exists

User = get_user_model()

VALID_CSV = b"id,imie\n1,Jan\n2,Anna\n"
ONE_MB = 1024 * 1024


class DatasetUploadViewTests(TestCase):
    """Testy rejestracji zbioru przez formularz (FR-1.1, IAP-49)."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.url = reverse("catalog:dataset_upload")
        cls.owner = cls._user("owner", Role.DATA_OWNER)

    @staticmethod
    def _user(username: str, role: Role):
        user = User.objects.create_user(username=username, password="StrongPassword123!")
        user.groups.add(Group.objects.get(name=role.value))
        return user

    def setUp(self) -> None:
        super().setUp()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.storage_root = Path(temp_dir.name).resolve()
        override = override_settings(
            STORAGES={
                **settings.STORAGES,
                "datasets": {
                    "BACKEND": "apps.catalog.storage.DatasetFileSystemStorage",
                    "OPTIONS": {"location": self.storage_root},
                },
            }
        )
        override.enable()
        self.addCleanup(override.disable)

    def _post(self, content: bytes = VALID_CSV, filename: str = "dane.csv", **fields):
        data = {
            "name": "Wnioski kredytowe",
            "description": "Opis zbioru",
            "tags": "kredyty, 2026",
            "file": SimpleUploadedFile(filename, content, content_type="text/csv"),
        }
        data.update(fields)
        return self.client.post(self.url, data)

    def assertNothingSaved(self) -> None:
        self.assertEqual(Dataset.objects.count(), 0)
        self.assertEqual(DatasetVersion.objects.count(), 0)
        self.assertEqual(DatasetAssignment.objects.count(), 0)
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.DATASET_REGISTERED).exists())
        self.assertEqual(list(self.storage_root.iterdir()), [])

    def assertRejected(self, response, message: str) -> None:
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, message)
        self.assertNothingSaved()

    # --- dostęp --------------------------------------------------------------

    def test_anonymous_user_is_redirected_to_login(self) -> None:
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertIn(settings.LOGIN_URL, response["Location"])

    def test_data_owner_sees_the_form(self) -> None:
        self.client.force_login(self.owner)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'enctype="multipart/form-data"')
        self.assertContains(response, "Dodaj zbiór")

    def test_menu_link_is_shown_only_to_data_owner(self) -> None:
        for role in Role:
            user = self._user(f"user_{role.name.lower()}", role)
            self.client.force_login(user)
            with self.subTest(role=role.name):
                response = self.client.get(reverse("home"))
                if role is Role.DATA_OWNER:
                    self.assertContains(response, f'href="{self.url}"')
                else:
                    self.assertNotContains(response, f'href="{self.url}"')
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).exists())

    def test_menu_link_is_not_shown_to_anonymous_user(self) -> None:
        self.assertNotContains(self.client.get(reverse("login")), f'href="{self.url}"')

    def test_other_roles_get_403_and_cannot_register(self) -> None:
        for role in Role:
            if role is Role.DATA_OWNER:
                continue
            with self.subTest(role=role.value):
                self.client.force_login(self._user(f"user_{role.value.lower()}", role))
                self.assertEqual(self.client.get(self.url).status_code, 403)
                self.assertEqual(self._post().status_code, 403)
                self.assertNothingSaved()

    def test_denied_access_is_audited(self) -> None:
        self.client.force_login(self._user("steward", Role.DATA_STEWARD))

        self.client.get(self.url)

        entry = AuditLog.objects.get(action=AuditAction.ACCESS_DENIED)
        self.assertEqual(entry.object_id, "catalog:dataset_upload")

    # --- poprawna rejestracja ----------------------------------------------------

    def test_valid_file_registers_dataset(self) -> None:
        self.client.force_login(self.owner)

        with self.captureOnCommitCallbacks(execute=True):
            response = self._post()

        dataset = Dataset.objects.get()
        self.assertRedirects(response, reverse("catalog:dataset_detail", args=[dataset.pk]))
        self.assertEqual(dataset.name, "Wnioski kredytowe")
        self.assertEqual(dataset.description, "Opis zbioru")
        self.assertEqual(dataset.tags, ["kredyty", "2026"])
        self.assertEqual(len(str(dataset.pk)), 36)  # UUID
        self.assertEqual(dataset.status, Dataset.Status.DRAFT)

    def test_success_message_is_shown_after_redirect(self) -> None:
        self.client.force_login(self.owner)

        response = self.client.post(
            self.url,
            {"name": "Zbiór testowy", "file": SimpleUploadedFile("d.csv", VALID_CSV)},
            follow=True,
        )

        self.assertContains(response, "został zarejestrowany")

    def test_first_upload_creates_version_one_with_author_and_date(self) -> None:
        self.client.force_login(self.owner)

        self._post()

        version = DatasetVersion.objects.get()
        self.assertEqual(version.version_no, 1)
        self.assertEqual(version.uploaded_by, self.owner)
        self.assertIsNotNone(version.uploaded_at)
        self.assertTrue(dataset_file_exists(version.file_path))

    def test_registering_user_becomes_dataset_owner(self) -> None:
        self.client.force_login(self.owner)

        self._post()

        assignment = DatasetAssignment.objects.get()
        self.assertEqual(assignment.user, self.owner)
        self.assertEqual(assignment.role, DatasetAssignment.Role.OWNER)

    def test_registration_is_written_to_audit_log(self) -> None:
        self.client.force_login(self.owner)

        self._post()

        entry = AuditLog.objects.get(action=AuditAction.DATASET_REGISTERED)
        self.assertEqual(entry.actor, self.owner)
        self.assertEqual(entry.object_id, str(Dataset.objects.get().pk))

    def test_profiling_is_requested_after_save(self) -> None:
        self.client.force_login(self.owner)

        with patch("apps.catalog.services.profile_dataset_version.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                self._post()

        delay.assert_called_once_with(DatasetVersion.objects.get().pk)

    def test_each_registration_gets_its_own_uuid(self) -> None:
        self.client.force_login(self.owner)

        self._post()
        self._post()

        self.assertEqual(Dataset.objects.count(), 2)
        self.assertEqual(Dataset.objects.values("pk").distinct().count(), 2)

    def test_semicolon_separator_utf8_with_bom_and_polish_characters(self) -> None:
        self.client.force_login(self.owner)
        content = "id;imię\n1;Żółć\n".encode("utf-8-sig")

        response = self._post(content=content)

        self.assertRedirects(response, reverse("catalog:dataset_detail", args=[Dataset.objects.get().pk]))

    def test_tags_are_trimmed_and_deduplicated(self) -> None:
        self.client.force_login(self.owner)

        self._post(tags=" a, b ,a,, c ")

        self.assertEqual(Dataset.objects.get().tags, ["a", "b", "c"])

    def test_tags_are_lowercased_and_deduplicated_ignoring_case(self) -> None:
        self.client.force_login(self.owner)

        self._post(tags="Kredyty, kredyty, KREDYTY, Ryzyko")

        self.assertEqual(Dataset.objects.get().tags, ["kredyty", "ryzyko"])

    def test_description_and_tags_are_optional(self) -> None:
        self.client.force_login(self.owner)

        response = self._post(description="", tags="")

        dataset = Dataset.objects.get()
        self.assertRedirects(response, reverse("catalog:dataset_detail", args=[dataset.pk]))
        self.assertEqual(dataset.description, "")
        self.assertEqual(dataset.tags, [])

    # --- odrzucane pliki -------------------------------------------------------------

    def test_empty_file_is_rejected(self) -> None:
        self.client.force_login(self.owner)

        self.assertRejected(self._post(content=b""), "Plik jest pusty")

    def test_corrupted_file_with_inconsistent_columns_is_rejected(self) -> None:
        self.client.force_login(self.owner)

        self.assertRejected(self._post(content=b"a,b,c\n1,2,3\n4,5\n"), "Plik jest uszkodzony")

    def test_binary_file_is_rejected(self) -> None:
        self.client.force_login(self.owner)

        self.assertRejected(
            self._post(content=b"a,b\n\x00\x01\x02,2\n"), "uszkodzony lub nie jest plikiem tekstowym"
        )

    def test_wrong_file_type_is_rejected(self) -> None:
        self.client.force_login(self.owner)

        self.assertRejected(self._post(filename="dane.txt"), "Niedozwolony typ pliku")

    def test_file_over_the_limit_is_rejected_with_the_limit_in_message(self) -> None:
        self.client.force_login(self.owner)
        content = b"a,b\n" + b"1,2\n" * (ONE_MB // 4)

        with override_settings(DATASET_MAX_UPLOAD_BYTES=ONE_MB):
            response = self._post(content=content)

        self.assertRejected(response, "limit to 1 MB")

    def test_size_limit_comes_from_settings(self) -> None:
        self.client.force_login(self.owner)
        content = b"a,b\n" + b"1,2\n" * 1000

        with override_settings(DATASET_MAX_UPLOAD_BYTES=2 * ONE_MB):
            response = self._post(content=content)
            self.assertRedirects(response, reverse("catalog:dataset_detail", args=[Dataset.objects.get().pk]))
        with override_settings(DATASET_MAX_UPLOAD_BYTES=1000):
            response = self._post(content=content)

        self.assertContains(response, "Plik jest za duży")
        self.assertEqual(Dataset.objects.count(), 1)

    def test_file_that_is_not_utf8_is_rejected(self) -> None:
        self.client.force_login(self.owner)

        self.assertRejected(
            self._post(content="a;b\nżółć;2\n".encode("cp1250")), "kodowaniu UTF-8"
        )

    def test_single_column_file_is_rejected_with_clear_message(self) -> None:
        self.client.force_login(self.owner)

        self.assertRejected(
            self._post(content=b"id\n1\n2\n"), "co najmniej dwie kolumny"
        )

    def test_header_only_file_is_rejected(self) -> None:
        self.client.force_login(self.owner)

        self.assertRejected(self._post(content=b"id,imie\n"), "tylko nagłówek")

    # --- pozostałe błędy formularza ------------------------------------------------------

    def test_missing_name_is_rejected(self) -> None:
        self.client.force_login(self.owner)

        response = self._post(name="")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors["name"])
        self.assertNothingSaved()

    def test_missing_file_is_rejected(self) -> None:
        self.client.force_login(self.owner)

        response = self.client.post(self.url, {"name": "Zbiór"})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors["file"])
        self.assertNothingSaved()

    def test_storage_failure_shows_error_and_saves_nothing(self) -> None:
        self.client.force_login(self.owner)

        with patch("apps.catalog.services.save_dataset_file", side_effect=OSError("dysk")):
            with self.assertLogs("apps.catalog.views", level="ERROR"):
                response = self._post()

        self.assertRejected(response, "Nie udało się zapisać zbioru")
