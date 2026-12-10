from django.db import migrations


# Historical snapshot: old migrations must keep creating the original six groups
# even if the application's role set changes in a future release.
INITIAL_ROLE_NAMES = (
    "AI_ENGINEER",
    "DATA_OWNER",
    "DATA_STEWARD",
    "COMPLIANCE_OFFICER",
    "DPO",
    "ADMIN",
)


def create_role_groups(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    database_alias = schema_editor.connection.alias
    for name in INITIAL_ROLE_NAMES:
        Group.objects.using(database_alias).get_or_create(name=name)


class Migration(migrations.Migration):
    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.RunPython(create_role_groups, migrations.RunPython.noop),
    ]
