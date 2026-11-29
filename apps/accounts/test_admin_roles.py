from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog


class AdminRoleAssignmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.role_admin = User.objects.create_user(
            username="role_admin",
            password="ExamplePassword123!",
            is_staff=True,
        )
        cls.role_admin.groups.add(Group.objects.get(name=Role.ADMIN.value))
        cls.target = User.objects.create_user(
            username="target",
            password="ExamplePassword123!",
        )
        cls.staff_without_admin_role = User.objects.create_user(
            username="other_staff",
            password="ExamplePassword123!",
            is_staff=True,
        )
        cls.superuser = User.objects.create_superuser(
            username="root_admin",
            password="ExamplePassword123!",
        )

    def change_url(self, user):
        return reverse("admin:auth_user_change", args=[user.pk])

    def save_roles(self, user, *roles, extra_data=None):
        data = {
            "groups": [str(Group.objects.get(name=role.value).pk) for role in roles],
            "_save": "Zapisz",
        }
        if extra_data:
            data.update(extra_data)
        return self.client.post(self.change_url(user), data)

    def test_admin_can_assign_and_remove_roles_with_before_after_audit(self):
        self.client.force_login(self.role_admin)
        self.assertEqual(self.client.get(self.change_url(self.target)).status_code, 200)

        self.assertEqual(self.save_roles(self.target, Role.DATA_OWNER).status_code, 302)
        self.assertEqual(
            list(self.target.groups.values_list("name", flat=True)),
            [Role.DATA_OWNER.value],
        )
        first_log = AuditLog.objects.get(action=AuditAction.ROLE_CHANGED)
        self.assertEqual(first_log.actor_id, self.role_admin.pk)
        self.assertEqual(first_log.object_type, "user")
        self.assertEqual(first_log.object_id, str(self.target.pk))
        self.assertEqual(first_log.before, {"roles": []})
        self.assertEqual(first_log.after, {"roles": [Role.DATA_OWNER.value]})

        self.assertEqual(self.save_roles(self.target, Role.DPO).status_code, 302)
        self.assertEqual(list(self.target.groups.values_list("name", flat=True)), [Role.DPO.value])
        latest_log = AuditLog.objects.filter(action=AuditAction.ROLE_CHANGED).first()
        self.assertEqual(latest_log.before, {"roles": [Role.DATA_OWNER.value]})
        self.assertEqual(latest_log.after, {"roles": [Role.DPO.value]})

        self.assertEqual(self.save_roles(self.target).status_code, 302)
        self.assertFalse(self.target.groups.exists())
        latest_log = AuditLog.objects.filter(action=AuditAction.ROLE_CHANGED).first()
        self.assertEqual(latest_log.before, {"roles": [Role.DPO.value]})
        self.assertEqual(latest_log.after, {"roles": []})

    def test_saving_without_role_change_creates_no_audit_entry(self):
        self.client.force_login(self.role_admin)

        self.assertEqual(self.save_roles(self.target).status_code, 302)
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.ROLE_CHANGED).exists())

    def test_role_change_rolls_back_if_audit_cannot_be_written(self):
        self.client.force_login(self.role_admin)

        with patch("apps.accounts.admin.log_audit_event", side_effect=RuntimeError("audit failed")):
            with self.assertRaisesMessage(RuntimeError, "audit failed"):
                self.save_roles(self.target, Role.DATA_OWNER)

        self.assertFalse(self.target.groups.exists())

    def test_admin_role_grants_staff_access_and_removal_revokes_it(self):
        self.client.force_login(self.role_admin)

        self.assertEqual(self.save_roles(self.target, Role.ADMIN).status_code, 302)
        self.target.refresh_from_db()
        self.assertTrue(self.target.is_staff)
        self.client.force_login(self.target)
        self.assertEqual(self.client.get(reverse("admin:auth_user_changelist")).status_code, 200)

        self.client.force_login(self.role_admin)
        self.assertEqual(self.save_roles(self.target).status_code, 302)
        self.target.refresh_from_db()
        self.assertFalse(self.target.is_staff)
        self.client.force_login(self.target)
        response = self.client.get(reverse("admin:auth_user_changelist"))
        self.assertEqual(response.status_code, 302)

    def test_staff_without_admin_role_cannot_assign_groups(self):
        self.client.force_login(self.staff_without_admin_role)

        self.assertEqual(self.client.get(self.change_url(self.target)).status_code, 403)
        self.assertEqual(self.save_roles(self.target, Role.DATA_OWNER).status_code, 403)
        self.assertFalse(self.target.groups.exists())
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.ROLE_CHANGED).exists())
        self.assertEqual(
            AuditLog.objects.filter(
                action=AuditAction.ACCESS_DENIED,
                actor=self.staff_without_admin_role,
            ).count(),
            2,
        )

    def test_role_admin_cannot_escalate_to_superuser_or_assign_other_groups(self):
        self.client.force_login(self.role_admin)

        self.assertEqual(
            self.save_roles(
                self.target,
                Role.DATA_OWNER,
                extra_data={
                    "username": "changed_by_role_admin",
                    "is_superuser": "on",
                    "is_staff": "on",
                    "user_permissions": ["1"],
                },
            ).status_code,
            302,
        )
        self.target.refresh_from_db()
        self.assertEqual(self.target.username, "target")
        self.assertFalse(self.target.is_superuser)
        self.assertFalse(self.target.is_staff)

        unrelated_group = Group.objects.create(name="UNRELATED")
        response = self.client.post(
            self.change_url(self.target),
            {"groups": [str(unrelated_group.pk)], "_save": "Zapisz"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.target.groups.filter(pk=unrelated_group.pk).exists())

    def test_role_admin_cannot_edit_superuser(self):
        self.client.force_login(self.role_admin)

        self.assertEqual(self.client.get(self.change_url(self.superuser)).status_code, 403)
        self.assertEqual(self.save_roles(self.superuser, Role.DATA_OWNER).status_code, 403)
        self.assertFalse(self.superuser.groups.exists())
        self.assertEqual(
            AuditLog.objects.filter(
                action=AuditAction.ACCESS_DENIED,
                actor=self.role_admin,
            ).count(),
            2,
        )

    def test_role_admin_cannot_change_user_password(self):
        self.client.force_login(self.role_admin)
        url = reverse("admin:auth_user_password_change", args=[self.target.pk])

        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {"password1": "NewPassword123!"}).status_code, 403)
        self.target.refresh_from_db()
        self.assertTrue(self.target.check_password("ExamplePassword123!"))
        self.assertEqual(
            AuditLog.objects.filter(
                action=AuditAction.ACCESS_DENIED,
                actor=self.role_admin,
            ).count(),
            2,
        )

    def test_superuser_role_change_is_audited_too(self):
        self.client.force_login(self.superuser)
        response = self.client.post(
            self.change_url(self.target),
            {
                "username": self.target.username,
                "first_name": "",
                "last_name": "",
                "email": "",
                "is_active": "on",
                "date_joined_0": self.target.date_joined.strftime("%Y-%m-%d"),
                "date_joined_1": self.target.date_joined.strftime("%H:%M:%S"),
                "groups": [str(Group.objects.get(name=Role.DPO.value).pk)],
                "_save": "Zapisz",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.target.groups.filter(name=Role.DPO.value).exists())
        log_entry = AuditLog.objects.get(action=AuditAction.ROLE_CHANGED)
        self.assertEqual(log_entry.actor_id, self.superuser.pk)
        self.assertEqual(log_entry.before, {"roles": []})
        self.assertEqual(log_entry.after, {"roles": [Role.DPO.value]})

    def test_role_admin_preserves_unrelated_groups(self):
        unrelated_group = Group.objects.create(name="UNRELATED")
        self.target.groups.add(unrelated_group, Group.objects.get(name=Role.DATA_OWNER.value))
        self.client.force_login(self.role_admin)

        self.assertEqual(self.save_roles(self.target, Role.DPO).status_code, 302)

        self.assertEqual(
            set(self.target.groups.values_list("name", flat=True)),
            {"UNRELATED", Role.DPO.value},
        )
        log_entry = AuditLog.objects.get(action=AuditAction.ROLE_CHANGED)
        self.assertEqual(log_entry.before, {"roles": [Role.DATA_OWNER.value]})
        self.assertEqual(log_entry.after, {"roles": [Role.DPO.value]})

    def test_role_admin_cannot_add_or_delete_users(self):
        self.client.force_login(self.role_admin)

        self.assertEqual(self.client.get(reverse("admin:auth_user_add")).status_code, 403)
        self.assertEqual(
            self.client.get(reverse("admin:auth_user_delete", args=[self.target.pk])).status_code,
            403,
        )
        self.assertEqual(
            AuditLog.objects.filter(
                action=AuditAction.ACCESS_DENIED,
                actor=self.role_admin,
            ).count(),
            2,
        )
