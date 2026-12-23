from __future__ import annotations

from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.test import TestCase
from django.utils import timezone

from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog
from apps.catalog.models import Dataset, DatasetAssignment, DatasetVersion
from apps.compliance.models import AIRiskAssessment

from .models import AccessRequest, ApprovalDecision
from .services import AccessRequestError
from .test_submission import MINIMAL_ANSWERS, UNACCEPTABLE_ANSWERS
from .transitions import (
    DecisionPermissionError,
    TransitionError,
    WorkflowError,
    can_decide,
    can_resubmit,
    decide,
    next_state,
    resubmit,
)

User = get_user_model()
State = AccessRequest.State
Decision = ApprovalDecision.Decision

PII_JUSTIFICATION = "Kontakt: jan.kowalski@example.com"


def _user(username, *roles, **extra):
    user = User.objects.create_user(username=username, **extra)
    for role in roles:
        user.groups.add(Group.objects.get(name=role.value))
    return user


class TransitionsTestBase(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.engineer = _user("wf_engineer", Role.AI_ENGINEER)
        cls.owner = _user("wf_owner", Role.DATA_OWNER)
        cls.steward = _user("wf_steward", Role.DATA_STEWARD)
        cls.compliance = _user("wf_compliance", Role.COMPLIANCE_OFFICER)
        cls.dpo = _user("wf_dpo", Role.DPO)
        cls.dataset = Dataset.objects.create(name="Zbiór procesu", status=Dataset.Status.ACTIVE)
        cls.version = DatasetVersion.objects.create(
            dataset=cls.dataset,
            version_no=1,
            file_path="v1.csv",
            uploaded_by=cls.owner,
            processing_status=DatasetVersion.ProcessingStatus.DONE,
        )
        cls.pii_version = DatasetVersion.objects.create(
            dataset=cls.dataset,
            version_no=2,
            file_path="v2.csv",
            uploaded_by=cls.owner,
            contains_pii=True,
            processing_status=DatasetVersion.ProcessingStatus.DONE,
        )
        for user, role in ((cls.owner, "OWNER"), (cls.steward, "STEWARD")):
            DatasetAssignment.objects.create(
                dataset=cls.dataset, user=user, role=role, assigned_by=cls.owner
            )

    def _request(self, version=None, requester=None, state=State.OWNER_REVIEW) -> AccessRequest:
        return AccessRequest.objects.create(
            dataset_version=version or self.version,
            requester=requester or self.engineer,
            ai_project_name="Scoring",
            purpose="Trening modelu",
            valid_until=date(2027, 6, 30),
            state=state,
        )

    def _decide(self, access_request, user, decision=Decision.APPROVE, **kwargs):
        kwargs.setdefault("justification", "Uzasadnienie decyzji.")
        kwargs.setdefault("expected_state", access_request.state)
        return decide(access_request, user=user, decision=decision, **kwargs)

    def reviewer_for(self, state):
        return {
            State.OWNER_REVIEW: self.owner,
            State.STEWARD_REVIEW: self.steward,
            State.COMPLIANCE_REVIEW: self.compliance,
            State.DPO_REVIEW: self.dpo,
        }[state]


class FullPathTests(TransitionsTestBase):
    def test_path_without_pii_has_three_stages(self) -> None:
        request = self._request()
        for reviewer, expected in (
            (self.owner, State.STEWARD_REVIEW),
            (self.steward, State.COMPLIANCE_REVIEW),
            (self.compliance, State.APPROVED),
        ):
            self._decide(request, reviewer)
            self.assertEqual(request.state, expected)
        request.refresh_from_db()
        self.assertEqual(request.state, State.APPROVED)
        stages = list(request.decisions.values_list("stage", flat=True))
        self.assertEqual(stages, ["OWNER", "STEWARD", "COMPLIANCE"])

    def test_path_with_pii_adds_dpo_stage(self) -> None:
        request = self._request(version=self.pii_version)
        for reviewer, expected in (
            (self.owner, State.STEWARD_REVIEW),
            (self.steward, State.COMPLIANCE_REVIEW),
            (self.compliance, State.DPO_REVIEW),
            (self.dpo, State.APPROVED),
        ):
            self._decide(request, reviewer)
            self.assertEqual(request.state, expected)
        stages = list(request.decisions.values_list("stage", flat=True))
        self.assertEqual(stages, ["OWNER", "STEWARD", "COMPLIANCE", "DPO"])

    def test_dpo_cannot_decide_request_without_pii(self) -> None:
        request = self._request(state=State.COMPLIANCE_REVIEW)
        self.assertFalse(can_decide(self.dpo, request))


class RejectAndReturnTests(TransitionsTestBase):
    REVIEW_STATES = (
        State.OWNER_REVIEW,
        State.STEWARD_REVIEW,
        State.COMPLIANCE_REVIEW,
        State.DPO_REVIEW,
    )

    def test_reject_at_every_stage_ends_the_request(self) -> None:
        for state in self.REVIEW_STATES:
            with self.subTest(state=state):
                request = self._request(version=self.pii_version, state=state)
                self._decide(request, self.reviewer_for(state), Decision.REJECT)
                request.refresh_from_db()
                self.assertEqual(request.state, State.REJECTED)

    def test_return_at_every_stage_sends_request_back(self) -> None:
        for state in self.REVIEW_STATES:
            with self.subTest(state=state):
                request = self._request(version=self.pii_version, state=state)
                self._decide(request, self.reviewer_for(state), Decision.RETURN)
                request.refresh_from_db()
                self.assertEqual(request.state, State.RETURNED)


class InvalidTransitionTests(TransitionsTestBase):
    def test_no_decision_in_states_without_review(self) -> None:
        for state in (State.APPROVED, State.REJECTED, State.RETURNED):
            for decision in Decision.values:
                with self.subTest(state=state, decision=decision):
                    request = self._request(state=state)
                    with self.assertRaises(TransitionError):
                        self._decide(request, self.owner, decision)
                    request.refresh_from_db()
                    self.assertEqual(request.state, state)
        self.assertFalse(ApprovalDecision.objects.exists())

    def test_stale_form_is_rejected(self) -> None:
        # Owner i Steward to ta sama osoba: drugie kliknięcie nie może zatwierdzić etapu Stewarda.
        both = _user("wf_both", Role.DATA_OWNER, Role.DATA_STEWARD)
        for role in ("OWNER", "STEWARD"):
            DatasetAssignment.objects.create(
                dataset=self.dataset, user=both, role=role, assigned_by=self.owner
            )
        request = self._request()
        self._decide(request, both, expected_state=State.OWNER_REVIEW)
        with self.assertRaises(TransitionError):
            self._decide(request, both, expected_state=State.OWNER_REVIEW)
        request.refresh_from_db()
        self.assertEqual(request.state, State.STEWARD_REVIEW)
        self.assertEqual(request.decisions.count(), 1)

    def test_unknown_decision_is_rejected(self) -> None:
        with self.assertRaises(TransitionError):
            next_state(self._request(), "ESCALATE")

    def test_blank_justification_is_rejected(self) -> None:
        request = self._request()
        for justification in ("", "   ", "\n\t"):
            with self.subTest(justification=justification):
                with self.assertRaises(WorkflowError):
                    self._decide(request, self.owner, justification=justification)
        request.refresh_from_db()
        self.assertEqual(request.state, State.OWNER_REVIEW)
        self.assertFalse(ApprovalDecision.objects.exists())


class PermissionTests(TransitionsTestBase):
    def test_only_assigned_owner_decides_owner_stage(self) -> None:
        request = self._request()
        other_owner = _user("wf_other_owner", Role.DATA_OWNER)
        admin = _user("wf_admin", Role.ADMIN)
        self.assertTrue(can_decide(self.owner, request))
        for user in (other_owner, admin, self.steward, self.compliance):
            with self.subTest(user=user.username):
                self.assertFalse(can_decide(user, request))
                with self.assertRaises(DecisionPermissionError):
                    self._decide(request, user)
        request.refresh_from_db()
        self.assertEqual(request.state, State.OWNER_REVIEW)

    def test_only_assigned_steward_decides_steward_stage(self) -> None:
        request = self._request(state=State.STEWARD_REVIEW)
        other_steward = _user("wf_other_steward", Role.DATA_STEWARD)
        self.assertTrue(can_decide(self.steward, request))
        self.assertFalse(can_decide(other_steward, request))
        self.assertFalse(can_decide(self.owner, request))

    def test_assigned_owner_without_global_role_cannot_decide(self) -> None:
        self.owner.groups.remove(Group.objects.get(name=Role.DATA_OWNER.value))
        self.assertFalse(can_decide(self.owner, self._request()))

    def test_compliance_and_dpo_stages_need_the_role(self) -> None:
        compliance_request = self._request(state=State.COMPLIANCE_REVIEW)
        dpo_request = self._request(version=self.pii_version, state=State.DPO_REVIEW)
        self.assertTrue(can_decide(self.compliance, compliance_request))
        self.assertFalse(can_decide(self.dpo, compliance_request))
        self.assertTrue(can_decide(self.dpo, dpo_request))
        self.assertFalse(can_decide(self.compliance, dpo_request))

    def test_superuser_without_role_cannot_decide(self) -> None:
        superuser = _user("wf_superuser", is_superuser=True, is_staff=True)
        for state in (State.OWNER_REVIEW, State.COMPLIANCE_REVIEW):
            with self.subTest(state=state):
                self.assertFalse(can_decide(superuser, self._request(state=state)))

    def test_inactive_user_cannot_decide(self) -> None:
        self.owner.is_active = False
        self.owner.save()
        self.assertFalse(can_decide(self.owner, self._request()))

    def test_anonymous_user_cannot_decide(self) -> None:
        self.assertFalse(can_decide(AnonymousUser(), self._request()))


class SelfApprovalTests(TransitionsTestBase):
    def test_assigned_owner_cannot_decide_own_request(self) -> None:
        request = self._request(requester=self.owner)
        self.assertFalse(can_decide(self.owner, request))
        with self.assertRaisesMessage(DecisionPermissionError, "własnym wniosku"):
            self._decide(request, self.owner)

    def test_superuser_cannot_approve_own_request(self) -> None:
        superuser = _user("wf_super_requester", Role.COMPLIANCE_OFFICER, is_superuser=True)
        request = self._request(requester=superuser, state=State.COMPLIANCE_REVIEW)
        self.assertFalse(can_decide(superuser, request))
        for decision in Decision.values:
            with self.subTest(decision=decision):
                with self.assertRaisesMessage(DecisionPermissionError, "własnym wniosku"):
                    self._decide(request, superuser, decision)
        request.refresh_from_db()
        self.assertEqual(request.state, State.COMPLIANCE_REVIEW)
        self.assertFalse(ApprovalDecision.objects.exists())

    def test_superuser_with_role_can_decide_someone_elses_request(self) -> None:
        superuser = _user("wf_super_reviewer", Role.COMPLIANCE_OFFICER, is_superuser=True)
        request = self._request(state=State.COMPLIANCE_REVIEW)
        self._decide(request, superuser)
        self.assertEqual(request.state, State.APPROVED)


class DecisionAuditTests(TransitionsTestBase):
    def test_decision_is_saved_with_reviewer_and_justification(self) -> None:
        request = self._request()
        decision = self._decide(request, self.owner, Decision.RETURN, justification="Brak celu.")
        decision.refresh_from_db()
        self.assertEqual(decision.reviewer, self.owner)
        self.assertEqual(decision.stage, ApprovalDecision.Stage.OWNER)
        self.assertEqual(decision.decision, Decision.RETURN)
        self.assertEqual(decision.justification, "Brak celu.")

    def test_decision_is_logged_with_state_change_and_without_justification(self) -> None:
        request = self._request()
        decision = self._decide(request, self.owner, justification=PII_JUSTIFICATION)
        entry = AuditLog.objects.get(action=AuditAction.APPROVAL_DECISION_MADE)
        self.assertEqual(entry.actor, self.owner)
        self.assertEqual(entry.object_type, "access_request")
        self.assertEqual(entry.object_id, str(request.pk))
        self.assertEqual(entry.before["state"], "OWNER_REVIEW")
        self.assertEqual(entry.after["state"], "STEWARD_REVIEW")
        self.assertEqual(entry.after["decision"]["id"], decision.pk)
        self.assertEqual(entry.after["decision"]["stage"], "OWNER")
        self.assertNotIn("example.com", str(entry.before) + str(entry.after))

    def test_rejected_attempt_leaves_no_audit_entry(self) -> None:
        with self.assertRaises(DecisionPermissionError):
            self._decide(self._request(), self.steward)
        self.assertFalse(
            AuditLog.objects.filter(action=AuditAction.APPROVAL_DECISION_MADE).exists()
        )


HIGH_ANSWERS = {**MINIMAL_ANSWERS, "regulated_safety_product": "regulated_safety_product_yes"}


class ResubmitTests(TransitionsTestBase):
    def setUp(self) -> None:
        self.request = self._request(state=State.COMPLIANCE_REVIEW)
        AIRiskAssessment.objects.create(
            request=self.request, answers=MINIMAL_ANSWERS, risk_level="MINIMAL"
        )
        self._decide(self.request, self.compliance, Decision.RETURN, justification="Popraw klasę.")

    def _resubmit(self, user=None, **overrides):
        fields = {
            "ai_project_name": "Scoring v2",
            "purpose": "Poprawiony cel",
            "valid_until": timezone.localdate() + timedelta(days=60),
            "answers": HIGH_ANSWERS,
        }
        fields.update(overrides)
        return resubmit(self.request, user=user or self.engineer, **fields)

    def test_resubmitted_request_goes_back_to_owner_with_new_data(self) -> None:
        self.assertTrue(can_resubmit(self.engineer, self.request))
        result = self._resubmit()
        self.request.refresh_from_db()
        self.assertEqual(result.state, State.OWNER_REVIEW)
        self.assertEqual(self.request.state, State.OWNER_REVIEW)
        self.assertEqual(self.request.ai_project_name, "Scoring v2")
        self.assertEqual(self.request.purpose, "Poprawiony cel")
        assessment = AIRiskAssessment.objects.get(request=self.request)
        self.assertEqual(assessment.risk_level, "HIGH")
        self.assertEqual(assessment.answers, HIGH_ANSWERS)
        # Historia decyzji zostaje, a Właściciel może znowu zdecydować.
        self.assertEqual(self.request.decisions.count(), 1)
        self.assertTrue(can_decide(self.owner, self.request))

    def test_resubmitted_request_passes_all_stages_again(self) -> None:
        self._resubmit()
        self.request.refresh_from_db()
        for reviewer in (self.owner, self.steward, self.compliance):
            self._decide(self.request, reviewer)
        self.assertEqual(self.request.state, State.APPROVED)

    def test_unacceptable_risk_rejects_at_once_with_system_decision(self) -> None:
        result = self._resubmit(answers=UNACCEPTABLE_ANSWERS)
        self.assertEqual(result.state, State.REJECTED)
        system_decision = self.request.decisions.order_by("-id").first()
        self.assertIsNone(system_decision.reviewer)
        self.assertEqual(system_decision.decision, Decision.REJECT)
        entry = AuditLog.objects.filter(action=AuditAction.APPROVAL_DECISION_MADE).latest("id")
        self.assertIsNone(entry.actor)
        self.assertEqual(entry.object_id, str(self.request.pk))
        self.assertEqual(entry.after["decision"]["id"], system_decision.pk)

    def test_only_requester_can_resubmit(self) -> None:
        superuser = _user("wf_super_resubmit", is_superuser=True)
        for user in (self.owner, self.compliance, superuser):
            with self.subTest(user=user.username):
                self.assertFalse(can_resubmit(user, self.request))
                with self.assertRaises(DecisionPermissionError):
                    self._resubmit(user=user)
        self.request.refresh_from_db()
        self.assertEqual(self.request.state, State.RETURNED)

    def test_only_returned_request_can_be_resubmitted(self) -> None:
        for state in (State.OWNER_REVIEW, State.DPO_REVIEW, State.APPROVED, State.REJECTED):
            with self.subTest(state=state):
                AccessRequest.objects.filter(pk=self.request.pk).update(state=state)
                self.request.refresh_from_db()
                self.assertFalse(can_resubmit(self.engineer, self.request))
                with self.assertRaises(TransitionError):
                    self._resubmit()

    def test_past_validity_date_is_rejected(self) -> None:
        with self.assertRaises(AccessRequestError):
            self._resubmit(valid_until=timezone.localdate())
        self.request.refresh_from_db()
        self.assertEqual(self.request.state, State.RETURNED)
        self.assertEqual(self.request.purpose, "Trening modelu")

    def test_archived_dataset_blocks_resubmission(self) -> None:
        Dataset.objects.filter(pk=self.dataset.pk).update(status=Dataset.Status.ARCHIVED)
        with self.assertRaises(AccessRequestError):
            self._resubmit()
        self.request.refresh_from_db()
        self.assertEqual(self.request.state, State.RETURNED)

    def test_resubmission_is_logged_without_free_text(self) -> None:
        self._resubmit(purpose=PII_JUSTIFICATION)
        entry = AuditLog.objects.filter(action=AuditAction.ACCESS_REQUEST_SUBMITTED).latest("id")
        self.assertEqual(entry.actor, self.engineer)
        self.assertEqual(entry.before["state"], "RETURNED")
        self.assertEqual(entry.before["risk_level"], "MINIMAL")
        self.assertEqual(entry.after["state"], "OWNER_REVIEW")
        self.assertEqual(entry.after["risk_level"], "HIGH")
        self.assertNotIn("example.com", str(entry.before) + str(entry.after))
