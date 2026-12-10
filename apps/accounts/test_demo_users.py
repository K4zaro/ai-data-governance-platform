import os
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from apps.accounts.roles import Role


DEMO_PASSWORD = "ExampleDemoPassword123!"


@override_settings(DEMO_MODE=True)
class CreateDemoUsersTests(TestCase):
    def run_command(self, password=DEMO_PASSWORD):
        with patch.dict(os.environ, {"DEMO_USER_PASSWORD": password}):
            call_command("create_demo_users", stdout=StringIO())

    def test_creates_one_user_for_each_role_with_hashed_password(self):
        self.run_command()

        User = get_user_model()
        self.assertEqual(User.objects.filter(username__startswith="demo_").count(), len(Role))
        for role in Role:
            with self.subTest(role=role):
                user = User.objects.get(username=f"demo_{role.value.lower()}")
                self.assertTrue(user.check_password(DEMO_PASSWORD))
                self.assertNotEqual(user.password, DEMO_PASSWORD)
                self.assertEqual(user.is_staff, role is Role.ADMIN)
                self.assertEqual(
                    list(user.groups.values_list("name", flat=True)),
                    [role.value],
                )

    def test_rerun_does_not_duplicate_users_or_reset_passwords(self):
        self.run_command()
        User = get_user_model()
        user = User.objects.get(username="demo_ai_engineer")
        user.set_password("ChangedPassword123!")
        user.save(update_fields=["password"])

        self.run_command()

        self.assertEqual(User.objects.filter(username__startswith="demo_").count(), len(Role))
        user.refresh_from_db()
        self.assertTrue(user.check_password("ChangedPassword123!"))

    def test_rerun_restores_staff_access_for_demo_admin(self):
        self.run_command()
        admin_user = get_user_model().objects.get(username="demo_admin")
        admin_user.is_staff = False
        admin_user.save(update_fields=["is_staff"])

        self.run_command()

        admin_user.refresh_from_db()
        self.assertTrue(admin_user.is_staff)
        self.assertTrue(admin_user.groups.filter(name=Role.ADMIN.value).exists())

    def test_requires_explicit_password(self):
        with self.assertRaisesMessage(CommandError, "DEMO_USER_PASSWORD"):
            self.run_command(password="")

        self.assertFalse(get_user_model().objects.filter(username__startswith="demo_").exists())

    @override_settings(DEMO_MODE=False)
    def test_refuses_to_create_users_when_demo_mode_is_disabled(self):
        with self.assertRaisesMessage(CommandError, "DEMO_MODE=true"):
            self.run_command()

        self.assertFalse(get_user_model().objects.filter(username__startswith="demo_").exists())

    def test_existing_username_with_different_roles_is_not_changed(self):
        User = get_user_model()
        existing_user = User.objects.create_user(
            username="demo_data_owner",
            password="ExistingPassword123!",
        )

        with self.assertRaisesMessage(CommandError, "demo_data_owner"):
            self.run_command()

        existing_user.refresh_from_db()
        self.assertTrue(existing_user.check_password("ExistingPassword123!"))
        self.assertFalse(existing_user.groups.exists())
        self.assertEqual(User.objects.filter(username__startswith="demo_").count(), 1)
