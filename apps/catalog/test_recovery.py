"""Testy ponawiania profilowania zawieszonych wersji (IAP-79)."""
from __future__ import annotations

import logging
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.catalog.models import Dataset, DatasetVersion
from apps.catalog.profiling import ColumnProfile, CsvProfile, ProfilingError
from apps.catalog.recovery import find_stuck_versions, requeue_stuck_versions
from apps.catalog.storage import save_dataset_file
from apps.catalog.tasks import profile_dataset_version

User = get_user_model()
Status = DatasetVersion.ProcessingStatus

SECRET_VALUES = ("44051401359", "jan.kowalski@example.com", "Kowalski")
CSV_WITH_PII = (
    "id;nazwisko;pesel;email\n"
    "1;Kowalski;44051401359;jan.kowalski@example.com\n"
    "2;Nowak;02270803628;anna.nowak@example.com\n"
).encode("utf-8")

DELAY = "apps.catalog.recovery.profile_dataset_version.delay"


@override_settings(DATASET_PROFILING_STUCK_MINUTES=15)
class RecoveryTestCase(TestCase):
    """Wspólne przygotowanie: tymczasowy magazyn plików i fabryka wersji w zadanym stanie."""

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

    def _version(
        self,
        status: str,
        uploaded_minutes_ago: int,
        started_minutes_ago: int | None = None,
        file_path: str | None = None,
    ) -> DatasetVersion:
        dataset = Dataset.objects.create(name="Wnioski kredytowe")
        version = DatasetVersion.objects.create(
            dataset=dataset,
            version_no=1,
            file_path=file_path or save_dataset_file(CSV_WITH_PII, filename="dane.csv"),
            uploaded_by=self.user,
        )
        now = timezone.now()
        DatasetVersion.objects.filter(pk=version.pk).update(
            processing_status=status,
            uploaded_at=now - timedelta(minutes=uploaded_minutes_ago),
            processing_started_at=(
                None if started_minutes_ago is None else now - timedelta(minutes=started_minutes_ago)
            ),
        )
        version.refresh_from_db()
        return version

    @staticmethod
    def _reload(version: DatasetVersion) -> DatasetVersion:
        version.refresh_from_db()
        return version


