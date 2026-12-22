"""IAP-19 / FR-4.2: widoki decyzji na karcie wniosku i ponownego złożenia (IAP-139, IAP-140)."""

from __future__ import annotations

from datetime import date, timedelta

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog
from apps.catalog.models import Dataset, DatasetAssignment, DatasetVersion
from apps.compliance.models import AIRiskAssessment

from .models import AccessRequest, ApprovalDecision
from .test_submission import MINIMAL_ANSWERS, UNACCEPTABLE_ANSWERS, make_user

State = AccessRequest.State
FORM_HEADING = "Twoja decyzja"
RESUBMIT_BUTTON = "Popraw i złóż ponownie"


class WorkflowViewsTestBase(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.engineer = make_user("views_engineer", Role.AI_ENGINEER)
        cls.other_engineer = make_user("views_engineer2", Role.AI_ENGINEER)
        cls.owner = make_user("views_owner", Role.DATA_OWNER)
        cls.other_owner = make_user("views_owner2", Role.DATA_OWNER)
        cls.steward = make_user("views_steward", Role.DATA_STEWARD)
        cls.other_steward = make_user("views_steward2", Role.DATA_STEWARD)
        cls.compliance = make_user("views_compliance", Role.COMPLIANCE_OFFICER)
        cls.dataset = Dataset.objects.create(name="Zbiór widoków", status=Dataset.Status.ACTIVE)
        cls.version = DatasetVersion.objects.create(
            dataset=cls.dataset,
            version_no=1,
            file_path="v1.csv",
            uploaded_by=cls.owner,
            processing_status=DatasetVersion.ProcessingStatus.DONE,
        )
        for user, role in ((cls.owner, "OWNER"), (cls.steward, "STEWARD")):
            DatasetAssignment.objects.create(
                dataset=cls.dataset, user=user, role=role, assigned_by=cls.owner
            )
        other_dataset = Dataset.objects.create(name="Inny zbiór", status=Dataset.Status.ACTIVE)
        for user, role in ((cls.other_owner, "OWNER"), (cls.other_steward, "STEWARD")):
            DatasetAssignment.objects.create(
                dataset=other_dataset, user=user, role=role, assigned_by=cls.other_owner
            )

    def _request(self, state=State.OWNER_REVIEW, requester=None) -> AccessRequest:
        access_request = AccessRequest.objects.create(
            dataset_version=self.version,
            requester=requester or self.engineer,
            ai_project_name="Scoring",
            purpose="Trening modelu",
            valid_until=date(2027, 6, 30),
            state=state,
        )
        AIRiskAssessment.objects.create(
            request=access_request, answers=MINIMAL_ANSWERS, risk_level="MINIMAL"
        )
        return access_request

    def _card(self, access_request):
        return reverse("workflow:request_detail", args=[access_request.pk])

    def _decide_url(self, access_request):
        return reverse("workflow:request_decide", args=[access_request.pk])

    def _post_decision(self, access_request, user, **overrides):
        self.client.force_login(user)
        data = {
            "decision": ApprovalDecision.Decision.APPROVE,
            "justification": "Cel zgodny z klasyfikacją.",
            "expected_state": access_request.state,
            **overrides,
        }
        return self.client.post(self._decide_url(access_request), data)

    def _denied_count(self):
        return AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count()


class DecisionFormOnCardTests(WorkflowViewsTestBase):
    def test_reviewer_of_current_stage_sees_the_form(self) -> None:
        access_request = self._request()
        self.client.force_login(self.owner)
        response = self.client.get(self._card(access_request))
        self.assertContains(response, FORM_HEADING)
        self.assertContains(response, self._decide_url(access_request))

    def test_others_see_card_without_the_form(self) -> None:
        access_request = self._request()
        for user in (self.engineer, self.steward, self.compliance):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(self._card(access_request))
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, FORM_HEADING)

    def test_owner_and_steward_of_another_dataset_get_403_and_audit_entry(self) -> None:
        access_request = self._request()
        for user in (self.other_owner, self.other_steward):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                before = self._denied_count()
                response = self.client.get(self._card(access_request))
                self.assertEqual(response.status_code, 403)
                self.assertEqual(self._denied_count(), before + 1)

    def test_assigned_user_without_global_role_gets_403(self) -> None:
        access_request = self._request()
        self.owner.groups.clear()
        self.client.force_login(self.owner)
        before = self._denied_count()
        self.assertEqual(self.client.get(self._card(access_request)).status_code, 403)
        self.assertEqual(self._denied_count(), before + 1)

    def test_no_form_in_final_state(self) -> None:
        access_request = self._request(state=State.APPROVED)
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(self._card(access_request)), FORM_HEADING)


