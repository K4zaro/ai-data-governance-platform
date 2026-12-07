from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from apps.catalog.models import Dataset, DatasetColumn, DatasetVersion
from apps.catalog.profiling import ColumnProfile, CsvProfile
from apps.catalog.services import register_dataset
from apps.catalog.storage import delete_dataset_file, save_dataset_file
from apps.catalog.tasks import profile_dataset_version
from config.celery import app as celery_app

User = get_user_model()
Status = DatasetVersion.ProcessingStatus

# Syntetyczne wartości "wrażliwe" - nie mogą trafić ani do bazy, ani do logów.
SECRET_VALUES = ("44051401359", "02270803624", "jan.kowalski@example.com", "Kowalski")
CSV_WITH_PII = (
    "id;nazwisko;pesel;email;dochód;data_wniosku\n"
    "1;Kowalski;44051401359;jan.kowalski@example.com;4500,50;2026-11-30\n"
    "2;Nowak;02270803624;anna.nowak@example.com;;2026-12-01\n"
).encode("utf-8")


class CeleryConfigurationTests(TestCase):
    def test_task_is_registered_by_autodiscover(self) -> None:
        celery_app.loader.import_default_modules()

        self.assertIn("apps.catalog.tasks.profile_dataset_version", celery_app.tasks)

    def test_tests_run_tasks_eagerly(self) -> None:
        self.assertTrue(settings.CELERY_TASK_ALWAYS_EAGER)
        self.assertTrue(celery_app.conf.task_always_eager)