class RequeueStuckVersionsTests(RecoveryTestCase):
    # --- kryterium: zawieszona wersja kończy w DONE albo FAILED ---------------------------

    def test_stuck_pending_is_processed_to_done(self) -> None:
        version = self._version(Status.PENDING, uploaded_minutes_ago=20)

        result = requeue_stuck_versions()

        version = self._reload(version)
        self.assertEqual(version.processing_status, Status.DONE)
        self.assertEqual(version.row_count, 2)
        self.assertEqual(version.columns.count(), 4)
        self.assertEqual(result.requeued_ids, [version.pk])
        self.assertEqual(result.reset_running_ids, [])

    def test_stuck_running_is_reset_and_processed_to_done(self) -> None:
        version = self._version(Status.RUNNING, uploaded_minutes_ago=40, started_minutes_ago=30)

        result = requeue_stuck_versions()

        version = self._reload(version)
        self.assertEqual(version.processing_status, Status.DONE)
        self.assertEqual(result.reset_running_ids, [version.pk])
        self.assertEqual(result.requeued_ids, [version.pk])

    def test_running_without_start_time_uses_upload_time(self) -> None:
        """Wiersze sprzed migracji 0002 nie mają processing_started_at."""
        version = self._version(Status.RUNNING, uploaded_minutes_ago=20, started_minutes_ago=None)

        requeue_stuck_versions()

        self.assertEqual(self._reload(version).processing_status, Status.DONE)

    def test_stuck_version_with_missing_file_ends_failed(self) -> None:
        version = self._version(
            Status.PENDING,
            uploaded_minutes_ago=20,
            file_path="00000000-0000-4000-8000-000000000000.csv",
        )

        requeue_stuck_versions()

        version = self._reload(version)
        self.assertEqual(version.processing_status, Status.FAILED)
        self.assertNotEqual(version.processing_error, "")

    # --- kryterium: wersje młodsze niż próg nie są ruszane --------------------------------

    def test_versions_younger_than_threshold_are_untouched(self) -> None:
        pending = self._version(Status.PENDING, uploaded_minutes_ago=5)
        running = self._version(Status.RUNNING, uploaded_minutes_ago=10, started_minutes_ago=5)

        with patch(DELAY) as delay:
            result = requeue_stuck_versions()

        delay.assert_not_called()
        self.assertEqual(result.found, 0)
        self.assertEqual(self._reload(pending).processing_status, Status.PENDING)
        running = self._reload(running)
        self.assertEqual(running.processing_status, Status.RUNNING)
        self.assertIsNotNone(running.processing_started_at)

    def test_running_measured_from_start_not_from_upload(self) -> None:
        """Długo czekała w kolejce, ale profilowanie ruszyło przed chwilą - nie ruszamy."""
        version = self._version(Status.RUNNING, uploaded_minutes_ago=60, started_minutes_ago=2)

        with patch(DELAY) as delay:
            requeue_stuck_versions()

        delay.assert_not_called()
        self.assertEqual(self._reload(version).processing_status, Status.RUNNING)

    def test_finished_versions_are_untouched(self) -> None:
        done = self._version(Status.DONE, uploaded_minutes_ago=120, started_minutes_ago=119)
        failed = self._version(Status.FAILED, uploaded_minutes_ago=120, started_minutes_ago=119)

        with patch(DELAY) as delay:
            requeue_stuck_versions()

        delay.assert_not_called()
        self.assertEqual(self._reload(done).processing_status, Status.DONE)
        self.assertEqual(self._reload(failed).processing_status, Status.FAILED)

    def test_threshold_comes_from_settings(self) -> None:
        version = self._version(Status.PENDING, uploaded_minutes_ago=30)

        with override_settings(DATASET_PROFILING_STUCK_MINUTES=60), patch(DELAY) as delay:
            self.assertFalse(find_stuck_versions().exists())
            requeue_stuck_versions()

        delay.assert_not_called()
        self.assertEqual(self._reload(version).processing_status, Status.PENDING)

    # --- kryterium: brak podwójnego przetwarzania -----------------------------------------

    def test_duplicate_message_does_not_process_twice(self) -> None:
        version = self._version(Status.PENDING, uploaded_minutes_ago=20)
        requeue_stuck_versions()
        version = self._reload(version)
        self.assertEqual(version.processing_status, Status.DONE)
        columns_before = list(version.columns.values_list("pk", flat=True))

        # Stara wiadomość z kolejki dociera już po przetworzeniu.
        self.assertIsNone(profile_dataset_version.delay(version.pk).get())

        version = self._reload(version)
        self.assertEqual(version.processing_status, Status.DONE)
        self.assertEqual(list(version.columns.values_list("pk", flat=True)), columns_before)

    def test_second_run_finds_nothing(self) -> None:
        self._version(Status.PENDING, uploaded_minutes_ago=20)
        requeue_stuck_versions()

        with patch(DELAY) as delay:
            result = requeue_stuck_versions()

        delay.assert_not_called()
        self.assertEqual(result.found, 0)

    # --- niedostępna kolejka --------------------------------------------------------------

    def test_queue_unavailable_leaves_version_pending(self) -> None:
        version = self._version(Status.RUNNING, uploaded_minutes_ago=40, started_minutes_ago=30)

        with patch(DELAY, side_effect=ConnectionError("redis down")):
            result = requeue_stuck_versions()

        self.assertEqual(result.failed_ids, [version.pk])
        self.assertEqual(result.requeued_ids, [])
        version = self._reload(version)
        self.assertEqual(version.processing_status, Status.PENDING)
        self.assertIsNone(version.processing_started_at)

    # --- znacznik czasu startu ------------------------------------------------------------

    def test_task_sets_processing_started_at(self) -> None:
        version = self._version(Status.PENDING, uploaded_minutes_ago=0)
        before = timezone.now()

        profile_dataset_version.delay(version.pk)

        version = self._reload(version)
        self.assertEqual(version.processing_status, Status.DONE)
        self.assertGreaterEqual(version.processing_started_at, before)

    # --- kryterium: logi bez wartości z plików --------------------------------------------

    def test_logs_contain_only_ids_and_counts(self) -> None:
        self._version(Status.PENDING, uploaded_minutes_ago=20)
        self._version(Status.RUNNING, uploaded_minutes_ago=40, started_minutes_ago=30)

        with self.assertLogs("apps.catalog", level=logging.DEBUG) as logs:
            requeue_stuck_versions()

        output = "\n".join(logs.output)
        self.assertIn("znaleziono=2", output)
        for secret in SECRET_VALUES:
            self.assertNotIn(secret, output)


