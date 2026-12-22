from __future__ import annotations

from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from apps.catalog.models import Dataset, DatasetVersion
from apps.workflow.models import AccessRequest

from .models import AIRiskAssessment, ComplianceCheck

User = get_user_model()


class ComplianceModelsTestBase(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username="compliance_models_user")
        dataset = Dataset.objects.create(name="Zbiór zgodności")
        version = DatasetVersion.objects.create(
            dataset=dataset, version_no=1, file_path="key-1.csv", uploaded_by=cls.user
        )
        cls.request = AccessRequest.objects.create(
            dataset_version=version,
            requester=cls.user,
            ai_project_name="Projekt",
            purpose="Cel",
            valid_until=date(2027, 6, 30),
        )


class AIRiskAssessmentTests(ComplianceModelsTestBase):
    def test_assessment_is_reachable_from_request(self) -> None:
        assessment = AIRiskAssessment.objects.create(
            request=self.request,
            answers={"biometria": False},
            risk_level=AIRiskAssessment.Level.LIMITED,
        )
        request = AccessRequest.objects.get(pk=self.request.pk)
        self.assertEqual(request.risk_assessment, assessment)

    def test_second_assessment_for_same_request_rejected(self) -> None:
        AIRiskAssessment.objects.create(request=self.request, risk_level="MINIMAL")
        with self.assertRaises(IntegrityError), transaction.atomic():
            AIRiskAssessment.objects.create(request=self.request, risk_level="HIGH")
        self.assertEqual(AIRiskAssessment.objects.count(), 1)

    def test_risk_level_is_required(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            AIRiskAssessment.objects.create(request=self.request)

    def test_unknown_risk_level_rejected_by_database(self) -> None:
        for level in ("CRITICAL", "high"):
            with self.subTest(level=level):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    AIRiskAssessment.objects.create(request=self.request, risk_level=level)

    def test_request_with_assessment_cannot_be_deleted(self) -> None:
        AIRiskAssessment.objects.create(request=self.request, risk_level="MINIMAL")
        with self.assertRaises(ProtectedError):
            self.request.delete()


class ComplianceCheckTests(ComplianceModelsTestBase):
    def _check(self, **kwargs) -> ComplianceCheck:
        fields = {"request": self.request, "kind": ComplianceCheck.Kind.GDPR, "checked_by": self.user}
        return ComplianceCheck.objects.create(**{**fields, **kwargs})

    def test_same_kind_can_be_checked_again_and_newest_comes_first(self) -> None:
        now = timezone.now()
        first = self._check(results={"ok": False}, checked_at=now - timedelta(days=1))
        second = self._check(results={"ok": True}, checked_at=now)
        checks = self.request.compliance_checks.filter(kind=ComplianceCheck.Kind.GDPR)
        self.assertEqual(list(checks), [second, first])

    def test_unknown_kind_rejected_by_database(self) -> None:
        for kind in ("RODO", "ART_10", ""):
            with self.subTest(kind=kind):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    self._check(kind=kind)

    def test_request_with_check_cannot_be_deleted(self) -> None:
        self._check(kind=ComplianceCheck.Kind.ART10)
        with self.assertRaises(ProtectedError):
            self.request.delete()
