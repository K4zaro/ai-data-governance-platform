from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("audit", "0002_dataset_status_changed_action"),
    ]

    operations = [
        migrations.AlterField(
            model_name="auditlog",
            name="action",
            field=models.CharField(
                choices=[
                    ("DATASET_REGISTERED", "Rejestracja zbioru"),
                    ("DATASET_VERSION_CREATED", "Nowa wersja zbioru"),
                    ("ASSIGNMENT_CHANGED", "Zmiana przypisania"),
                    ("DATASET_STATUS_CHANGED", "Zmiana statusu zbioru"),
                    ("CLASSIFICATION_CHANGED", "Zmiana klasyfikacji kolumny"),
                    ("ROLE_CHANGED", "Zmiana roli"),
                    ("ACCESS_DENIED", "Odmowa dostępu (403)"),
                ],
                db_index=True,
                max_length=100,
                verbose_name="Akcja",
            ),
        ),
    ]