class SupersededRunTests(RecoveryTestCase):
    """Stary przebieg nie nadpisuje wyniku nowszego, gdy wersję cofnięto w trakcie (IAP-79)."""

    OLD = CsvProfile(row_count=99, columns=[ColumnProfile("stara_kolumna", "integer")])
    NEW = CsvProfile(row_count=2, columns=[ColumnProfile("nowa_kolumna", "string")])

    def _run_with_takeover(self, version: DatasetVersion, old_result) -> object:
        """Podczas pierwszego przebiegu: requeue cofa wersję do PENDING, drugi worker ją kończy."""
        calls: list[int] = []

        def fake_profile(stream):
            calls.append(1)
            if len(calls) == 1:
                # To samo, co robi requeue_stuck_versions z zawieszonym RUNNING.
                DatasetVersion.objects.filter(pk=version.pk).update(
                    processing_status=Status.PENDING, processing_started_at=None
                )
                self.assertEqual(profile_dataset_version(version.pk), Status.DONE)
                if isinstance(old_result, Exception):
                    raise old_result
                return old_result
            return self.NEW

        with patch("apps.catalog.tasks.profile_csv", side_effect=fake_profile), self.assertLogs(
            "apps.catalog.tasks", level=logging.WARNING
        ) as logs:
            result = profile_dataset_version(version.pk)

        self.assertEqual(len(calls), 2)
        self.assertIn("przejął nowszy przebieg", "\n".join(logs.output))
        return result

    def _assert_new_result_kept(self, version: DatasetVersion) -> None:
        version = self._reload(version)
        self.assertEqual(version.processing_status, Status.DONE)
        self.assertEqual(version.row_count, 2)
        self.assertEqual(list(version.columns.values_list("name", flat=True)), ["nowa_kolumna"])

    def test_old_run_does_not_overwrite_done(self) -> None:
        version = self._version(Status.PENDING, uploaded_minutes_ago=0)

        result = self._run_with_takeover(version, self.OLD)

        self.assertIsNone(result)
        self._assert_new_result_kept(version)

    def test_old_run_failure_does_not_mark_failed(self) -> None:
        version = self._version(Status.PENDING, uploaded_minutes_ago=0)

        result = self._run_with_takeover(version, ProfilingError("Plik jest uszkodzony."))

        self.assertIsNone(result)
        version = self._reload(version)
        self.assertEqual(version.processing_error, "")
        self._assert_new_result_kept(version)


class WorkerReadySignalTests(RecoveryTestCase):
    def test_worker_start_requeues_stuck_versions(self) -> None:
        from celery.signals import worker_ready

        version = self._version(Status.RUNNING, uploaded_minutes_ago=40, started_minutes_ago=30)

        worker_ready.send(sender=None)

        self.assertEqual(self._reload(version).processing_status, Status.DONE)

    def test_error_does_not_stop_worker(self) -> None:
        from apps.catalog.tasks import requeue_stuck_versions_on_worker_ready

        with patch(
            "apps.catalog.recovery.requeue_stuck_versions", side_effect=RuntimeError("db down")
        ), self.assertLogs("apps.catalog.tasks", level=logging.ERROR) as logs:
            requeue_stuck_versions_on_worker_ready()

        self.assertIn("RuntimeError", "\n".join(logs.output))


class RequeueStuckVersionsCommandTests(RecoveryTestCase):
    def _call(self, *args: str) -> str:
        out = StringIO()
        call_command("requeue_stuck_versions", *args, stdout=out)
        return out.getvalue()

    def test_command_requeues_stuck_versions(self) -> None:
        pending = self._version(Status.PENDING, uploaded_minutes_ago=20)
        running = self._version(Status.RUNNING, uploaded_minutes_ago=40, started_minutes_ago=30)
        young = self._version(Status.PENDING, uploaded_minutes_ago=1)

        output = self._call()

        self.assertIn("Znaleziono: 2", output)
        self.assertIn("cofnięto z RUNNING: 1", output)
        self.assertEqual(self._reload(pending).processing_status, Status.DONE)
        self.assertEqual(self._reload(running).processing_status, Status.DONE)
        self.assertEqual(self._reload(young).processing_status, Status.PENDING)

    def test_minutes_option_overrides_setting(self) -> None:
        version = self._version(Status.PENDING, uploaded_minutes_ago=20)

        output = self._call("--minutes", "30")

        self.assertIn("Próg: 30 min", output)
        self.assertEqual(self._reload(version).processing_status, Status.PENDING)

    def test_minutes_must_be_positive(self) -> None:
        with self.assertRaises(CommandError):
            self._call("--minutes", "0")

    def test_command_fails_when_queue_unavailable(self) -> None:
        self._version(Status.PENDING, uploaded_minutes_ago=20)

        with patch(DELAY, side_effect=ConnectionError("redis down")), self.assertRaises(CommandError):
            self._call()
