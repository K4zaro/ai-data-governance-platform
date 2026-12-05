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
from apps.catalog.services import can_upload_version, register_dataset, register_new_version
from apps.catalog.storage import dataset_file_exists, open_dataset_file

User = get_user_model()

V1_CSV = b"id,imie\n1,Jan\n"
V2_CSV = b"id,imie\n1,Jan\n2,Anna\n"


class VersioningTestCase(TestCase):
    """Wspólne przygotowanie: tymczasowy magazyn plików i zbiór z wersją 1."""

    @staticmethod
    def make_user(username: str, role: Role | None = None, **extra):
        user = User.objects.create_user(username=username, password="StrongPassword123!", **extra)
        if role is not None:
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
        self.owner = self.make_user("owner", Role.DATA_OWNER)
        self.version1 = register_dataset(
            user=self.owner,
            name="Wnioski kredytowe",
            uploaded_file=SimpleUploadedFile("v1.csv", V1_CSV),
        )
        self.dataset = self.version1.dataset

    def upload(self, content: bytes = V2_CSV, name: str = "v2.csv") -> SimpleUploadedFile:
        return SimpleUploadedFile(name, content, content_type="text/csv")


class RegisterNewVersionTests(VersioningTestCase):
    """Serwis nowej wersji (FR-1.2, IAP-50)."""

    def test_creates_next_version_number(self) -> None:
        second = register_new_version(user=self.owner, dataset=self.dataset, uploaded_file=self.upload())
        third = register_new_version(user=self.owner, dataset=self.dataset, uploaded_file=self.upload())

        self.assertEqual(second.version_no, 2)
        self.assertEqual(third.version_no, 3)
        self.assertEqual(self.dataset.versions.count(), 3)

    def test_number_is_highest_existing_plus_one(self) -> None:
        self.dataset.versions.create(version_no=7, file_path="x.csv", uploaded_by=self.owner)

        version = register_new_version(user=self.owner, dataset=self.dataset, uploaded_file=self.upload())

        self.assertEqual(version.version_no, 8)

    def test_new_version_stores_author_date_and_file(self) -> None:
        author = self.make_user("second_owner", Role.DATA_OWNER)

        version = register_new_version(user=author, dataset=self.dataset, uploaded_file=self.upload())

        self.assertEqual(version.uploaded_by, author)
        self.assertIsNotNone(version.uploaded_at)
        self.assertEqual(version.processing_status, DatasetVersion.ProcessingStatus.PENDING)
        self.assertTrue(version.file_path.endswith(".csv"))
        self.assertNotIn("v2", version.file_path)
        with open_dataset_file(version.file_path, "rb") as stored:
            self.assertEqual(stored.read(), V2_CSV)

    def test_previous_versions_are_not_changed_or_removed(self) -> None:
        before = DatasetVersion.objects.filter(pk=self.version1.pk).values().get()

        register_new_version(user=self.owner, dataset=self.dataset, uploaded_file=self.upload())

        self.assertEqual(DatasetVersion.objects.filter(pk=self.version1.pk).values().get(), before)
        self.assertTrue(dataset_file_exists(self.version1.file_path))
        with open_dataset_file(self.version1.file_path, "rb") as stored:
            self.assertEqual(stored.read(), V1_CSV)

    def test_dataset_itself_is_not_changed(self) -> None:
        before = Dataset.objects.filter(pk=self.dataset.pk).values().get()

        register_new_version(user=self.owner, dataset=self.dataset, uploaded_file=self.upload())

        self.assertEqual(Dataset.objects.filter(pk=self.dataset.pk).values().get(), before)

    def test_writes_audit_event_with_ids_only(self) -> None:
        version = register_new_version(user=self.owner, dataset=self.dataset, uploaded_file=self.upload())

        entry = AuditLog.objects.get(action=AuditAction.DATASET_VERSION_CREATED)
        self.assertEqual(entry.actor, self.owner)
        self.assertEqual(entry.object_type, "dataset")
        self.assertEqual(entry.object_id, str(self.dataset.pk))
        self.assertEqual(
            entry.after,
            {"dataset_id": str(self.dataset.pk), "version_id": version.pk, "version_no": 2},
        )

    def test_profiling_is_requested_only_after_commit(self) -> None:
        with patch("apps.catalog.services.profile_dataset_version.delay") as delay:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                version = register_new_version(
                    user=self.owner, dataset=self.dataset, uploaded_file=self.upload()
                )
            delay.assert_not_called()
            callbacks[0]()
            delay.assert_called_once_with(version.pk)

    def test_enqueue_failure_does_not_break_saving(self) -> None:
        with patch(
            "apps.catalog.services.profile_dataset_version.delay", side_effect=OSError("broker")
        ):
            with self.assertLogs("apps.catalog.services", level="ERROR"):
                with self.captureOnCommitCallbacks(execute=True):
                    version = register_new_version(
                        user=self.owner, dataset=self.dataset, uploaded_file=self.upload()
                    )

        version.refresh_from_db()
        self.assertEqual(version.processing_status, DatasetVersion.ProcessingStatus.PENDING)

    def test_database_failure_rolls_back_and_removes_only_the_new_file(self) -> None:
        files_before = sorted(p.name for p in self.storage_root.iterdir())

        with patch("apps.catalog.services.log_audit_event", side_effect=RuntimeError("awaria")):
            with self.assertRaises(RuntimeError):
                register_new_version(user=self.owner, dataset=self.dataset, uploaded_file=self.upload())

        self.assertEqual(self.dataset.versions.count(), 1)
        self.assertEqual(sorted(p.name for p in self.storage_root.iterdir()), files_before)
        self.assertTrue(dataset_file_exists(self.version1.file_path))
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.DATASET_VERSION_CREATED).exists())


