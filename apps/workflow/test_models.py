from __future__ import annotations

from datetime import date

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError
from django.test import TestCase

from apps.audit.models import AuditAction, AuditLog
from apps.audit.services import log_audit_event
from apps.catalog.models import Dataset, DatasetVersion
from apps.compliance.models import AIRiskAssessment

from .audit import decision_audit_state, request_audit_state
from .models import AccessRequest, ApprovalDecision

User = get_user_model()

# Wolny tekst z danymi osobowymi: nie może trafić do audit logu.
PII_PURPOSE = "Kontakt: jan.kowalski@example.com, PESEL 44051401359"
PII_JUSTIFICATION = "Zgoda od jan.kowalski@example.com"


class WorkflowModelsTestBase(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.requester = User.objects.create_user(username="workflow_requester")
        cls.reviewer = User.objects.create_user(username="workflow_reviewer")
        cls.dataset = Dataset.objects.create(name="Zbiór wniosków")
        cls.version = DatasetVersion.objects.create(
            dataset=cls.dataset, version_no=1, file_path="key-1.csv", uploaded_by=cls.requester
        )

    def _request(self, **kwargs) -> AccessRequest:
        fields = {
            "dataset_version": self.version,
            "requester": self.requester,
            "ai_project_name": "Scoring kredytowy",
            "purpose": "Trening modelu",
            "valid_until": date(2027, 6, 30),
        }
        return AccessRequest.objects.create(**{**fields, **kwargs})

    def _decision(self, request: AccessRequest, **kwargs) -> ApprovalDecision:
        fields = {
            "request": request,
            "stage": ApprovalDecision.Stage.OWNER,
            "reviewer": self.reviewer,
            "decision": ApprovalDecision.Decision.APPROVE,
            "justification": "Cel zgodny z klasyfikacją zbioru.",
        }
        return ApprovalDecision.objects.create(**{**fields, **kwargs})


class AccessRequestTests(WorkflowModelsTestBase):
    def test_new_request_starts_in_owner_review(self) -> None:
        request = self._request()
        request.refresh_from_db()
        self.assertEqual(request.state, AccessRequest.State.OWNER_REVIEW)

    def test_database_default_state_is_owner_review(self) -> None:
        # Zapis z pominięciem Django: stan nadaje baza (db_default).
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO access_requests"
                " (dataset_version_id, requester_id, ai_project_name, purpose, valid_until,"
                " created_at) VALUES (%s, %s, 'Projekt', 'Cel', '2027-06-30', NOW())"
                " RETURNING state",
                [self.version.pk, self.requester.pk],
            )
            (state,) = cursor.fetchone()
        self.assertEqual(state, "OWNER_REVIEW")

    def test_all_seven_states_are_accepted(self) -> None:
        self.assertEqual(len(AccessRequest.State.values), 7)
        for state in AccessRequest.State.values:
            self.assertEqual(self._request(state=state).state, state)

    def test_unknown_state_rejected_by_database(self) -> None:
        for state in ("DRAFT", "approved", ""):
            with self.subTest(state=state):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    self._request(state=state)
        self.assertFalse(AccessRequest.objects.exists())

    def test_valid_until_is_required(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._request(valid_until=None)

    def test_dataset_version_with_request_cannot_be_deleted(self) -> None:
        self._request()
        with self.assertRaises(ProtectedError):
            self.version.delete()
        with self.assertRaises(ProtectedError):
            self.dataset.delete()
        self.assertTrue(DatasetVersion.objects.filter(pk=self.version.pk).exists())

    def test_requester_with_request_cannot_be_deleted(self) -> None:
        self._request()
        with self.assertRaises(ProtectedError):
            self.requester.delete()


class ApprovalDecisionTests(WorkflowModelsTestBase):
    def test_decision_is_saved_with_stage_and_reviewer(self) -> None:
        request = self._request()
        decision = self._decision(request, stage=ApprovalDecision.Stage.COMPLIANCE)
        self.assertEqual(list(request.decisions.all()), [decision])
        self.assertEqual(decision.stage, "COMPLIANCE")
        self.assertIsNotNone(decision.decided_at)

    def test_system_decision_without_reviewer_is_allowed_and_audited(self) -> None:
        decision = self._decision(self._request(), reviewer=None)

        decision.refresh_from_db()
        self.assertIsNone(decision.reviewer)
        self.assertIsNone(decision_audit_state(decision)["reviewer_id"])

    def test_decision_without_justification_rejected_by_database(self) -> None:
        request = self._request()
        for justification in ("", "   ", "\n\t "):
            with self.subTest(justification=justification):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    self._decision(request, justification=justification)
        self.assertFalse(ApprovalDecision.objects.exists())

    def test_justification_with_surrounding_whitespace_is_accepted(self) -> None:
        decision = self._decision(self._request(), justification="  ok \n")
        self.assertEqual(decision.justification, "  ok \n")

    def test_unknown_stage_rejected_by_database(self) -> None:
        request = self._request()
        for stage in ("OWNER_REVIEW", "ADMIN", ""):
            with self.subTest(stage=stage):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    self._decision(request, stage=stage)

    def test_unknown_decision_rejected_by_database(self) -> None:
        request = self._request()
        for value in ("APPROVED", "ESCALATE", ""):
            with self.subTest(decision=value):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    self._decision(request, decision=value)

    def test_request_with_decisions_cannot_be_deleted(self) -> None:
        request = self._request()
        self._decision(request)
        with self.assertRaises(ProtectedError):
            request.delete()
        self.assertTrue(AccessRequest.objects.filter(pk=request.pk).exists())

    def test_decisions_are_listed_in_order_of_making(self) -> None:
        request = self._request()
        first = self._decision(request)
        second = self._decision(
            request,
            stage=ApprovalDecision.Stage.STEWARD,
            decision=ApprovalDecision.Decision.RETURN,
        )
        self.assertEqual(list(request.decisions.all()), [first, second])


class WorkflowAuditTests(WorkflowModelsTestBase):
    def test_new_actions_exist(self) -> None:
        self.assertIn("ACCESS_REQUEST_SUBMITTED", AuditAction.values)
        self.assertIn("APPROVAL_DECISION_MADE", AuditAction.values)

    def test_request_state_contains_ids_and_no_free_text(self) -> None:
        request = self._request(purpose=PII_PURPOSE)
        state = request_audit_state(request)
        self.assertEqual(
            state,
            {
                "id": request.pk,
                "dataset_version_id": self.version.pk,
                "requester_id": self.requester.pk,
                "state": "OWNER_REVIEW",
                "valid_until": "2027-06-30",
                "risk_level": None,
            },
        )

    def test_request_state_includes_risk_level_once_assessed(self) -> None:
        request = self._request()
        AIRiskAssessment.objects.create(request=request, risk_level=AIRiskAssessment.Level.HIGH)
        request = AccessRequest.objects.get(pk=request.pk)
        self.assertEqual(request_audit_state(request)["risk_level"], "HIGH")

    def test_decision_state_contains_ids_and_no_justification(self) -> None:
        decision = self._decision(self._request(), justification=PII_JUSTIFICATION)
        self.assertEqual(
            decision_audit_state(decision),
            {
                "id": decision.pk,
                "request_id": decision.request_id,
                "stage": "OWNER",
                "decision": "APPROVE",
                "reviewer_id": self.reviewer.pk,
            },
        )

    def test_states_are_accepted_by_audit_log(self) -> None:
        request = self._request(purpose=PII_PURPOSE)
        decision = self._decision(request, justification=PII_JUSTIFICATION)
        log_audit_event(
            action=AuditAction.ACCESS_REQUEST_SUBMITTED,
            object_type="access_request",
            object_id=request.pk,
            actor=self.requester,
            after=request_audit_state(request),
        )
        log_audit_event(
            action=AuditAction.APPROVAL_DECISION_MADE,
            object_type="approval_decision",
            object_id=decision.pk,
            actor=self.reviewer,
            after=decision_audit_state(decision),
        )
        actions = set(AuditLog.objects.values_list("action", flat=True))
        self.assertEqual(actions, {"ACCESS_REQUEST_SUBMITTED", "APPROVAL_DECISION_MADE"})
        for entry in AuditLog.objects.all():
            self.assertNotIn("example.com", str(entry.after))
