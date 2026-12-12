from __future__ import annotations

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from apps.audit.models import AuditAction, AuditLog
from apps.audit.services import log_audit_event
from apps.catalog.models import Dataset, DatasetVersion

from .audit import assessment_audit_state, rule_audit_state, settings_audit_state
from .models import QualityAssessment, QualityRule, QualitySettings, default_weights

User = get_user_model()

DIMENSIONS = ("completeness", "uniqueness", "accuracy", "consistency", "timeliness")


class QualityModelsTestBase(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username="quality_models_user")
        cls.dataset = Dataset.objects.create(name="Zbiór testowy")
        cls.version = DatasetVersion.objects.create(
            dataset=cls.dataset, version_no=1, file_path="key-1.csv", uploaded_by=cls.user
        )

    def _assessment(self, **kwargs) -> QualityAssessment:
        return QualityAssessment.objects.create(version=self.version, **kwargs)


class QualitySettingsTests(QualityModelsTestBase):
    def test_migration_creates_single_default_row(self) -> None:
        self.assertEqual(QualitySettings.objects.count(), 1)
        s = QualitySettings.objects.get()
        self.assertEqual(s.pk, 1)
        self.assertEqual(s.dimension_threshold, 95.0)
        self.assertEqual(s.dqs_threshold, 80.0)
        self.assertEqual(set(s.weights), set(DIMENSIONS))
        self.assertEqual(set(s.weights.values()), {1})

    def test_load_returns_the_same_row_every_time(self) -> None:
        first = QualitySettings.load()
        second = QualitySettings.load()
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(QualitySettings.objects.count(), 1)

    def test_load_recreates_defaults_if_row_is_missing(self) -> None:
        # zwykły QuerySet omija blokadę z QualitySettingsQuerySet
        models.QuerySet(QualitySettings)._raw_delete(QualitySettings.objects.db)
        s = QualitySettings.load()
        self.assertEqual(QualitySettings.objects.count(), 1)
        self.assertEqual(s.dqs_threshold, 80.0)

    def test_changes_are_saved_in_the_same_row(self) -> None:
        s = QualitySettings.load()
        s.dqs_threshold = 70.0
        s.weights = {**s.weights, "accuracy": 3}
        s.save()
        self.assertEqual(QualitySettings.objects.count(), 1)
        reloaded = QualitySettings.load()
        self.assertEqual(reloaded.dqs_threshold, 70.0)
        self.assertEqual(reloaded.weights["accuracy"], 3)

    def test_second_row_cannot_be_created(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            QualitySettings.objects.create()
        self.assertEqual(QualitySettings.objects.count(), 1)

    def test_row_with_other_id_rejected_by_database(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            QualitySettings.objects.bulk_create([QualitySettings(pk=2)])
        self.assertEqual(QualitySettings.objects.count(), 1)

    def test_instance_delete_is_blocked(self) -> None:
        with self.assertRaises(ProtectedError):
            QualitySettings.load().delete()
        self.assertEqual(QualitySettings.objects.count(), 1)

    def test_queryset_delete_is_blocked(self) -> None:
        s = QualitySettings.load()
        s.dqs_threshold = 70.0
        s.save()
        for queryset in (QualitySettings.objects.all(), QualitySettings.objects.filter(pk=1)):
            with self.assertRaises(ProtectedError):
                queryset.delete()
            with self.assertRaises(ProtectedError):
                queryset._raw_delete(queryset.db)
        self.assertEqual(QualitySettings.load().dqs_threshold, 70.0)

    def test_default_weights_are_not_shared_between_instances(self) -> None:
        a = QualitySettings()
        b = QualitySettings()
        self.assertIsNot(a.weights, b.weights)
        a.weights["accuracy"] = 5
        self.assertEqual(b.weights["accuracy"], 1)
        self.assertEqual(default_weights()["accuracy"], 1)

    def test_threshold_out_of_range_rejected_by_validators(self) -> None:
        for field in ("dimension_threshold", "dqs_threshold"):
            for bad in (-1.0, 100.5):
                with self.subTest(field=field, value=bad):
                    s = QualitySettings.load()
                    setattr(s, field, bad)
                    with self.assertRaises(ValidationError) as ctx:
                        s.full_clean()
                    self.assertIn(field, ctx.exception.error_dict)

    def test_threshold_out_of_range_rejected_by_database(self) -> None:
        for field in ("dimension_threshold", "dqs_threshold"):
            with self.subTest(field=field):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    QualitySettings.objects.filter(pk=1).update(**{field: 101.0})


class QualityAssessmentTests(QualityModelsTestBase):
    def test_defaults(self) -> None:
        a = self._assessment()
        self.assertEqual(a.status, QualityAssessment.Status.PENDING)
        self.assertEqual(a.error, "")
        self.assertIsNone(a.started_at)
        self.assertIsNone(a.evaluated_at)
        self.assertEqual(a.column_details, {})

    def test_unassessed_dimensions_are_null_not_zero(self) -> None:
        a = self._assessment()
        a.refresh_from_db()
        for field in (*DIMENSIONS, "dqs"):
            with self.subTest(field=field):
                self.assertIsNone(getattr(a, field))

    def test_zero_is_a_valid_score_distinct_from_null(self) -> None:
        a = self._assessment(completeness=0.0)
        a.refresh_from_db()
        self.assertEqual(a.completeness, 0.0)
        self.assertIsNone(a.uniqueness)

    def test_boundaries_0_and_100_are_accepted(self) -> None:
        a = self._assessment(completeness=0.0, accuracy=100.0, dqs=100.0)
        a.full_clean()

    def test_score_out_of_range_rejected_by_validators(self) -> None:
        for field in (*DIMENSIONS, "dqs"):
            for bad in (-0.1, 100.1):
                with self.subTest(field=field, value=bad):
                    a = QualityAssessment(version=self.version, **{field: bad})
                    with self.assertRaises(ValidationError) as ctx:
                        a.full_clean()
                    self.assertIn(field, ctx.exception.error_dict)

    def test_score_out_of_range_rejected_by_database(self) -> None:
        for field in (*DIMENSIONS, "dqs"):
            for bad in (-1.0, 101.0):
                with self.subTest(field=field, value=bad):
                    with self.assertRaises(IntegrityError), transaction.atomic():
                        self._assessment(**{field: bad})

    def test_each_assessment_is_a_separate_row_and_older_stay(self) -> None:
        first = self._assessment(status=QualityAssessment.Status.DONE, dqs=70.0)
        second = self._assessment(status=QualityAssessment.Status.DONE, dqs=90.0)
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(self.version.quality_assessments.count(), 2)
        first.refresh_from_db()
        self.assertEqual(first.dqs, 70.0)
        self.assertEqual(list(self.version.quality_assessments.all()), [second, first])

    def test_failed_assessment_keeps_error_and_start_time(self) -> None:
        started = timezone.now() - timedelta(seconds=3)
        a = self._assessment(
            status=QualityAssessment.Status.FAILED, error="Limit czasu", started_at=started
        )
        a.refresh_from_db()
        self.assertEqual(a.error, "Limit czasu")
        self.assertEqual(a.started_at, started)

    def test_deleting_version_deletes_its_assessments(self) -> None:
        self._assessment()
        self.version.delete()
        self.assertEqual(QualityAssessment.objects.count(), 0)


class QualityRuleTests(QualityModelsTestBase):
    def test_create_rule_with_params(self) -> None:
        rule = QualityRule.objects.create(
            dataset=self.dataset,
            dimension=QualityRule.Dimension.ACCURACY,
            kind=QualityRule.Kind.RANGE,
            columns=["dochod"],
            params={"min": 0, "max": 100000},
            created_by=self.user,
        )
        rule.refresh_from_db()
        self.assertEqual(rule.columns, ["dochod"])
        self.assertEqual(rule.params, {"min": 0, "max": 100000})

    def test_defaults_for_columns_and_params(self) -> None:
        rule = QualityRule.objects.create(
            dataset=self.dataset,
            dimension=QualityRule.Dimension.CONSISTENCY,
            kind=QualityRule.Kind.CROSS_COLUMN,
            created_by=self.user,
        )
        self.assertEqual(rule.columns, [])
        self.assertEqual(rule.params, {})

    def test_invalid_dimension_and_kind_rejected_by_validation(self) -> None:
        rule = QualityRule(
            dataset=self.dataset, dimension="TIMELINESS", kind="OTHER", created_by=self.user
        )
        with self.assertRaises(ValidationError) as ctx:
            rule.full_clean()
        self.assertIn("dimension", ctx.exception.error_dict)
        self.assertIn("kind", ctx.exception.error_dict)

    def test_deleting_dataset_deletes_rules(self) -> None:
        QualityRule.objects.create(
            dataset=self.dataset,
            dimension=QualityRule.Dimension.ACCURACY,
            kind=QualityRule.Kind.REGEX,
            columns=["email"],
            created_by=self.user,
        )
        self.dataset.delete()
        self.assertEqual(QualityRule.objects.count(), 0)


class QualityAuditStateTests(QualityModelsTestBase):
    def test_rule_state_has_no_params_or_dictionary_values(self) -> None:
        rule = QualityRule.objects.create(
            dataset=self.dataset,
            dimension=QualityRule.Dimension.ACCURACY,
            kind=QualityRule.Kind.ALLOWED_VALUES,
            columns=["kraj"],
            params={"values": ["PL", "DE"]},
            created_by=self.user,
        )
        state = rule_audit_state(rule)
        self.assertEqual(state["id"], rule.pk)
        self.assertEqual(state["kind"], "ALLOWED_VALUES")
        self.assertNotIn("params", state)
        self.assertNotIn("PL", str(state))

    def test_settings_state(self) -> None:
        state = settings_audit_state(QualitySettings.load())
        self.assertEqual(state["dimension_threshold"], 95.0)
        self.assertEqual(state["dqs_threshold"], 80.0)
        self.assertEqual(set(state["weights"]), set(DIMENSIONS))

    def test_assessment_state_has_no_column_details(self) -> None:
        a = self._assessment(column_details={"dochod": {"violations": 3}})
        state = assessment_audit_state(a)
        self.assertEqual(state, {"id": a.pk, "version_id": self.version.pk, "status": "PENDING"})

    def test_quality_actions_can_be_logged(self) -> None:
        rule = QualityRule.objects.create(
            dataset=self.dataset,
            dimension=QualityRule.Dimension.ACCURACY,
            kind=QualityRule.Kind.RANGE,
            columns=["dochod"],
            params={"min": 0},
            created_by=self.user,
        )
        settings = QualitySettings.load()
        assessment = self._assessment()
        cases = [
            (AuditAction.QUALITY_RULE_CREATED, "quality_rule", rule.pk, None, rule_audit_state(rule)),
            (AuditAction.QUALITY_RULE_DELETED, "quality_rule", rule.pk, rule_audit_state(rule), None),
            (
                AuditAction.QUALITY_SETTINGS_CHANGED,
                "quality_settings",
                settings.pk,
                settings_audit_state(settings),
                settings_audit_state(settings),
            ),
            (
                AuditAction.QUALITY_ASSESSMENT_REQUESTED,
                "quality_assessment",
                assessment.pk,
                None,
                assessment_audit_state(assessment),
            ),
        ]
        for action, object_type, object_id, before, after in cases:
            with self.subTest(action=action):
                log_audit_event(
                    action=action,
                    object_type=object_type,
                    object_id=object_id,
                    actor=self.user,
                    before=before,
                    after=after,
                )
                self.assertTrue(
                    AuditLog.objects.filter(action=action, object_id=str(object_id)).exists()
                )
