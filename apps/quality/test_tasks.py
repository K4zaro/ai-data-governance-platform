"""Testy oceny w tle i ponawiania dla IAP-87."""
from __future__ import annotations

import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog
from apps.catalog.models import Dataset, DatasetVersion
from apps.catalog.storage import save_dataset_file
from apps.catalog.tasks import profile_dataset_version
from apps.quality.models import QualityAssessment, QualityRule, QualitySettings
from apps.quality.recovery import requeue_stuck_assessments
from apps.quality.scoring import assess_csv
from apps.quality.tasks import assess_dataset_version, create_assessment

User = get_user_model()
CSV = b"id;name\n1;Alice\n2;Bob\n2;Charlie\n"
RULES_CSV = (
    b"id;age;start;end\n"
    b"1;30;2026-01-01;2026-01-02\n"
    b"2;-5;2026-03-01;2026-02-01\n"
    b"3;40;2026-01-01;2026-01-05\n"
)


class AssessmentTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        storage = override_settings(STORAGES={
            **settings.STORAGES,
            "datasets": {
                "BACKEND": "apps.catalog.storage.DatasetFileSystemStorage",
                "OPTIONS": {"location": Path(self.tmp.name).resolve()},
            },
        })
        storage.enable()
        self.addCleanup(storage.disable)
        self.owner = User.objects.create_user(username="owner", password="password")
        self.steward = User.objects.create_user(username="steward", password="password")
        self.other = User.objects.create_user(username="other", password="password")
        self.admin = User.objects.create_user(username="admin", password="password")
        self.steward.groups.add(Group.objects.get(name=Role.DATA_STEWARD.value))
        self.admin.groups.add(Group.objects.get(name=Role.ADMIN.value))
        self.dataset = Dataset.objects.create(name="Test", refresh_sla_days=7, key_columns=["id"])
        self.dataset.assignments.create(user=self.steward, assigned_by=self.owner, role="STEWARD")
        self.version = DatasetVersion.objects.create(
            dataset=self.dataset, version_no=1, uploaded_by=self.owner,
            file_path=save_dataset_file(CSV, filename="data.csv"),
            processing_status=DatasetVersion.ProcessingStatus.DONE,
        )

    def test_worker_calculates_from_database_and_keeps_history(self):
        first = QualityAssessment.objects.create(version=self.version)
        self.assertEqual(assess_dataset_version.delay(first.pk).get(), QualityAssessment.Status.DONE)
        first.refresh_from_db()
        self.assertEqual(first.completeness, 100)
        self.assertAlmostEqual(first.uniqueness, 66.67)
        self.assertAlmostEqual(first.dqs, 88.89)
        self.assertIsNone(first.accuracy)
        self.assertIsNone(assess_dataset_version.delay(first.pk).get())
        self.assertEqual(QualityAssessment.objects.count(), 1)

        self.dataset.key_columns = []
        self.dataset.save(update_fields=["key_columns"])
        second = QualityAssessment.objects.create(version=self.version)
        assess_dataset_version.delay(second.pk)
        second.refresh_from_db()
        self.assertEqual(second.uniqueness, 100)
        self.assertEqual(QualityAssessment.objects.count(), 2)

        QualitySettings.objects.update(weights={
            "completeness": 0, "uniqueness": 1, "accuracy": 0,
            "consistency": 0, "timeliness": 0,
        })
        third = QualityAssessment.objects.create(version=self.version)
        assess_dataset_version.delay(third.pk)
        third.refresh_from_db()
        self.assertEqual(third.dqs, 100)
        self.assertEqual(QualityAssessment.objects.count(), 3)

    def _assess(self, dataset, csv=RULES_CSV):
        version = DatasetVersion.objects.create(
            dataset=dataset, version_no=dataset.versions.count() + 1, uploaded_by=self.owner,
            file_path=save_dataset_file(csv, filename="data.csv"),
            processing_status=DatasetVersion.ProcessingStatus.DONE,
        )
        assessment = QualityAssessment.objects.create(version=version)
        self.assertEqual(assess_dataset_version.delay(assessment.pk).get(), QualityAssessment.Status.DONE)
        assessment.refresh_from_db()
        return assessment

    def _rule(self, dataset, kind, dimension, columns, params):
        return QualityRule.objects.create(
            dataset=dataset, kind=kind, dimension=dimension, columns=columns,
            params=params, created_by=self.owner,
        )

    def test_worker_applies_dataset_rules(self):
        range_rule = self._rule(self.dataset, "RANGE", "ACCURACY", ["age"], {"min": 0})
        self._rule(self.dataset, "CROSS_COLUMN", "CONSISTENCY", ["start", "end"],
                   {"operator": "<=", "compare_as": "date"})
        assessment = self._assess(self.dataset)
        self.assertAlmostEqual(assessment.accuracy, 66.67)
        self.assertAlmostEqual(assessment.consistency, 66.67)
        self.assertAlmostEqual(assessment.dqs, 86.67)  # (100 + 100 + 66,67 + 66,67 + 100) / 5
        details = assessment.column_details
        self.assertEqual(details["columns"]["age"]["violations"], 1)
        self.assertEqual(details["columns"]["start"]["violations"], 1)
        self.assertEqual(details["rules"]["accuracy"]["failed_rows"], 1)
        self.assertEqual(
            details["rules"]["accuracy"]["items"], [{"rule_id": range_rule.pk, "violations": 1}]
        )
        self.assertNotIn("2026-03-01", json.dumps(details))

    def test_worker_without_rules_leaves_accuracy_and_consistency_empty(self):
        assessment = self._assess(self.dataset)
        self.assertIsNone(assessment.accuracy)
        self.assertIsNone(assessment.consistency)
        self.assertNotIn("rules", assessment.column_details)

    def test_rule_with_missing_column_warns_and_assessment_is_done(self):
        rule = self._rule(self.dataset, "RANGE", "ACCURACY", ["nope"], {"min": 0})
        assessment = self._assess(self.dataset)
        self.assertIsNone(assessment.accuracy)
        warnings = [w for w in assessment.column_details["warnings"] if w["rule_id"] == rule.pk]
        self.assertEqual([w["code"] for w in warnings], ["RULE_COLUMN_MISSING"])

    def test_rules_of_another_dataset_are_not_applied(self):
        other = Dataset.objects.create(name="Other", key_columns=["id"])
        self._rule(other, "RANGE", "ACCURACY", ["age"], {"min": 0})
        assessment = self._assess(self.dataset)
        self.assertIsNone(assessment.accuracy)
        self.assertAlmostEqual(self._assess(other).accuracy, 66.67)  # własny zbiór reguły ją widzi

    def test_assessment_passes_through_pending_running_and_done(self):
        assessment = QualityAssessment.objects.create(version=self.version)
        self.assertEqual(assessment.status, QualityAssessment.Status.PENDING)

        def check_running(stream, **kwargs):
            assessment.refresh_from_db()
            self.assertEqual(assessment.status, QualityAssessment.Status.RUNNING)
            return assess_csv(stream, **kwargs)

        with patch("apps.quality.tasks.assess_csv", side_effect=check_running):
            self.assertEqual(
                assess_dataset_version.delay(assessment.pk).get(), QualityAssessment.Status.DONE
            )
        assessment.refresh_from_db()
        self.assertEqual(assessment.status, QualityAssessment.Status.DONE)

    def test_failed_assessment_does_not_store_file_values(self):
        self.version.file_path = "00000000-0000-4000-8000-000000000000.csv"
        self.version.save(update_fields=["file_path"])
        assessment = QualityAssessment.objects.create(version=self.version)
        self.assertEqual(assess_dataset_version.delay(assessment.pk).get(), QualityAssessment.Status.FAILED)
        assessment.refresh_from_db()
        self.assertTrue(assessment.error)
        self.assertNotIn("Alice", assessment.error)
        self.assertIsNone(assessment.dqs)

    def test_profiling_creates_and_enqueues_one_assessment(self):
        self.version.processing_status = DatasetVersion.ProcessingStatus.PENDING
        self.version.save(update_fields=["processing_status"])
        with self.captureOnCommitCallbacks(execute=True):
            profile_dataset_version.delay(self.version.pk)
        assessment = QualityAssessment.objects.get(version=self.version)
        self.assertEqual(assessment.status, QualityAssessment.Status.DONE)
        with self.captureOnCommitCallbacks(execute=True):
            profile_dataset_version.delay(self.version.pk)
        self.assertEqual(QualityAssessment.objects.filter(version=self.version).count(), 1)

    def test_recovery_requeues_old_pending_and_running_only(self):
        old = timezone.now() - timedelta(minutes=20)
        pending = QualityAssessment.objects.create(version=self.version)
        running = QualityAssessment.objects.create(version=self.version, status="RUNNING", started_at=old)
        fresh = QualityAssessment.objects.create(version=self.version)
        QualityAssessment.objects.filter(pk=pending.pk).update(created_at=old)
        enqueue = Mock()
        ids = requeue_stuck_assessments(timedelta(minutes=15), enqueue=enqueue)
        self.assertEqual(ids, [pending.pk, running.pk])
        self.assertEqual(enqueue.call_count, 2)
        running.refresh_from_db()
        fresh.refresh_from_db()
        self.assertEqual(running.status, QualityAssessment.Status.PENDING)
        self.assertIsNone(running.started_at)
        self.assertEqual(fresh.status, QualityAssessment.Status.PENDING)

    def test_old_worker_cannot_overwrite_requeued_assessment(self):
        assessment = QualityAssessment.objects.create(version=self.version)
        with patch("apps.quality.tasks.assess_csv") as scoring:
            def requeue_during_scoring(*args, **kwargs):
                QualityAssessment.objects.filter(pk=assessment.pk).update(
                    status=QualityAssessment.Status.PENDING, started_at=None
                )
                return scoring.return_value

            scoring.side_effect = requeue_during_scoring
            self.assertIsNone(assess_dataset_version.delay(assessment.pk).get())
        assessment.refresh_from_db()
        self.assertEqual(assessment.status, QualityAssessment.Status.PENDING)
        self.assertIsNone(assessment.dqs)

    def test_reassess_requires_assigned_steward_or_admin(self):
        url = reverse("catalog:dataset_reassess", args=[self.dataset.pk, self.version.version_no])
        for user in (self.other, self.owner):
            self.client.force_login(user)
            before = AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count()
            self.assertEqual(self.client.post(url).status_code, 403)
            self.assertEqual(
                AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count(), before + 1
            )
        for user in (self.steward, self.admin):
            self.client.force_login(user)
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(url)
            self.assertEqual(response.status_code, 302)
        self.assertEqual(QualityAssessment.objects.filter(version=self.version).count(), 2)

    def test_reassess_rejects_unprocessed_version(self):
        self.version.processing_status = DatasetVersion.ProcessingStatus.PENDING
        self.version.save(update_fields=["processing_status"])
        self.client.force_login(self.steward)
        url = reverse("catalog:dataset_reassess", args=[self.dataset.pk, self.version.version_no])
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertFalse(QualityAssessment.objects.exists())
