from django.db import migrations, models


def create_default_settings(apps, schema_editor):
    QualitySettings = apps.get_model("quality", "QualitySettings")
    from apps.quality.models import default_weights

    QualitySettings.objects.get_or_create(pk=1, defaults={"weights": default_weights()})


class Migration(migrations.Migration):

    dependencies = [
        ("quality", "0001_quality_models"),
    ]

    operations = [
        migrations.RunPython(create_default_settings, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="qualitysettings",
            constraint=models.CheckConstraint(
                condition=models.Q(("id", 1)),
                name="quality_settings_single_row",
            ),
        ),
    ]