class DecideViewTests(WorkflowViewsTestBase):
    def test_approval_moves_request_and_shows_message(self) -> None:
        access_request = self._request()
        response = self._post_decision(access_request, self.owner)
        self.assertRedirects(response, self._card(access_request), fetch_redirect_response=False)
        access_request.refresh_from_db()
        self.assertEqual(access_request.state, State.STEWARD_REVIEW)
        page = self.client.get(self._card(access_request))
        self.assertContains(page, "Zapisano decyzję: zatwierdzenie.")
        self.assertContains(page, "Cel zgodny z klasyfikacją.")

    def test_reject_and_return_from_the_form(self) -> None:
        for decision, expected in (("REJECT", State.REJECTED), ("RETURN", State.RETURNED)):
            with self.subTest(decision=decision):
                access_request = self._request()
                self._post_decision(access_request, self.owner, decision=decision)
                access_request.refresh_from_db()
                self.assertEqual(access_request.state, expected)

    def test_missing_justification_or_decision_shows_errors(self) -> None:
        access_request = self._request()
        cases = (
            ({"justification": "   "}, "Podaj uzasadnienie decyzji."),
            ({"decision": ""}, "Wybierz decyzję."),
            ({"decision": "ESCALATE"}, "Wybierz jedną z dostępnych decyzji."),
        )
        for overrides, message in cases:
            with self.subTest(overrides=overrides):
                response = self._post_decision(access_request, self.owner, **overrides)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, message)
        access_request.refresh_from_db()
        self.assertEqual(access_request.state, State.OWNER_REVIEW)
        self.assertFalse(ApprovalDecision.objects.exists())

    def test_user_without_stage_permission_gets_403_and_audit_entry(self) -> None:
        access_request = self._request()
        for user in (self.other_owner, self.steward, self.compliance):
            with self.subTest(user=user.username):
                before = self._denied_count()
                response = self._post_decision(access_request, user)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(self._denied_count(), before + 1)
        access_request.refresh_from_db()
        self.assertEqual(access_request.state, State.OWNER_REVIEW)

    def test_stale_form_without_stage_permission_gets_403_and_audit_entry(self) -> None:
        access_request = self._request(state=State.STEWARD_REVIEW)
        # Obie osoby widzą kartę, ale na etapie Stewarda nie mogą decydować.
        for user in (self.owner, self.compliance):
            with self.subTest(user=user.username):
                before = self._denied_count()
                response = self._post_decision(
                    access_request, user, expected_state=State.OWNER_REVIEW
                )
                self.assertEqual(response.status_code, 403)
                self.assertEqual(self._denied_count(), before + 1)
        access_request.refresh_from_db()
        self.assertEqual(access_request.state, State.STEWARD_REVIEW)
        self.assertFalse(ApprovalDecision.objects.exists())

    def test_superuser_cannot_approve_own_request(self) -> None:
        superuser = make_user("views_superuser", Role.COMPLIANCE_OFFICER)
        superuser.is_superuser = True
        superuser.save()
        access_request = self._request(state=State.COMPLIANCE_REVIEW, requester=superuser)
        before = self._denied_count()
        response = self._post_decision(access_request, superuser)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self._denied_count(), before + 1)
        access_request.refresh_from_db()
        self.assertEqual(access_request.state, State.COMPLIANCE_REVIEW)
        self.assertFalse(ApprovalDecision.objects.exists())

    def test_engineer_who_is_not_requester_gets_403(self) -> None:
        response = self._post_decision(self._request(), self.other_engineer)
        self.assertEqual(response.status_code, 403)

    def test_stale_form_redirects_with_message_and_changes_nothing(self) -> None:
        access_request = self._request(state=State.STEWARD_REVIEW)
        response = self._post_decision(
            access_request, self.steward, expected_state=State.OWNER_REVIEW
        )
        self.assertRedirects(response, self._card(access_request), fetch_redirect_response=False)
        self.assertContains(self.client.get(self._card(access_request)), "zmienił stan")
        access_request.refresh_from_db()
        self.assertEqual(access_request.state, State.STEWARD_REVIEW)

    def test_final_state_cannot_be_changed(self) -> None:
        access_request = self._request(state=State.REJECTED)
        response = self._post_decision(access_request, self.owner)
        self.assertEqual(response.status_code, 403)
        access_request.refresh_from_db()
        self.assertEqual(access_request.state, State.REJECTED)

    def test_get_is_not_allowed(self) -> None:
        self.client.force_login(self.owner)
        response = self.client.get(self._decide_url(self._request()))
        self.assertEqual(response.status_code, 405)

    def test_anonymous_user_is_redirected_to_login(self) -> None:
        access_request = self._request()
        response = self.client.post(self._decide_url(access_request), {})
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)
        access_request.refresh_from_db()
        self.assertEqual(access_request.state, State.OWNER_REVIEW)


