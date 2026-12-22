"""Test całej ścieżki na zbiorze demo „Wnioski kredytowe” (IAP-91, IAP-120).

Właściciel wgrywa plik z generatora (IAP-119), profilowanie i pierwsza ocena idą w tle,
Steward ustawia SLA i klucz (IAP-88), dodaje reguły demo (IAP-14) i zleca ponowną ocenę
(IAP-87). Dashboard (IAP-15) ma pokazać dokładnie wyniki znane z góry (EXPECTED_SCORES).
"""
from __future__ import annotations

import io
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.roles import Role
from apps.catalog.demo_credit import (
    COLUMNS,
    DEFECTS,
    DEMO_RULES,
    EXPECTED_SCORES,
    KEY_COLUMNS,
    ROWS,
    SLA_DAYS,
    demo_credit_rows,
    write_demo_credit_csv,
)
from apps.catalog.models import Dataset, DatasetAssignment, DatasetVersion
from apps.quality.models import QualityAssessment, QualityRule

User = get_user_model()
DIMENSIONS = ("completeness", "uniqueness", "accuracy", "consistency", "timeliness")


def make_user(username: str, role: Role):
    user = User.objects.create_user(username=username, password="StrongPassword123!")
    user.groups.add(Group.objects.get(name=role.value))
    return user


class DemoCreditFlowTests(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        storage = override_settings(
            STORAGES={
                **settings.STORAGES,
                "datasets": {
                    "BACKEND": "apps.catalog.storage.DatasetFileSystemStorage",
                    "OPTIONS": {"location": Path(tmp.name).resolve()},
                },
            }
        )
        storage.enable()
        self.addCleanup(storage.disable)
        self.owner = make_user("owner_demo", Role.DATA_OWNER)
        self.steward = make_user("steward_demo", Role.DATA_STEWARD)

        self.dataset = self._upload_demo_file()
        self.version = self.dataset.versions.get()
        self.dashboard_url = reverse("quality:dataset_dashboard", args=[self.dataset.pk])

    def _upload_demo_file(self) -> Dataset:
        buffer = io.BytesIO()
        write_demo_credit_csv(buffer)
        self.client.force_login(self.owner)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("catalog:dataset_upload"),
                {
                    "name": "Wnioski kredytowe",
                    "description": "Zbiór demo z IAP-91",
                    "tags": "demo, kredyty",
                    "file": SimpleUploadedFile("wnioski_kredytowe.csv", buffer.getvalue(), content_type="text/csv"),
                },
            )
        dataset = Dataset.objects.get()
        self.assertRedirects(response, reverse("catalog:dataset_detail", args=[dataset.pk]))
        return dataset

    def _configure_and_reassess(self) -> None:
        DatasetAssignment.objects.create(
            dataset=self.dataset, user=self.steward, role="STEWARD", assigned_by=self.owner
        )
        self.client.force_login(self.steward)
        response = self.client.post(
            reverse("catalog:dataset_evaluation_settings", args=[self.dataset.pk]),
            {"refresh_sla_days": str(SLA_DAYS), "key_columns": KEY_COLUMNS},
        )
        self.assertEqual(response.status_code, 302)
        for rule in DEMO_RULES:
            QualityRule.objects.create(dataset=self.dataset, created_by=self.steward, **rule)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("catalog:dataset_reassess", args=[self.dataset.pk, self.version.version_no])
            )
        self.assertEqual(response.status_code, 302)

    def test_upload_profiles_file_and_runs_first_assessment(self) -> None:
        self.version.refresh_from_db()
        self.assertEqual(self.version.processing_status, DatasetVersion.ProcessingStatus.DONE)
        self.assertEqual(self.version.row_count, ROWS)
        self.assertEqual(self.version.columns.count(), len(COLUMNS))
        first = self.version.quality_assessments.get()
        self.assertEqual(first.status, QualityAssessment.Status.DONE)
        # Bez reguł i SLA: poprawność, spójność i aktualność nieocenione, unikalność po całym wierszu.
        self.assertIsNone(first.accuracy)
        self.assertIsNone(first.consistency)
        self.assertIsNone(first.timeliness)
        self.assertEqual(first.uniqueness, EXPECTED_SCORES["uniqueness"])  # duplikaty to całe wiersze

    def test_dashboard_shows_expected_scores(self) -> None:
        self._configure_and_reassess()

        latest = self.version.quality_assessments.order_by("-pk").first()
        self.assertEqual(self.version.quality_assessments.count(), 2)
        self.assertEqual(latest.status, QualityAssessment.Status.DONE)
        for name, expected in EXPECTED_SCORES.items():
            with self.subTest(score=name):
                self.assertAlmostEqual(getattr(latest, name), expected, places=2)

        self.client.force_login(self.owner)  # dashboard widzi każdy zalogowany
        response = self.client.get(self.dashboard_url)

        self.assertEqual(response.context["assessment"], latest)
        cards = {card.key: card.score for card in response.context["cards"]}
        self.assertEqual(set(cards), set(DIMENSIONS))
        for name in DIMENSIONS:
            with self.subTest(card=name):
                self.assertAlmostEqual(cards[name], EXPECTED_SCORES[name], places=2)
        self.assertContains(response, "94,0%")  # poprawność
        self.assertContains(response, "Ostrzeżenie: poniżej progu 95%", count=1)
        self.assertNotContains(response, "Alert: poniżej progu")

    def test_dashboard_lists_known_defects(self) -> None:
        self._configure_and_reassess()

        response = self.client.get(self.dashboard_url)

        problems = {p.name: (p.missing, p.violations) for p in response.context["column_problems"]}
        self.assertEqual(problems["dochod_miesieczny"], (DEFECTS.missing_income, None))
        self.assertEqual(problems["wiek"], (0, DEFECTS.invalid_age))
        self.assertEqual(problems["email"], (0, DEFECTS.invalid_email))
        self.assertEqual(problems["cel_kredytu"], (0, DEFECTS.invalid_purpose))
        self.assertEqual(problems["data_decyzji"], (0, DEFECTS.decision_before_application))
        self.assertEqual(problems["data_wniosku"], (0, DEFECTS.decision_before_application))
        self.assertEqual(len(problems) + response.context["columns_without_problems"], len(COLUMNS))
        dataset_problems = response.context["dataset_problems"]
        self.assertEqual(dataset_problems["duplicates"], DEFECTS.duplicates)
        self.assertEqual(dataset_problems["key_columns"], KEY_COLUMNS)
        self.assertFalse(dataset_problems["stale"])
        self.assertEqual(dataset_problems["warnings"], [])

    def test_dashboard_shows_no_value_from_file(self) -> None:
        self._configure_and_reassess()

        page = self.client.get(self.dashboard_url).content.decode()

        index = {name: COLUMNS.index(name) for name in ("pesel", "email", "nazwisko", "kwota_kredytu")}
        for row in demo_credit_rows()[:30]:
            for name, position in index.items():
                with self.subTest(column=name, value=row[position]):
                    self.assertNotIn(row[position], page)
