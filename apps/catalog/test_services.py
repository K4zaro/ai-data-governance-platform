from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings

from apps.audit.models import AuditAction, AuditLog
from apps.catalog.models import Dataset, DatasetAssignment, DatasetVersion
from apps.catalog.services import register_dataset
from apps.catalog.storage import dataset_file_exists, open_dataset_file

User = get_user_model()

CSV_BYTES = "id;imię\n1;Żaneta\n2;Łukasz\n".encode("utf-8")


class RegisterDatasetTests(TestCase):
    """Testy service'u rejestracji zbioru (IAP-48). Testy widoku i uprawnień: IAP-49."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username="owner_user", password="StrongPassword123!")

    def setUp(self) -> None:
        super().setUp()
        self._temp_dir = tempfile.TemporaryDirectory()
        self.storage_root = Path(self._temp_dir.name).resolve() / "datasets_volume"
        self.storage_root.mkdir(parents=True)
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
        self.addCleanup(self._temp_dir.cleanup)

    def _upload(self, name: str = "dane.csv") -> SimpleUploadedFile:
        return SimpleUploadedFile(name, CSV_BYTES, content_type="text/csv")

    def _register(self, **overrides) -> DatasetVersion:
        params = {"user": self.user, "name": "Wnioski kredytowe", "uploaded_file": self._upload()}
        params.update(overrides)
        return register_dataset(**params)

    def test_creates_draft_dataset_with_uuid(self) -> None:
        version = self._register(description="Opis zbioru", tags=["kredyty", "2026"])

        dataset = version.dataset
        self.assertEqual(dataset.name, "Wnioski kredytowe")
        self.assertEqual(dataset.description, "Opis zbioru")
        self.assertEqual(dataset.tags, ["kredyty", "2026"])
        self.assertEqual(dataset.status, Dataset.Status.DRAFT)
        self.assertEqual(len(str(dataset.pk)), 36)

    def test_creates_version_one_with_author_and_date(self) -> None:
        version = self._register()

        self.assertEqual(version.version_no, 1)
        self.assertEqual(version.processing_status, DatasetVersion.ProcessingStatus.PENDING)
        self.assertEqual(version.uploaded_by, self.user)
        self.assertIsNotNone(version.uploaded_at)
        self.assertEqual(version.dataset.versions.count(), 1)

    def test_name_is_trimmed_and_required(self) -> None:
        self.assertEqual(self._register(name="  Zbiór  ").dataset.name, "Zbiór")
        for blank in ("", "   "):
            with self.subTest(name=repr(blank)):
                with self.assertRaises(ValueError):
                    self._register(name=blank)
        self.assertEqual(Dataset.objects.count(), 1)

    def test_file_is_stored_under_uuid_key_with_original_content(self) -> None:
        version = self._register(uploaded_file=self._upload("jan_kowalski_dane.csv"))

        self.assertTrue(dataset_file_exists(version.file_path))
        self.assertTrue(version.file_path.endswith(".csv"))
        self.assertNotIn("kowalski", version.file_path)
        with open_dataset_file(version.file_path, "rb") as stored:
            self.assertEqual(stored.read(), CSV_BYTES)

    def test_registering_user_becomes_owner(self) -> None:
        version = self._register()

        assignments = DatasetAssignment.objects.filter(dataset=version.dataset)
        self.assertEqual(assignments.count(), 1)
        owner = assignments.get()
        self.assertEqual(owner.user, self.user)
        self.assertEqual(owner.role, DatasetAssignment.Role.OWNER)
        self.assertEqual(owner.assigned_by, self.user)

    def test_two_registrations_create_separate_datasets(self) -> None:
        first = self._register()
        second = self._register()

        self.assertNotEqual(first.dataset_id, second.dataset_id)
        self.assertNotEqual(first.file_path, second.file_path)
        self.assertEqual(Dataset.objects.count(), 2)

    def test_writes_audit_event_with_ids_only(self) -> None:
        version = self._register(description="Opis", tags=["tag"])

        entry = AuditLog.objects.get(action=AuditAction.DATASET_REGISTERED)
        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.object_type, "dataset")
        self.assertEqual(entry.object_id, str(version.dataset_id))
        self.assertEqual(
            entry.after,
            {"dataset_id": str(version.dataset_id), "version_no": 1, "status": "DRAFT"},
        )
        self.assertIsNone(entry.before)

    def test_audit_event_records_client_ip_from_request(self) -> None:
        request = RequestFactory().post("/catalog/upload/", REMOTE_ADDR="10.1.2.3")
        request.user = self.user

        self._register(request=request)

        self.assertEqual(AuditLog.objects.get().ip, "10.1.2.3")

    def test_pii_like_name_does_not_break_registration(self) -> None:
        # Poprawny numer PESEL jako nazwa: audit log odrzuciłby go w treści wpisu.
        version = self._register(name="44051401359", description="jan.kowalski@example.com")

        self.assertEqual(version.dataset.name, "44051401359")
        self.assertEqual(AuditLog.objects.filter(action=AuditAction.DATASET_REGISTERED).count(), 1)

    def test_profiling_is_enqueued_only_after_commit(self) -> None:
        with patch("apps.catalog.services.profile_dataset_version.delay") as delay:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                version = self._register()
            delay.assert_not_called()
            self.assertEqual(len(callbacks), 1)

            callbacks[0]()
            delay.assert_called_once_with(version.pk)

    def test_enqueue_failure_does_not_break_registration(self) -> None:
        with patch(
            "apps.catalog.services.profile_dataset_version.delay",
            side_effect=OSError("broker niedostępny"),
        ):
            with self.assertLogs("apps.catalog.services", level="ERROR"):
                with self.captureOnCommitCallbacks(execute=True):
                    version = self._register()

        version.refresh_from_db()
        self.assertEqual(version.processing_status, DatasetVersion.ProcessingStatus.PENDING)
        self.assertTrue(dataset_file_exists(version.file_path))

    def test_database_failure_rolls_back_and_removes_file(self) -> None:
        with patch("apps.catalog.services.log_audit_event", side_effect=RuntimeError("awaria")):
            with self.assertRaises(RuntimeError):
                self._register()

        self.assertEqual(Dataset.objects.count(), 0)
        self.assertEqual(DatasetVersion.objects.count(), 0)
        self.assertEqual(DatasetAssignment.objects.count(), 0)
        self.assertEqual(AuditLog.objects.count(), 0)
        self.assertEqual(list(self.storage_root.iterdir()), [])

    def test_failed_file_cleanup_does_not_mask_original_error(self) -> None:
        with patch("apps.catalog.services.log_audit_event", side_effect=RuntimeError("awaria")), patch(
            "apps.catalog.services.delete_dataset_file", side_effect=OSError("brak dostępu")
        ):
            with self.assertLogs("apps.catalog.services", level="ERROR"):
                with self.assertRaisesMessage(RuntimeError, "awaria"):
                    self._register()
