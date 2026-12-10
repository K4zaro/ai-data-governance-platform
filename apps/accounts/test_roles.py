from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase

from apps.accounts.roles import ROLE_NAMES


EXPECTED_ROLE_NAMES = {
    "AI_ENGINEER",
    "DATA_OWNER",
    "DATA_STEWARD",
    "COMPLIANCE_OFFICER",
    "DPO",
    "ADMIN",
}


class RoleGroupMigrationTests(TestCase):
    def test_migration_creates_the_six_expected_groups(self):
        self.assertEqual(set(ROLE_NAMES), EXPECTED_ROLE_NAMES)
        self.assertEqual(
            set(Group.objects.filter(name__in=EXPECTED_ROLE_NAMES).values_list("name", flat=True)),
            EXPECTED_ROLE_NAMES,
        )

    def test_creating_groups_again_does_not_duplicate_them(self):
        migration = import_module("apps.accounts.migrations.0001_create_role_groups")
        schema_editor = SimpleNamespace(connection=connection)

        migration.create_role_groups(apps, schema_editor)
        migration.create_role_groups(apps, schema_editor)

        self.assertEqual(
            Group.objects.filter(name__in=EXPECTED_ROLE_NAMES).count(),
            len(EXPECTED_ROLE_NAMES),
        )
