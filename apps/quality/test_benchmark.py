"""Test komendy pomiaru pełnej ścieżki IAP-102."""
from __future__ import annotations

import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.catalog.models import Dataset, DatasetVersion
from apps.quality.models import QualityAssessment


class BenchmarkQualityPipelineTests(TestCase):
    def test_command_measures_pipeline_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            storage = {
                **settings.STORAGES,
                "datasets": {
                    "BACKEND": "apps.catalog.storage.DatasetFileSystemStorage",
                    "OPTIONS": {"location": Path(temporary_directory).resolve()},
                },
            }
            # TestCase nie zatwierdza transakcji; wykonujemy callback w tej samej
            # transakcji, aby zadanie Celery w trybie eager dokończyło ocenę.
            with override_settings(STORAGES=storage), patch(
                "apps.quality.tasks.transaction.on_commit", side_effect=lambda callback: callback()
            ):
                output = StringIO()
                call_command(
                    "benchmark_quality_pipeline", rows=3, repeat=1, timeout=10, stdout=output
                )
                self.assertIn("3 wierszy × 16 kolumn", output.getvalue())
                self.assertIn("NFR-3", output.getvalue())
                self.assertFalse(Dataset.objects.exists())
                self.assertFalse(DatasetVersion.objects.exists())
                self.assertFalse(QualityAssessment.objects.exists())
                self.assertFalse(get_user_model().objects.filter(username__startswith="benchmark_").exists())
                self.assertEqual(list(Path(temporary_directory).iterdir()), [])
