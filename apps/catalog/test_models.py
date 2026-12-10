from __future__ import annotations

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.catalog.models import (
    Dataset,
    DatasetAssignment,
    DatasetColumn,
    DatasetVersion,
)

User = get_user_model()


class CatalogModelTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username="catalog_models_user")
        cls.dataset = Dataset.objects.create(name="Zbiór testowy")

    def _version(self, dataset: Dataset | None = None, no: int = 1) -> DatasetVersion:
        return DatasetVersion.objects.create(
            dataset=dataset or self.dataset,
            version_no=no,
            file_path=f"key-{no}.csv",
            uploaded_by=self.user,
        )

    def test_dataset_default_status_is_draft(self) -> None:
        self.assertEqual(self.dataset.status, Dataset.Status.DRAFT)

    def test_dataset_pk_is_uuid(self) -> None:
        self.assertEqual(len(str(self.dataset.pk)), 36)

    def test_version_defaults(self) -> None:
        v = self._version()
        self.assertEqual(v.processing_status, DatasetVersion.ProcessingStatus.PENDING)
        self.assertFalse(v.contains_pii)
        self.assertEqual(v.processing_error, "")

    def test_version_no_unique_per_dataset(self) -> None:
        self._version(no=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._version(no=1)

    def test_same_version_no_allowed_for_other_dataset(self) -> None:
        self._version(no=1)
        other = Dataset.objects.create(name="Inny")
        self._version(dataset=other, no=1)

    def test_assignment_unique_triple(self) -> None:
        DatasetAssignment.objects.create(
            dataset=self.dataset, user=self.user, role="OWNER", assigned_by=self.user
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            DatasetAssignment.objects.create(
                dataset=self.dataset, user=self.user, role="OWNER", assigned_by=self.user
            )

    def test_same_user_can_have_two_roles(self) -> None:
        for role in ("OWNER", "STEWARD"):
            DatasetAssignment.objects.create(
                dataset=self.dataset, user=self.user, role=role, assigned_by=self.user
            )

    def test_column_is_unclassified_by_default(self) -> None:
        col = DatasetColumn.objects.create(version=self._version(), name="pesel", dtype="str")
        self.assertIsNone(col.classification)
        self.assertIsNone(col.classified_by)

    def test_column_can_store_classification(self) -> None:
        col = DatasetColumn.objects.create(
            version=self._version(),
            name="pesel",
            dtype="str",
            classification=DatasetColumn.Classification.PII,
            detected_type="PESEL",
            classified_by=DatasetColumn.ClassifiedBy.AUTO,
        )
        col.refresh_from_db()
        self.assertEqual(col.classification, "PII")
        self.assertEqual(col.classified_by, "AUTO")

    def test_detection_confidence_is_null_by_default(self) -> None:
        col = DatasetColumn.objects.create(version=self._version(), name="pesel", dtype="str")
        self.assertIsNone(col.detection_confidence)

    def test_detection_confidence_outside_0_1_is_rejected_by_database(self) -> None:
        version = self._version()
        for value in (-0.1, 1.5):
            with self.subTest(value=value), self.assertRaises(IntegrityError), transaction.atomic():
                DatasetColumn.objects.create(
                    version=version, name="pesel", dtype="str", detection_confidence=value
                )

    def test_contains_pii_is_on_version_not_dataset(self) -> None:
        self.assertNotIn("contains_pii", [f.name for f in Dataset._meta.get_fields()])
        self.assertIn("contains_pii", [f.name for f in DatasetVersion._meta.get_fields()])