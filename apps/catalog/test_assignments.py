"""IAP-12 / FR-1.4: przypisywanie Właścicieli i Stewardów."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog
from apps.catalog.models import Dataset, DatasetAssignment
from apps.catalog.assignments import (
    CatalogRuleError,
    activate_dataset,
    assign_user,
    missing_roles,
    remove_assignment,
)

User = get_user_model()
OWNER = DatasetAssignment.Role.OWNER
STEWARD = DatasetAssignment.Role.STEWARD


def make_user(username, *roles, **extra):
    user = User.objects.create_user(username=username, password="haslo-testowe-123", **extra)
    for role in roles:
        user.groups.add(Group.objects.get(name=role.value))
    return user


class AssignmentServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin_iap12", Role.ADMIN)
        cls.owner = make_user("owner_iap12", Role.DATA_OWNER)
        cls.owner2 = make_user("owner2_iap12", Role.DATA_OWNER)
        cls.steward = make_user("steward_iap12", Role.DATA_STEWARD)
        cls.engineer = make_user("engineer_iap12", Role.AI_ENGINEER)

    def setUp(self):
        self.dataset = Dataset.objects.create(name="Wnioski kredytowe")

    def test_assign_owner_and_steward(self):
        assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        assign_user(self.dataset, self.steward, STEWARD, by=self.admin)
        self.assertEqual(self.dataset.assignments.count(), 2)

    def test_many_owners_allowed(self):
        assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        assign_user(self.dataset, self.owner2, OWNER, by=self.admin)
        self.assertEqual(self.dataset.assignments.filter(role=OWNER).count(), 2)

    def test_user_without_matching_group_is_rejected(self):
        with self.assertRaisesMessage(CatalogRuleError, "nie ma roli DATA_STEWARD"):
            assign_user(self.dataset, self.owner, STEWARD, by=self.admin)
        with self.assertRaises(CatalogRuleError):
            assign_user(self.dataset, self.engineer, OWNER, by=self.admin)
        self.assertFalse(self.dataset.assignments.exists())

    def test_inactive_user_is_rejected(self):
        inactive = make_user("inactive_iap12", Role.DATA_OWNER, is_active=False)
        with self.assertRaises(CatalogRuleError):
            assign_user(self.dataset, inactive, OWNER, by=self.admin)

    def test_duplicate_assignment_is_rejected(self):
        assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        with self.assertRaisesMessage(CatalogRuleError, "ma już tę rolę"):
            assign_user(self.dataset, self.owner, OWNER, by=self.admin)

    def test_assignment_change_is_audited_without_pii(self):
        # Drugi Właściciel, żeby usunięcie nie trafiło w blokadę ostatniego Właściciela (IAP-82).
        DatasetAssignment.objects.create(
            dataset=self.dataset, user=self.owner2, role=OWNER, assigned_by=self.admin
        )
        a = assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        remove_assignment(a, by=self.admin)
        logs = AuditLog.objects.filter(
            action=AuditAction.ASSIGNMENT_CHANGED, object_id=str(self.dataset.pk)
        ).order_by("ts_utc", "id")
        self.assertEqual(logs.count(), 2)
        added, removed = logs
        self.assertEqual(added.actor, self.admin)
        self.assertEqual(added.after["change"], "added")
        self.assertEqual(added.after["user_id"], self.owner.pk)
        self.assertEqual(removed.before["change"], "removed")
        self.assertNotIn("owner_iap12", str(added.after) + str(removed.before))

    def test_missing_roles(self):
        self.assertEqual(missing_roles(self.dataset), [OWNER, STEWARD])
        assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        self.assertEqual(missing_roles(self.dataset), [STEWARD])

    def test_activation_blocked_without_both_roles(self):
        assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        with self.assertRaisesMessage(CatalogRuleError, "Data Steward"):
            activate_dataset(self.dataset, by=self.admin)
        self.dataset.refresh_from_db()
        self.assertEqual(self.dataset.status, Dataset.Status.DRAFT)

    def test_activation_with_both_roles_is_audited(self):
        assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        assign_user(self.dataset, self.steward, STEWARD, by=self.admin)
        activate_dataset(self.dataset, by=self.admin)
        self.dataset.refresh_from_db()
        self.assertEqual(self.dataset.status, Dataset.Status.ACTIVE)
        log = AuditLog.objects.get(action=AuditAction.DATASET_STATUS_CHANGED)
        self.assertEqual(log.before, {"status": "DRAFT"})
        self.assertEqual(log.after, {"status": "ACTIVE"})

    def test_cannot_activate_twice(self):
        assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        assign_user(self.dataset, self.steward, STEWARD, by=self.admin)
        activate_dataset(self.dataset, by=self.admin)
        with self.assertRaises(CatalogRuleError):
            activate_dataset(self.dataset, by=self.admin)

    def test_active_dataset_keeps_last_owner(self):
        a = assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        assign_user(self.dataset, self.steward, STEWARD, by=self.admin)
        activate_dataset(self.dataset, by=self.admin)
        with self.assertRaisesMessage(CatalogRuleError, "co najmniej jednego Właściciela"):
            remove_assignment(a, by=self.admin)
        self.assertTrue(DatasetAssignment.objects.filter(pk=a.pk).exists())

    def test_active_dataset_keeps_last_steward(self):
        assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        s = assign_user(self.dataset, self.steward, STEWARD, by=self.admin)
        activate_dataset(self.dataset, by=self.admin)
        with self.assertRaisesMessage(CatalogRuleError, "co najmniej jedną osobę"):
            remove_assignment(s, by=self.admin)
        self.assertTrue(DatasetAssignment.objects.filter(pk=s.pk).exists())

    def test_active_dataset_can_drop_owner_when_another_remains(self):
        a = assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        assign_user(self.dataset, self.owner2, OWNER, by=self.admin)
        assign_user(self.dataset, self.steward, STEWARD, by=self.admin)
        activate_dataset(self.dataset, by=self.admin)
        remove_assignment(a, by=self.admin)
        self.assertEqual(self.dataset.assignments.filter(role=OWNER).count(), 1)

    def test_draft_dataset_keeps_last_owner(self):
        # IAP-82: dawniej test_draft_dataset_can_drop_last_owner, wynik odwrócony.
        a = assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        with self.assertRaisesMessage(CatalogRuleError, "co najmniej jednego Właściciela"):
            remove_assignment(a, by=self.admin)
        self.assertTrue(DatasetAssignment.objects.filter(pk=a.pk).exists())
        self.assertFalse(
            AuditLog.objects.filter(
                action=AuditAction.ASSIGNMENT_CHANGED, before__change="removed"
            ).exists()
        )

    def test_owner_cannot_remove_himself_when_last(self):
        a = assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        with self.assertRaises(CatalogRuleError):
            remove_assignment(a, by=self.owner)
        self.assertTrue(DatasetAssignment.objects.filter(pk=a.pk).exists())

    def test_archived_dataset_keeps_last_owner(self):
        a = assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        Dataset.objects.filter(pk=self.dataset.pk).update(status=Dataset.Status.ARCHIVED)
        with self.assertRaises(CatalogRuleError):
            remove_assignment(a, by=self.admin)
        self.assertTrue(DatasetAssignment.objects.filter(pk=a.pk).exists())

    def test_draft_dataset_can_drop_owner_when_another_remains(self):
        a = assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        assign_user(self.dataset, self.owner2, OWNER, by=self.admin)
        remove_assignment(a, by=self.owner)
        self.assertEqual(
            list(self.dataset.assignments.filter(role=OWNER).values_list("user", flat=True)),
            [self.owner2.pk],
        )

    def test_draft_dataset_can_drop_last_steward(self):
        # Ostatni Steward w Szkicu: bez zmian (Steward nie zarządza przypisaniami).
        assign_user(self.dataset, self.owner, OWNER, by=self.admin)
        s = assign_user(self.dataset, self.steward, STEWARD, by=self.admin)
        remove_assignment(s, by=self.admin)
        self.assertFalse(self.dataset.assignments.filter(role=STEWARD).exists())


class AssignmentViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin_v12", Role.ADMIN)
        cls.owner = make_user("owner_v12", Role.DATA_OWNER)
        cls.other_owner = make_user("other_owner_v12", Role.DATA_OWNER)
        cls.steward = make_user("steward_v12", Role.DATA_STEWARD)
        cls.engineer = make_user("engineer_v12", Role.AI_ENGINEER)

    def setUp(self):
        self.dataset = Dataset.objects.create(name="Telemetria IoT")
        self.page = reverse("catalog:dataset_assignments", args=[self.dataset.pk])
        self.add = reverse("catalog:assignment_add", args=[self.dataset.pk])
        self.activate = reverse("catalog:dataset_activate", args=[self.dataset.pk])

    def test_anonymous_redirected_to_login(self):
        response = self.client.get(self.page)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_any_logged_user_can_view_but_not_manage(self):
        self.client.force_login(self.engineer)
        response = self.client.get(self.page)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Przypisz")

    def test_admin_adds_owner_via_form(self):
        self.client.force_login(self.admin)
        response = self.client.post(self.add, {"user": self.owner.pk, "role": OWNER}, follow=True)
        self.assertContains(response, "Dodano przypisanie.")
        self.assertTrue(
            self.dataset.assignments.filter(user=self.owner, role=OWNER).exists()
        )

    def test_assigned_owner_can_manage(self):
        DatasetAssignment.objects.create(
            dataset=self.dataset, user=self.owner, role=OWNER, assigned_by=self.admin
        )
        self.client.force_login(self.owner)
        self.client.post(self.add, {"user": self.steward.pk, "role": STEWARD})
        self.assertTrue(self.dataset.assignments.filter(user=self.steward).exists())

    def test_unassigned_owner_gets_403_and_audit(self):
        self.client.force_login(self.other_owner)
        response = self.client.post(self.add, {"user": self.steward.pk, "role": STEWARD})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.dataset.assignments.exists())
        self.assertTrue(
            AuditLog.objects.filter(
                action=AuditAction.ACCESS_DENIED, object_id=str(self.dataset.pk)
            ).exists()
        )

    def test_get_on_post_only_endpoints_not_allowed(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.add).status_code, 405)
        self.assertEqual(self.client.get(self.activate).status_code, 405)

    def test_wrong_group_shows_error_message(self):
        self.client.force_login(self.admin)
        response = self.client.post(self.add, {"user": self.owner.pk, "role": STEWARD}, follow=True)
        self.assertContains(response, "nie ma roli DATA_STEWARD")
        self.assertFalse(self.dataset.assignments.exists())

    def test_activate_button_flow(self):
        self.client.force_login(self.admin)
        response = self.client.post(self.activate, follow=True)
        self.assertContains(response, "Nie można aktywować zbioru")
        self.client.post(self.add, {"user": self.owner.pk, "role": OWNER})
        self.client.post(self.add, {"user": self.steward.pk, "role": STEWARD})
        response = self.client.post(self.activate, follow=True)
        self.assertContains(response, "Zbiór jest aktywny.")
        self.dataset.refresh_from_db()
        self.assertEqual(self.dataset.status, Dataset.Status.ACTIVE)

    def test_last_owner_removing_himself_sees_message(self):
        a = DatasetAssignment.objects.create(
            dataset=self.dataset, user=self.owner, role=OWNER, assigned_by=self.admin
        )
        self.client.force_login(self.owner)
        url = reverse("catalog:assignment_remove", args=[self.dataset.pk, a.pk])
        response = self.client.post(url, follow=True)
        self.assertContains(response, "co najmniej jednego Właściciela")
        self.assertNotContains(response, "Usunięto przypisanie.")
        self.assertTrue(DatasetAssignment.objects.filter(pk=a.pk).exists())

    def test_admin_replaces_owner_add_then_remove(self):
        old = DatasetAssignment.objects.create(
            dataset=self.dataset, user=self.owner, role=OWNER, assigned_by=self.admin
        )
        self.client.force_login(self.admin)
        url = reverse("catalog:assignment_remove", args=[self.dataset.pk, old.pk])
        response = self.client.post(url, follow=True)
        self.assertContains(response, "co najmniej jednego Właściciela")
        self.client.post(self.add, {"user": self.other_owner.pk, "role": OWNER})
        response = self.client.post(url, follow=True)
        self.assertContains(response, "Usunięto przypisanie.")
        self.assertEqual(
            list(self.dataset.assignments.filter(role=OWNER).values_list("user", flat=True)),
            [self.other_owner.pk],
        )

    def test_remove_from_other_dataset_returns_404(self):
        other = Dataset.objects.create(name="Inny zbiór")
        a = DatasetAssignment.objects.create(
            dataset=other, user=self.owner, role=OWNER, assigned_by=self.admin
        )
        self.client.force_login(self.admin)
        url = reverse("catalog:assignment_remove", args=[self.dataset.pk, a.pk])
        self.assertEqual(self.client.post(url).status_code, 404)
        self.assertTrue(DatasetAssignment.objects.filter(pk=a.pk).exists())
