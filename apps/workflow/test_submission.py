"""IAP-18 / FR-4.1: składanie wniosku o dostęp (formularz, serwis, karta wniosku, audit log)."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog
from apps.catalog.models import Dataset, DatasetAssignment, DatasetVersion
from apps.compliance.models import AIRiskAssessment

from .models import AccessRequest, ApprovalDecision
from .services import AccessRequestError, submit_access_request

User = get_user_model()
Processing = DatasetVersion.ProcessingStatus

# Wolny tekst z danymi osobowymi: ma zostać we wniosku, ale nie w audit logu ani w uzasadnieniu decyzji.
PII_PURPOSE = "Kontakt: jan.kowalski@example.com, PESEL 44051401359"
PROJECT_NAME = "Scoring kredytowy"

MINIMAL_ANSWERS = {
    "prohibited_practices": ["prohibited_none"],
    "regulated_safety_product": "regulated_safety_product_no",
    "high_risk_uses": ["high_use_none"],
    "transparency_uses": ["transparency_none"],
}
UNACCEPTABLE_ANSWERS = {**MINIMAL_ANSWERS, "prohibited_practices": ["prohibited_social_scoring"]}


def make_user(username, *roles):
    user = User.objects.create_user(username=username, password="haslo-testowe-123")
    for role in roles:
        user.groups.add(Group.objects.get(name=role.value))
    return user


class SubmissionTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.engineer = make_user("engineer_iap18", Role.AI_ENGINEER)
        cls.other_engineer = make_user("engineer2_iap18", Role.AI_ENGINEER)
        cls.owner = make_user("owner_iap18", Role.DATA_OWNER)
        cls.dataset = Dataset.objects.create(name="Klienci", status=Dataset.Status.ACTIVE)
        cls.version = DatasetVersion.objects.create(
            dataset=cls.dataset,
            version_no=1,
            file_path="k1.csv",
            uploaded_by=cls.owner,
            processing_status=Processing.DONE,
        )

    def setUp(self):
        self.client.force_login(self.engineer)

    def payload(self, **overrides):
        data = {
            "dataset_version": self.version.pk,
            "ai_project_name": PROJECT_NAME,
            "purpose": "Trening modelu scoringowego",
            "valid_until": (timezone.localdate() + timedelta(days=30)).isoformat(),
            **MINIMAL_ANSWERS,
        }
        data.update(overrides)
        return data

    def submit(self, **overrides):
        return self.client.post(reverse("workflow:request_create"), self.payload(**overrides))

    def assert_nothing_created(self):
        self.assertEqual(AccessRequest.objects.count(), 0)
        self.assertEqual(AIRiskAssessment.objects.count(), 0)
        self.assertEqual(ApprovalDecision.objects.count(), 0)
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.ACCESS_REQUEST_SUBMITTED).exists())


class SubmitValidRequestTests(SubmissionTestBase):
    def test_valid_request_goes_to_owner_review_and_redirects_to_card(self):
        response = self.submit(purpose=PII_PURPOSE)

        access_request = AccessRequest.objects.get()
        self.assertRedirects(response, reverse("workflow:request_detail", args=[access_request.pk]))
        self.assertEqual(access_request.state, AccessRequest.State.OWNER_REVIEW)
        self.assertEqual(access_request.dataset_version, self.version)
        self.assertEqual(access_request.requester, self.engineer)
        self.assertEqual(access_request.ai_project_name, PROJECT_NAME)
        self.assertEqual(access_request.purpose, PII_PURPOSE)
        self.assertEqual(access_request.valid_until, timezone.localdate() + timedelta(days=30))
        self.assertFalse(access_request.decisions.exists())

    def test_risk_assessment_stores_answers_and_class_computed_by_server(self):
        self.submit(
            high_risk_uses=["high_recruitment_and_selection"],
            risk_level="MINIMAL",  # podrzucona klasa jest ignorowana
        )

        assessment = AIRiskAssessment.objects.get()
        self.assertEqual(assessment.risk_level, "HIGH")
        self.assertEqual(assessment.answers["high_risk_uses"], ["high_recruitment_and_selection"])

    def test_audit_entry_has_ids_and_states_but_no_free_text(self):
        self.submit(purpose=PII_PURPOSE)

        access_request = AccessRequest.objects.get()
        entry = AuditLog.objects.get(action=AuditAction.ACCESS_REQUEST_SUBMITTED)
        self.assertEqual(entry.actor, self.engineer)
        self.assertEqual(entry.object_id, str(access_request.pk))
        self.assertEqual(
            entry.after,
            {
                "id": access_request.pk,
                "dataset_version_id": self.version.pk,
                "requester_id": self.engineer.pk,
                "state": "OWNER_REVIEW",
                "valid_until": access_request.valid_until.isoformat(),
                "risk_level": "MINIMAL",
            },
        )
        dump = json.dumps(list(AuditLog.objects.values("before", "after")), ensure_ascii=False)
        for secret in (PII_PURPOSE, "jan.kowalski", PROJECT_NAME):
            self.assertNotIn(secret, dump)

    def test_same_user_can_request_same_version_again(self):
        self.submit()
        self.submit()

        self.assertEqual(AccessRequest.objects.filter(dataset_version=self.version).count(), 2)

    def test_valid_until_tomorrow_is_accepted(self):
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()

        self.submit(valid_until=tomorrow)

        self.assertEqual(AccessRequest.objects.get().valid_until.isoformat(), tomorrow)


class UnacceptableRiskTests(SubmissionTestBase):
    def test_unacceptable_risk_is_rejected_at_once_with_system_decision(self):
        response = self.submit(purpose=PII_PURPOSE, **UNACCEPTABLE_ANSWERS)

        access_request = AccessRequest.objects.get()
        self.assertRedirects(response, reverse("workflow:request_detail", args=[access_request.pk]), fetch_redirect_response=False)
        self.assertEqual(access_request.state, AccessRequest.State.REJECTED)
        self.assertEqual(access_request.risk_assessment.risk_level, "UNACCEPTABLE")
        decision = access_request.decisions.get()
        self.assertEqual(decision.stage, ApprovalDecision.Stage.OWNER)
        self.assertEqual(decision.decision, ApprovalDecision.Decision.REJECT)
        self.assertIsNone(decision.reviewer)
        self.assertIn("Niedopuszczalne", decision.justification)
        self.assertContains(self.client.get(response["Location"]), "od razu odrzucony")

    def test_system_justification_contains_no_user_text(self):
        self.submit(purpose=PII_PURPOSE, ai_project_name="Projekt Tajny-X", **UNACCEPTABLE_ANSWERS)

        justification = ApprovalDecision.objects.get().justification
        for text in (PII_PURPOSE, "jan.kowalski", "Tajny-X"):
            self.assertNotIn(text, justification)

    def test_audit_has_submission_in_final_state_and_decision_entries(self):
        self.submit(purpose=PII_PURPOSE, **UNACCEPTABLE_ANSWERS)

        submitted = AuditLog.objects.get(action=AuditAction.ACCESS_REQUEST_SUBMITTED)
        self.assertEqual(submitted.after["state"], "REJECTED")
        self.assertEqual(submitted.after["risk_level"], "UNACCEPTABLE")
        decision = ApprovalDecision.objects.get()
        made = AuditLog.objects.get(action=AuditAction.APPROVAL_DECISION_MADE)
        self.assertEqual(made.object_type, "access_request")
        self.assertEqual(made.object_id, str(decision.request_id))
        self.assertIsNone(made.actor)
        self.assertEqual(made.after["state"], "REJECTED")
        self.assertEqual(made.after["decision"]["id"], decision.pk)
        self.assertIsNone(made.after["decision"]["reviewer_id"])
        dump = json.dumps(list(AuditLog.objects.values("after")), ensure_ascii=False)
        self.assertNotIn(decision.justification, dump)

    def test_other_risk_classes_create_no_decision(self):
        for answers in (
            {},
            {"regulated_safety_product": "regulated_safety_product_yes"},
            {"transparency_uses": ["transparency_deepfake_disclosure"]},
        ):
            with self.subTest(answers=answers):
                self.submit(**answers)
        self.assertEqual(AccessRequest.objects.count(), 3)
        self.assertFalse(ApprovalDecision.objects.exists())


class RejectedInputTests(SubmissionTestBase):
    def assert_rejected_with_error(self, response, field):
        self.assertEqual(response.status_code, 200)
        self.assertIn(field, response.context["form"].errors)
        self.assert_nothing_created()

    def test_draft_dataset_is_rejected(self):
        Dataset.objects.filter(pk=self.dataset.pk).update(status=Dataset.Status.DRAFT)
        self.assert_rejected_with_error(self.submit(), "dataset_version")

    def test_archived_dataset_is_rejected(self):
        Dataset.objects.filter(pk=self.dataset.pk).update(status=Dataset.Status.ARCHIVED)
        self.assert_rejected_with_error(self.submit(), "dataset_version")

    def test_version_not_done_is_rejected(self):
        for status in (Processing.PENDING, Processing.RUNNING, Processing.FAILED):
            with self.subTest(status=status):
                DatasetVersion.objects.filter(pk=self.version.pk).update(processing_status=status)
                self.assert_rejected_with_error(self.submit(), "dataset_version")

    def test_past_date_and_today_are_rejected(self):
        today = timezone.localdate()
        for value in (today - timedelta(days=1), today):
            with self.subTest(valid_until=value):
                self.assert_rejected_with_error(self.submit(valid_until=value.isoformat()), "valid_until")

    def test_missing_questionnaire_block_is_rejected(self):
        data = self.payload()
        del data["high_risk_uses"]

        response = self.client.post(reverse("workflow:request_create"), data)

        self.assertEqual(response.status_code, 200)
        self.assertIn("high_risk_uses", response.context["questionnaire"].errors)
        self.assert_nothing_created()

    def test_missing_fields_are_rejected(self):
        for field in ("dataset_version", "ai_project_name", "purpose", "valid_until"):
            with self.subTest(field=field):
                data = self.payload()
                del data[field]
                response = self.client.post(reverse("workflow:request_create"), data)
                self.assertIn(field, response.context["form"].errors)
        self.assert_nothing_created()

    def test_form_offers_only_requestable_versions(self):
        draft = Dataset.objects.create(name="Szkic", status=Dataset.Status.DRAFT)
        DatasetVersion.objects.create(
            dataset=draft, version_no=1, file_path="s.csv", uploaded_by=self.owner,
            processing_status=Processing.DONE,
        )
        DatasetVersion.objects.create(
            dataset=self.dataset, version_no=2, file_path="k2.csv", uploaded_by=self.owner,
            processing_status=Processing.PENDING,
        )

        response = self.client.get(reverse("workflow:request_create"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["form"].fields["dataset_version"].queryset), [self.version])


class ServiceTests(SubmissionTestBase):
    def kwargs(self, **overrides):
        data = {
            "requester": self.engineer,
            "dataset_version": self.version,
            "ai_project_name": PROJECT_NAME,
            "purpose": "Cel",
            "valid_until": timezone.localdate() + timedelta(days=5),
            "answers": MINIMAL_ANSWERS,
        }
        data.update(overrides)
        return data

    def test_service_rechecks_dataset_status(self):
        Dataset.objects.filter(pk=self.dataset.pk).update(status=Dataset.Status.ARCHIVED)
        with self.assertRaises(AccessRequestError):
            submit_access_request(**self.kwargs())
        self.assert_nothing_created()

    def test_service_rechecks_version_status(self):
        DatasetVersion.objects.filter(pk=self.version.pk).update(processing_status=Processing.FAILED)
        with self.assertRaises(AccessRequestError):
            submit_access_request(**self.kwargs())
        self.assert_nothing_created()

    def test_service_rejects_past_date(self):
        with self.assertRaises(AccessRequestError):
            submit_access_request(**self.kwargs(valid_until=timezone.localdate()))
        self.assert_nothing_created()

    def test_failure_after_request_creation_rolls_everything_back(self):
        with patch("apps.workflow.services.log_audit_event", side_effect=RuntimeError("audit")):
            with self.assertRaises(RuntimeError):
                submit_access_request(**self.kwargs())
        self.assert_nothing_created()

    def test_failure_when_saving_decision_rolls_back_request_and_audit(self):
        with patch(
            "apps.workflow.services.ApprovalDecision.objects.create", side_effect=RuntimeError("db")
        ):
            with self.assertRaises(RuntimeError):
                submit_access_request(**self.kwargs(answers=UNACCEPTABLE_ANSWERS))
        self.assert_nothing_created()


class PermissionTests(SubmissionTestBase):
    def test_other_roles_get_403_and_denied_audit_entry(self):
        for role in (Role.DATA_OWNER, Role.DATA_STEWARD, Role.COMPLIANCE_OFFICER, Role.DPO, Role.ADMIN):
            user = make_user(f"user_{role.value.lower()}_iap18", role)
            self.client.force_login(user)
            for method in ("get", "post"):
                with self.subTest(role=role, method=method):
                    before = AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count()
                    response = getattr(self.client, method)(
                        reverse("workflow:request_create"), self.payload() if method == "post" else None
                    )
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(
                        AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count(), before + 1
                    )
        self.assert_nothing_created()

    def test_anonymous_is_redirected_to_login(self):
        self.client.logout()
        response = self.submit()
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])
        self.assert_nothing_created()

    def test_nav_link_only_for_ai_engineer(self):
        link = reverse("workflow:request_create")
        self.assertContains(self.client.get(reverse("home")), f'href="{link}"')
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(reverse("home")), f'href="{link}"')


class RequestCardTests(SubmissionTestBase):
    def create(self, answers=MINIMAL_ANSWERS):
        return submit_access_request(
            requester=self.engineer,
            dataset_version=self.version,
            ai_project_name=PROJECT_NAME,
            purpose="Trening",
            valid_until=timezone.localdate() + timedelta(days=5),
            answers=answers,
        )

    def test_card_shows_state_version_risk_and_decision_history(self):
        access_request = self.create(UNACCEPTABLE_ANSWERS)

        response = self.client.get(reverse("workflow:request_detail", args=[access_request.pk]))

        self.assertContains(response, "Odrzucony")
        self.assertContains(response, "Klienci")
        self.assertContains(response, "wersja 1")
        self.assertContains(response, "Niedopuszczalne")
        self.assertContains(response, ApprovalDecision.objects.get().justification.split("„")[0])
        self.assertContains(response, "Właściciel danych")
        self.assertContains(response, "System (automatycznie)")

    def test_card_shows_human_reviewer_name(self):
        access_request = self.create()
        ApprovalDecision.objects.create(
            request=access_request, stage=ApprovalDecision.Stage.OWNER, reviewer=self.owner,
            decision=ApprovalDecision.Decision.APPROVE, justification="Ok",
        )

        response = self.client.get(reverse("workflow:request_detail", args=[access_request.pk]))

        self.assertContains(response, "owner_iap18")
        self.assertNotContains(response, "System (automatycznie)")

    def test_card_without_decisions_says_so(self):
        access_request = self.create()

        response = self.client.get(reverse("workflow:request_detail", args=[access_request.pk]))

        self.assertContains(response, "Ocena właściciela")
        self.assertContains(response, "Brak decyzji.")

    def test_card_escapes_user_text(self):
        access_request = self.create()
        AccessRequest.objects.filter(pk=access_request.pk).update(purpose="<script>x</script>")

        response = self.client.get(reverse("workflow:request_detail", args=[access_request.pk]))

        self.assertNotContains(response, "<script>x</script>")

    def test_reviewer_roles_can_open_card(self):
        access_request = self.create()
        assignment_roles = {
            Role.DATA_OWNER: DatasetAssignment.Role.OWNER,
            Role.DATA_STEWARD: DatasetAssignment.Role.STEWARD,
        }
        for role in (Role.DATA_OWNER, Role.DATA_STEWARD, Role.COMPLIANCE_OFFICER, Role.DPO, Role.ADMIN):
            with self.subTest(role=role):
                user = make_user(f"card_{role.value.lower()}_iap18", role)
                if role in assignment_roles:
                    DatasetAssignment.objects.create(
                        dataset=self.version.dataset, user=user,
                        role=assignment_roles[role], assigned_by=self.owner,
                    )
                self.client.force_login(user)
                response = self.client.get(reverse("workflow:request_detail", args=[access_request.pk]))
                self.assertEqual(response.status_code, 200)

    def test_other_engineer_gets_403_with_audit_entry(self):
        access_request = self.create()
        self.client.force_login(self.other_engineer)

        response = self.client.get(reverse("workflow:request_detail", args=[access_request.pk]))

        self.assertEqual(response.status_code, 403)
        self.assertTrue(AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).exists())

    def test_missing_request_is_404_and_anonymous_redirected(self):
        self.assertEqual(self.client.get(reverse("workflow:request_detail", args=[999999])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("workflow:request_detail", args=[1])).status_code, 302)
