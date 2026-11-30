import uuid

from django.conf import settings
from django.db import models


class Dataset(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Szkic"
        ACTIVE = "ACTIVE", "Aktywny"
        ARCHIVED = "ARCHIVED", "Zarchiwizowany"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    tags = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    refresh_sla_days = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "datasets"

    def __str__(self):
        return self.name


class DatasetVersion(models.Model):
    class ProcessingStatus(models.TextChoices):
        PENDING = "PENDING", "Oczekuje"
        RUNNING = "RUNNING", "W toku"
        DONE = "DONE", "Zakończone"
        FAILED = "FAILED", "Błąd"

    dataset = models.ForeignKey(Dataset, on_delete=models.CASCADE, related_name="versions")
    version_no = models.PositiveIntegerField()
    file_path = models.CharField(
        max_length=500,
        help_text="Klucz pliku w magazynie datasets (apps.catalog.storage)",
    )
    row_count = models.PositiveIntegerField(null=True, blank=True)
    contains_pii = models.BooleanField(default=False)
    processing_status = models.CharField(
        max_length=20, choices=ProcessingStatus.choices, default=ProcessingStatus.PENDING
    )
    processing_error = models.TextField(blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="uploaded_versions"
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "dataset_versions"
        ordering = ["dataset", "-version_no"]
        constraints = [
            models.UniqueConstraint(fields=["dataset", "version_no"], name="uniq_dataset_version_no")
        ]

    def __str__(self):
        return f"{self.dataset} v{self.version_no}"


class DatasetColumn(models.Model):
    class Classification(models.TextChoices):
        PUBLIC = "PUBLIC", "Publiczne"
        INTERNAL = "INTERNAL", "Wewnętrzne"
        PII = "PII", "Dane osobowe"
        SENSITIVE = "SENSITIVE", "Dane wrażliwe"

    class ClassifiedBy(models.TextChoices):
        AUTO = "AUTO", "Automatycznie"
        MANUAL = "MANUAL", "Ręcznie"

    version = models.ForeignKey(DatasetVersion, on_delete=models.CASCADE, related_name="columns")
    name = models.CharField(max_length=255)
    dtype = models.CharField(max_length=50)
    classification = models.CharField(
        max_length=20,
        choices=Classification.choices,
        null=True,
        blank=True,
        help_text="NULL = jeszcze nie sklasyfikowano",
    )
    detected_type = models.CharField(max_length=50, blank=True)  # np. PESEL, EMAIL
    classified_by = models.CharField(
        max_length=10,
        choices=ClassifiedBy.choices,
        null=True,
        blank=True,
        help_text="NULL = jeszcze nie sklasyfikowano",
    )

    class Meta:
        db_table = "dataset_columns"

    def __str__(self):
        return f"{self.name} ({self.classification or 'niesklasyfikowana'})"

class DatasetAssignment(models.Model):
    class Role(models.TextChoices):
        OWNER = "OWNER", "Właściciel danych"
        STEWARD = "STEWARD", "Data Steward"

    dataset = models.ForeignKey(Dataset, on_delete=models.CASCADE, related_name="assignments")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="dataset_assignments"
    )
    role = models.CharField(max_length=10, choices=Role.choices)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    assigned_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "dataset_assignments"
        constraints = [
            models.UniqueConstraint(fields=["dataset", "user", "role"], name="uniq_dataset_user_role")
        ]

    def __str__(self):
        return f"{self.user} - {self.role} - {self.dataset}"