class ProfileDatasetVersionTaskTests(TestCase):
    """Zadanie profile_dataset_version (IAP-71, IAP-72), wykonywane synchronicznie (eager)."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username="owner_user", password="StrongPassword123!")

    def setUp(self) -> None:
        super().setUp()
        self._temp_dir = tempfile.TemporaryDirectory()
        storage_root = Path(self._temp_dir.name).resolve() / "datasets_volume"
        storage_root.mkdir(parents=True)
        override = override_settings(
            STORAGES={
                **settings.STORAGES,
                "datasets": {
                    "BACKEND": "apps.catalog.storage.DatasetFileSystemStorage",
                    "OPTIONS": {"location": storage_root},
                },
            }
        )
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(self._temp_dir.cleanup)

    def _version(self, content: bytes = CSV_WITH_PII, **overrides) -> DatasetVersion:
        dataset = Dataset.objects.create(name="Wnioski kredytowe")
        params = {
            "dataset": dataset,
            "version_no": 1,
            "file_path": save_dataset_file(content, filename="dane.csv"),
            "uploaded_by": self.user,
        }
        params.update(overrides)
        return DatasetVersion.objects.create(**params)

    def _run(self, version: DatasetVersion) -> DatasetVersion:
        result = profile_dataset_version.delay(version.pk)
        self.assertTrue(result.successful())
        version.refresh_from_db()
        return version

    # --- sukces --------------------------------------------------------------------------

    def test_success_saves_row_count_and_columns(self) -> None:
        version = self._run(self._version())

        self.assertEqual(version.processing_status, Status.DONE)
        self.assertEqual(version.row_count, 2)
        self.assertEqual(version.processing_error, "")
        self.assertEqual(
            list(version.columns.order_by("id").values_list("name", "dtype")),
            [
                ("id", "integer"),
                ("nazwisko", "string"),
                ("pesel", "integer"),
                ("email", "string"),
                ("dochód", "float"),
                ("data_wniosku", "datetime"),
            ],
        )

    # --- klasyfikacja (IAP-11) -------------------------------------------------------------

    def test_every_column_is_classified_automatically(self) -> None:
        version = self._run(self._version())

        self.assertEqual(
            list(
                version.columns.order_by("id").values_list(
                    "name", "classification", "detected_type", "classified_by"
                )
            ),
            [
                ("id", "INTERNAL", "", "AUTO"),
                ("nazwisko", "PII", "LAST_NAME", "AUTO"),
                ("pesel", "PII", "PESEL", "AUTO"),
                ("email", "PII", "EMAIL", "AUTO"),
                ("dochód", "INTERNAL", "", "AUTO"),
                ("data_wniosku", "INTERNAL", "", "AUTO"),
            ],
        )

    def test_detection_confidence_is_saved_only_for_value_detection(self) -> None:
        version = self._run(self._version())
        confidence = dict(version.columns.values_list("name", "detection_confidence"))

        self.assertEqual(confidence["pesel"], 1.0)
        self.assertEqual(confidence["email"], 1.0)
        self.assertIsNone(confidence["nazwisko"])  # tylko po nazwie, brak detektora wartości
        self.assertIsNone(confidence["id"])  # INTERNAL

    def test_version_with_pii_column_has_contains_pii(self) -> None:
        self.assertTrue(self._run(self._version()).contains_pii)

    def test_version_with_sensitive_column_has_contains_pii(self) -> None:
        content = "id,wyznanie\n1,brak\n2,brak\n".encode("utf-8")

        version = self._run(self._version(content))

        self.assertEqual(version.columns.get(name="wyznanie").classification, "SENSITIVE")
        self.assertTrue(version.contains_pii)

    def test_version_without_personal_data_has_no_contains_pii(self) -> None:
        content = "id,temperatura,linia\n1,21.5,A\n2,22.0,B\n".encode("utf-8")

        version = self._run(self._version(content))

        self.assertEqual(set(version.columns.values_list("classification", flat=True)), {"INTERNAL"})
        self.assertFalse(version.contains_pii)

    def test_failure_clears_contains_pii(self) -> None:
        version = self._version(b"", contains_pii=True)

        version = self._run(version)

        self.assertEqual(version.processing_status, Status.FAILED)
        self.assertFalse(version.contains_pii)

    def test_status_is_running_while_processing(self) -> None:
        seen: list[str] = []

        def fake_profile(stream):
            seen.append(DatasetVersion.objects.get(pk=version.pk).processing_status)
            return CsvProfile(row_count=1, columns=[ColumnProfile("a", "integer")])

        version = self._version()
        with patch("apps.catalog.tasks.profile_csv", side_effect=fake_profile):
            version = self._run(version)

        self.assertEqual(seen, [Status.RUNNING])
        self.assertEqual(version.processing_status, Status.DONE)

    def test_registration_profiles_dataset_after_commit(self) -> None:
        upload = SimpleUploadedFile("dane.csv", CSV_WITH_PII, content_type="text/csv")
        with self.captureOnCommitCallbacks(execute=True):
            version = register_dataset(user=self.user, name="Zbiór", uploaded_file=upload)

        version.refresh_from_db()
        self.assertEqual(version.processing_status, Status.DONE)
        self.assertEqual(version.row_count, 2)
        self.assertEqual(version.columns.count(), 6)

    # --- brak wartości z pliku w bazie i logach ----------------------------------------

    def test_no_file_values_in_database_or_logs(self) -> None:
        version = self._version()
        with self.assertLogs("apps.catalog.tasks", level="DEBUG") as logs:
            version = self._run(version)

        stored = [version.processing_error, str(version.row_count)]
        for column in DatasetColumn.objects.filter(version=version):
            stored += [
                column.name,
                column.dtype,
                column.detected_type,
                str(column.classification),
                str(column.detection_confidence),
            ]
        log_text = "\n".join(logs.output)
        for secret in SECRET_VALUES:
            with self.subTest(secret=secret):
                self.assertFalse(any(secret in value for value in stored))
                self.assertNotIn(secret, log_text)

    def test_unexpected_error_message_is_not_stored_or_logged(self) -> None:
        version = self._version()
        with patch(
            "apps.catalog.tasks.profile_csv", side_effect=RuntimeError("wartość 44051401359")
        ), self.assertLogs("apps.catalog.tasks", level="DEBUG") as logs:
            version = self._run(version)

        self.assertEqual(version.processing_status, Status.FAILED)
        self.assertIn("RuntimeError", version.processing_error)
        self.assertNotIn("44051401359", version.processing_error)
        self.assertNotIn("44051401359", "\n".join(logs.output))

    # --- błędy ---------------------------------------------------------------------------

    def _assert_failed(self, version: DatasetVersion) -> None:
        self.assertEqual(version.processing_status, Status.FAILED)
        self.assertNotEqual(version.processing_error.strip(), "")
        self.assertIsNone(version.row_count)
        self.assertFalse(version.columns.exists())

    def test_empty_file_fails_with_reason(self) -> None:
        version = self._run(self._version(b""))

        self._assert_failed(version)
        self.assertIn("pusty", version.processing_error)

    def test_malformed_csv_fails_with_reason(self) -> None:
        self._assert_failed(self._run(self._version(b"a,b\n1,2\n3,4,5\n")))

    def test_non_utf8_file_fails_with_reason(self) -> None:
        version = self._run(self._version("imię\nŁódź\n".encode("cp1250")))

        self._assert_failed(version)
        self.assertIn("UTF-8", version.processing_error)

    def test_missing_file_fails_with_reason(self) -> None:
        version = self._version()
        delete_dataset_file(version.file_path)

        version = self._run(version)

        self._assert_failed(version)
        self.assertIn("nie istnieje", version.processing_error)

    def test_failure_after_saving_columns_leaves_no_partial_result(self) -> None:
        # row_count=-1 łamie ograniczenie PositiveIntegerField dopiero przy UPDATE wersji,
        # czyli po zapisaniu kolumn w tej samej transakcji.
        broken = CsvProfile(row_count=-1, columns=[ColumnProfile("a", "integer")])
        version = self._version()
        with patch("apps.catalog.tasks.profile_csv", return_value=broken):
            version = self._run(version)

        self._assert_failed(version)

    # --- idempotencja ----------------------------------------------------------------------

    def test_only_pending_versions_are_processed(self) -> None:
        for status in (Status.RUNNING, Status.DONE, Status.FAILED):
            with self.subTest(status=status):
                version = self._version(processing_status=status, row_count=7)
                with patch("apps.catalog.tasks.profile_csv") as profile_csv:
                    result = profile_dataset_version.delay(version.pk)

                profile_csv.assert_not_called()
                self.assertIsNone(result.get())
                version.refresh_from_db()
                self.assertEqual(version.processing_status, status)
                self.assertEqual(version.row_count, 7)

    def test_unknown_version_is_skipped(self) -> None:
        self.assertIsNone(profile_dataset_version.delay(999_999).get())