class ResubmitViewTests(WorkflowViewsTestBase):
    def setUp(self) -> None:
        self.access_request = self._request(state=State.STEWARD_REVIEW)
        self._post_decision(
            self.access_request,
            self.steward,
            decision=ApprovalDecision.Decision.RETURN,
            justification="Doprecyzuj cel.",
        )
        self.access_request.refresh_from_db()
        self.url = reverse("workflow:request_resubmit", args=[self.access_request.pk])

    def _payload(self, **overrides):
        data = {
            "ai_project_name": "Scoring v2",
            "purpose": "Poprawiony cel",
            "valid_until": (timezone.localdate() + timedelta(days=30)).isoformat(),
            **MINIMAL_ANSWERS,
        }
        data.update(overrides)
        return data

    def test_card_shows_resubmit_button_only_to_requester(self) -> None:
        self.client.force_login(self.engineer)
        self.assertContains(self.client.get(self._card(self.access_request)), RESUBMIT_BUTTON)
        self.client.force_login(self.steward)
        self.assertNotContains(self.client.get(self._card(self.access_request)), RESUBMIT_BUTTON)

    def test_form_shows_return_reason_and_current_values(self) -> None:
        self.client.force_login(self.engineer)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Doprecyzuj cel.")
        self.assertContains(response, 'value="Scoring"')
        self.assertEqual(response.context["questionnaire"].initial, MINIMAL_ANSWERS)

    def test_resubmission_returns_request_to_owner(self) -> None:
        self.client.force_login(self.engineer)
        response = self.client.post(self.url, self._payload())
        self.assertRedirects(
            response, self._card(self.access_request), fetch_redirect_response=False
        )
        self.access_request.refresh_from_db()
        self.assertEqual(self.access_request.state, State.OWNER_REVIEW)
        self.assertEqual(self.access_request.purpose, "Poprawiony cel")
        page = self.client.get(self._card(self.access_request))
        self.assertContains(page, "wrócił do etapu Właściciela")

    def test_unacceptable_answers_reject_the_request(self) -> None:
        self.client.force_login(self.engineer)
        self.client.post(self.url, self._payload(**UNACCEPTABLE_ANSWERS))
        self.access_request.refresh_from_db()
        self.assertEqual(self.access_request.state, State.REJECTED)
        page = self.client.get(self._card(self.access_request))
        self.assertContains(page, "System (automatycznie)")

    def test_past_validity_date_shows_error(self) -> None:
        self.client.force_login(self.engineer)
        response = self.client.post(
            self.url, self._payload(valid_until=timezone.localdate().isoformat())
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Okres ważności musi kończyć się w przyszłości.")
        self.access_request.refresh_from_db()
        self.assertEqual(self.access_request.state, State.RETURNED)

    def test_other_users_get_403_and_audit_entry(self) -> None:
        for user in (self.other_engineer, self.owner, self.steward):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                before = self._denied_count()
                responses = (self.client.get(self.url), self.client.post(self.url, self._payload()))
                for response in responses:
                    self.assertEqual(response.status_code, 403)
                self.assertEqual(self._denied_count(), before + 2)
        self.access_request.refresh_from_db()
        self.assertEqual(self.access_request.state, State.RETURNED)

    def test_request_that_is_not_returned_redirects_to_card(self) -> None:
        AccessRequest.objects.filter(pk=self.access_request.pk).update(state=State.OWNER_REVIEW)
        self.client.force_login(self.engineer)
        response = self.client.post(self.url, self._payload())
        self.assertRedirects(response, self._card(self.access_request))
        self.access_request.refresh_from_db()
        self.assertEqual(self.access_request.purpose, "Trening modelu")

    def test_anonymous_user_is_redirected_to_login(self) -> None:
        self.client.logout()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)