class CanUploadVersionTests(VersioningTestCase):
    def test_only_owner_assigned_to_the_dataset_can_upload(self) -> None:
        other_owner = self.make_user("other_owner", Role.DATA_OWNER)
        steward = self.make_user("steward", Role.DATA_STEWARD)
        DatasetAssignment.objects.create(
            dataset=self.dataset, user=steward, role=DatasetAssignment.Role.STEWARD, assigned_by=self.owner
        )
        admin = self.make_user("admin", Role.ADMIN)
        superuser = User.objects.create_superuser("root", password="StrongPassword123!")

        self.assertTrue(can_upload_version(self.owner, self.dataset))
        for user in (other_owner, steward, admin, superuser):
            with self.subTest(user=user.username):
                self.assertFalse(can_upload_version(user, self.dataset))

    def test_assignment_to_another_dataset_does_not_help(self) -> None:
        other = register_dataset(
            user=self.make_user("owner2", Role.DATA_OWNER),
            name="Inny zbiór",
            uploaded_file=self.upload(),
        ).dataset

        self.assertFalse(can_upload_version(other.assignments.get().user, self.dataset))


class NewVersionViewTests(VersioningTestCase):
    """Widok wgrania nowej wersji (FR-1.2, IAP-50)."""

    def setUp(self) -> None:
        super().setUp()
        self.url = reverse("catalog:dataset_new_version", args=[self.dataset.pk])

    def post(self, content: bytes = V2_CSV, name: str = "v2.csv"):
        return self.client.post(self.url, {"file": self.upload(content, name)})

    def assertRejected(self, response, message: str) -> None:
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, message)
        self.assertEqual(self.dataset.versions.count(), 1)
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.DATASET_VERSION_CREATED).exists())

    def test_assigned_owner_sees_the_form(self) -> None:
        self.client.force_login(self.owner)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'enctype="multipart/form-data"')
        self.assertContains(response, "Wnioski kredytowe")

    def test_assigned_owner_uploads_next_version(self) -> None:
        self.client.force_login(self.owner)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                self.url, {"file": self.upload()}, follow=True
            )

        self.assertRedirects(response, reverse("catalog:dataset_assignments", args=[self.dataset.pk]))
        self.assertContains(response, "Wgrano wersję 2")
        newest = self.dataset.versions.order_by("-version_no").first()
        self.assertEqual(newest.version_no, 2)
        self.assertEqual(newest.uploaded_by, self.owner)
        self.assertEqual(self.dataset.versions.count(), 2)

    def test_profiling_is_requested_for_the_new_version(self) -> None:
        self.client.force_login(self.owner)

        with patch("apps.catalog.services.profile_dataset_version.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                self.post()

        delay.assert_called_once_with(self.dataset.versions.get(version_no=2).pk)

    def test_anonymous_user_is_redirected_to_login(self) -> None:
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertIn(settings.LOGIN_URL, response["Location"])

    def test_users_who_are_not_the_dataset_owner_get_403(self) -> None:
        steward = self.make_user("steward", Role.DATA_STEWARD)
        DatasetAssignment.objects.create(
            dataset=self.dataset, user=steward, role=DatasetAssignment.Role.STEWARD, assigned_by=self.owner
        )
        users = {
            "other_owner": self.make_user("other_owner", Role.DATA_OWNER),
            "steward_of_dataset": steward,
            "admin": self.make_user("admin", Role.ADMIN),
            "engineer": self.make_user("engineer", Role.AI_ENGINEER),
            "superuser": User.objects.create_superuser("root", password="StrongPassword123!"),
        }
        for label, user in users.items():
            with self.subTest(user=label):
                self.client.force_login(user)
                self.assertEqual(self.client.get(self.url).status_code, 403)
                self.assertEqual(self.post().status_code, 403)
                self.assertEqual(self.dataset.versions.count(), 1)

    def test_denied_access_is_audited(self) -> None:
        self.client.force_login(self.make_user("other_owner", Role.DATA_OWNER))

        self.client.get(self.url)

        entry = AuditLog.objects.get(action=AuditAction.ACCESS_DENIED)
        self.assertEqual(entry.object_id, str(self.dataset.pk))

    def test_unknown_dataset_gives_404(self) -> None:
        self.client.force_login(self.owner)

        response = self.client.get(
            reverse("catalog:dataset_new_version", args=["3f1c2f0e-6c9a-4a49-9d3e-1b2f4c5d6e7f"])
        )

        self.assertEqual(response.status_code, 404)

    def test_file_validation_is_the_same_as_for_registration(self) -> None:
        self.client.force_login(self.owner)
        cases = {
            "pusty": (b"", "v2.csv", "Plik jest pusty"),
            "uszkodzony": (b"a,b,c\n1,2,3\n4,5\n", "v2.csv", "Plik jest uszkodzony"),
            "zły typ": (V2_CSV, "v2.txt", "Niedozwolony typ pliku"),
            "zły UTF-8": ("a;b\nżółć;2\n".encode("cp1250"), "v2.csv", "kodowaniu UTF-8"),
            "jedna kolumna": (b"id\n1\n", "v2.csv", "co najmniej dwie kolumny"),
        }
        for label, (content, name, message) in cases.items():
            with self.subTest(case=label):
                self.assertRejected(self.post(content, name), message)

    def test_file_over_the_limit_is_rejected(self) -> None:
        self.client.force_login(self.owner)

        with override_settings(DATASET_MAX_UPLOAD_BYTES=1024 * 1024):
            response = self.post(b"a,b\n" + b"1,2\n" * (1024 * 1024 // 4))

        self.assertRejected(response, "limit to 1 MB")

    def test_rejected_upload_leaves_no_new_file(self) -> None:
        self.client.force_login(self.owner)
        files_before = sorted(p.name for p in self.storage_root.iterdir())

        self.post(b"", "v2.csv")

        self.assertEqual(sorted(p.name for p in self.storage_root.iterdir()), files_before)

    def test_storage_failure_shows_error_and_keeps_history_intact(self) -> None:
        self.client.force_login(self.owner)

        with patch("apps.catalog.services.save_dataset_file", side_effect=OSError("dysk")):
            with self.assertLogs("apps.catalog.views", level="ERROR"):
                response = self.post()

        self.assertRejected(response, "Nie udało się zapisać wersji")

    def test_link_to_the_form_is_shown_only_to_the_dataset_owner(self) -> None:
        page = reverse("catalog:dataset_assignments", args=[self.dataset.pk])
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(page), self.url)

        self.client.force_login(self.make_user("other_owner", Role.DATA_OWNER))
        self.assertNotContains(self.client.get(page), self.url)
