"""Pomiar pełnej ścieżki profilowania i oceny jakości przez Celery (IAP-102)."""
from __future__ import annotations

import io
import statistics
import time
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.catalog.models import Dataset, DatasetVersion
from apps.catalog.storage import delete_dataset_file, save_dataset_file
from apps.catalog.synthetic_data import COLUMNS, write_synthetic_csv
from apps.catalog.tasks import profile_dataset_version
from apps.quality.models import QualityAssessment

NFR3_LIMIT_SECONDS = 15.0
POLL_INTERVAL_SECONDS = 0.1


class Command(BaseCommand):
    help = "Mierzy czas od zlecenia profilowania do zakończenia oceny na syntetycznym CSV."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--rows", type=int, default=100_000, help="Liczba wierszy (domyślnie 100 000).")
        parser.add_argument("--repeat", type=int, default=3, help="Liczba przebiegów (domyślnie 3).")
        parser.add_argument("--timeout", type=int, default=120, help="Limit sekund na przebieg (domyślnie 120).")

    def handle(self, *args, rows: int, repeat: int, timeout: int, **options) -> None:
        if rows < 1 or repeat < 1 or timeout < 1:
            raise CommandError("Liczba wierszy, przebiegów i limit czasu muszą być dodatnie.")

        stream = io.BytesIO()
        stats = write_synthetic_csv(stream, rows=rows)
        user = get_user_model().objects.create_user(username=f"benchmark_{uuid4().hex}")
        timings: list[float] = []
        try:
            for attempt in range(1, repeat + 1):
                dataset = None
                file_key = None
                try:
                    stream.seek(0)
                    file_key = save_dataset_file(stream, filename="benchmark.csv")
                    dataset = Dataset.objects.create(name=f"Benchmark IAP-102 {uuid4().hex}")
                    version = DatasetVersion.objects.create(
                        dataset=dataset,
                        version_no=1,
                        file_path=file_key,
                        uploaded_by=user,
                    )
                    started = time.perf_counter()
                    profile_dataset_version.delay(version.pk)
                    assessment = self._wait_for_assessment(version, timeout)
                    elapsed = time.perf_counter() - started
                    if version.row_count != rows or version.columns.count() != len(COLUMNS):
                        raise CommandError("Profilowanie zwróciło nieprawidłowy rozmiar zbioru.")
                    timings.append(elapsed)
                    self.stdout.write(
                        f"Przebieg {attempt}/{repeat}: {elapsed:.2f} s, DQS={assessment.dqs}."
                    )
                finally:
                    try:
                        if dataset is not None:
                            dataset.delete()
                    finally:
                        if file_key is not None:
                            delete_dataset_file(file_key)
        finally:
            user.delete()
            stream.close()

        median = statistics.median(timings)
        verdict = "OK" if max(timings) < NFR3_LIMIT_SECONDS else "PRZEKROCZONY"
        self.stdout.write(
            f"Syntetyczny CSV: {rows} wierszy × {len(COLUMNS)} kolumn, "
            f"{stats.bytes_written / (1024 * 1024):.2f} MiB. "
            f"Czas od zlecenia profilowania do DONE oceny: "
            f"min={min(timings):.2f} s, mediana={median:.2f} s, max={max(timings):.2f} s. "
            f"NFR-3 (< {NFR3_LIMIT_SECONDS:g} s każdy przebieg): {verdict}."
        )

    @staticmethod
    def _wait_for_assessment(version: DatasetVersion, timeout: int) -> QualityAssessment:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            version.refresh_from_db()
            if version.processing_status == DatasetVersion.ProcessingStatus.FAILED:
                raise CommandError(f"Profilowanie nie powiodło się: {version.processing_error}")
            if version.processing_status == DatasetVersion.ProcessingStatus.DONE:
                assessment = version.quality_assessments.order_by("-pk").first()
                if assessment is not None:
                    if assessment.status == QualityAssessment.Status.DONE:
                        return assessment
                    if assessment.status == QualityAssessment.Status.FAILED:
                        raise CommandError(f"Ocena nie powiodła się: {assessment.error}")
            time.sleep(POLL_INTERVAL_SECONDS)
        raise CommandError("Przekroczono czas oczekiwania na zakończenie oceny. Czy worker działa?")
