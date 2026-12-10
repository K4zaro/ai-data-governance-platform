"""IAP-83 / FR-1.3: ręczna korekta klasyfikacji kolumny przez Stewarda."""

from __future__ import annotations

import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog
from apps.catalog.assignments import CatalogRuleError
from apps.catalog.classification_review import can_classify, change_column_classification
from apps.catalog.models import Dataset, DatasetAssignment, DatasetColumn, DatasetVersion
from apps.catalog.storage import save_dataset_file
from apps.catalog.tasks import profile_dataset_version

User = get_user_model()
Classification = DatasetColumn.Classification
ClassifiedBy = DatasetColumn.ClassifiedBy
Status = DatasetVersion.ProcessingStatus

# Syntetyczny PESEL z poprawną sumą kontrolną; nie może trafić do audit logu.
CSV = "id;pesel;kraj\n1;44051401359;PL\n2;02270803624;PL\n".encode("utf-8")


def make_user(username, *roles):
    user = User.objects.create_user(username=username, password="haslo-testowe-123")
    for role in roles:
        user.groups.add(Group.objects.get(name=role.value))
    return user


class ClassificationReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin_iap83", Role.ADMIN)
        cls.steward = make_user("steward_iap83", Role.DATA_STEWARD)
        cls.other_steward = make_user("steward2_iap83", Role.DATA_STEWARD)
        cls.owner = make_user("owner_iap83", Role.DATA_OWNER)
        cls.engineer = make_user("engineer_iap83", Role.AI_ENGINEER)

    def setUp(self):
        self.dataset = Dataset.objects.create(name="Wnioski kredytowe")
        DatasetAssignment.objects.create(
            dataset=self.dataset,
            user=self.steward,
            role=DatasetAssignment.Role.STEWARD,
            assigned_by=self.admin,
        )
        self.version = DatasetVersion.objects.create(
            dataset=self.dataset,
            version_no=1,
            file_path="x.csv",
            uploaded_by=self.owner,
            processing_status=Status.DONE,
            row_count=2,
        )
        self.public_col = DatasetColumn.objects.create(
            version=self.version,
            name="kraj",
            dtype="string",
            classification=Classification.PUBLIC,
            classified_by=ClassifiedBy.AUTO,
        )
        self.pii_col = DatasetColumn.objects.create(
            version=self.version,
            name="pesel",
            dtype="string",
            classification=Classification.PII,
            classified_by=ClassifiedBy.AUTO,
            detection_confidence=1.0,
        )
        self.version.contains_pii = True
        self.version.save(update_fields=["contains_pii"])

    def url(self, column=None, version_no=1):
        column = column or self.public_col
        return reverse(
            "catalog:column_classification", args=[self.dataset.pk, version_no, column.pk]
        )

    def post(self, user, classification, column=None):
        self.client.force_login(user)
        return self.client.post(self.url(column), {"classification": classification})

    # --- zmiana ---------------------------------------------------------------------------

    def test_assigned_steward_changes_classification(self):
        response = self.post(self.steward, Classification.SENSITIVE)

        self.assertEqual(response.status_code, 302)
        self.public_col.refresh_from_db()
        self.assertEqual(self.public_col.classification, Classification.SENSITIVE)
        self.assertEqual(self.public_col.classified_by, ClassifiedBy.MANUAL)

    def test_admin_can_change_classification(self):
        response = self.post(self.admin, Classification.INTERNAL)

        self.assertEqual(response.status_code, 302)
        self.public_col.refresh_from_db()
        self.assertEqual(self.public_col.classification, Classification.INTERNAL)
        self.assertEqual(self.public_col.classified_by, ClassifiedBy.MANUAL)

    def test_manual_change_clears_detection_confidence(self):
        self.post(self.steward, Classification.PUBLIC, column=self.pii_col)

        self.pii_col.refresh_from_db()
        self.assertIsNone(self.pii_col.detection_confidence)

    def test_invalid_classification_is_rejected(self):
        response = self.post(self.steward, "TOP_SECRET")

        self.assertEqual(response.status_code, 302)
        self.public_col.refresh_from_db()
        self.assertEqual(self.public_col.classified_by, ClassifiedBy.AUTO)
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.CLASSIFICATION_CHANGED).exists())

    def test_confirming_same_value_marks_column_manual(self):
        self.post(self.steward, Classification.PUBLIC)

        self.public_col.refresh_from_db()
        self.assertEqual(self.public_col.classified_by, ClassifiedBy.MANUAL)

    def test_repeating_same_manual_choice_changes_nothing_and_is_not_audited(self):
        self.post(self.steward, Classification.INTERNAL)
        self.post(self.steward, Classification.INTERNAL)

        self.assertEqual(
            AuditLog.objects.filter(action=AuditAction.CLASSIFICATION_CHANGED).count(), 1
        )

    def test_change_requires_finished_processing(self):
        DatasetVersion.objects.filter(pk=self.version.pk).update(processing_status=Status.RUNNING)

        with self.assertRaises(CatalogRuleError):
            change_column_classification(self.public_col, Classification.PII, by=self.steward)

    # --- 403 ------------------------------------------------------------------------------

    def test_other_roles_get_403_and_nothing_changes(self):
        for user in (self.owner, self.engineer, self.other_steward):
            with self.subTest(user=user.username):
                response = self.post(user, Classification.SENSITIVE)
                self.assertEqual(response.status_code, 403)

        self.public_col.refresh_from_db()
        self.assertEqual(self.public_col.classification, Classification.PUBLIC)
        self.assertEqual(self.public_col.classified_by, ClassifiedBy.AUTO)

    def test_unassigned_steward_denial_is_audited(self):
        self.post(self.other_steward, Classification.SENSITIVE)

        log = AuditLog.objects.get(action=AuditAction.ACCESS_DENIED, object_id=str(self.dataset.pk))
        self.assertEqual(log.actor, self.other_steward)

    def test_anonymous_user_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.post(self.url(), {"classification": Classification.PII})

        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])

    def test_column_of_another_dataset_is_404(self):
        other = Dataset.objects.create(name="Inny zbiór")
        url = reverse("catalog:column_classification", args=[other.pk, 1, self.public_col.pk])
        self.client.force_login(self.admin)

        response = self.client.post(url, {"classification": Classification.PII})

        self.assertEqual(response.status_code, 404)

    def test_get_is_not_allowed(self):
        self.client.force_login(self.steward)

        self.assertEqual(self.client.get(self.url()).status_code, 405)

    def test_can_classify_permissions(self):
        self.assertTrue(can_classify(self.admin, self.dataset))
        self.assertTrue(can_classify(self.steward, self.dataset))
        self.assertFalse(can_classify(self.other_steward, self.dataset))
        self.assertFalse(can_classify(self.owner, self.dataset))

    # --- audit log ------------------------------------------------------------------------

    def test_change_is_audited_with_before_and_after_and_no_file_values(self):
        self.post(self.steward, Classification.SENSITIVE, column=self.pii_col)

        log = AuditLog.objects.get(action=AuditAction.CLASSIFICATION_CHANGED)
        self.assertEqual(log.actor, self.steward)
        self.assertEqual(log.object_type, "dataset_column")
        self.assertEqual(log.object_id, str(self.pii_col.pk))
        self.assertEqual(
            log.before,
            {
                "column_id": self.pii_col.pk,
                "version_id": self.version.pk,
                "classification": "PII",
                "classified_by": "AUTO",
            },
        )
        self.assertEqual(
            log.after,
            {
                "column_id": self.pii_col.pk,
                "version_id": self.version.pk,
                "classification": "SENSITIVE",
                "classified_by": "MANUAL",
            },
        )
        self.assertNotIn("pesel", str(log.before) + str(log.after))

    # --- contains_pii ---------------------------------------------------------------------

    def test_contains_pii_is_recalculated_both_ways(self):
        self.post(self.steward, Classification.PUBLIC, column=self.pii_col)
        self.version.refresh_from_db()
        self.assertFalse(self.version.contains_pii)

        self.post(self.steward, Classification.SENSITIVE, column=self.public_col)
        self.version.refresh_from_db()
        self.assertTrue(self.version.contains_pii)

    def test_contains_pii_stays_true_while_another_pii_column_remains(self):
        DatasetColumn.objects.create(
            version=self.version,
            name="email",
            dtype="string",
            classification=Classification.PII,
            classified_by=ClassifiedBy.AUTO,
        )
        self.post(self.steward, Classification.PUBLIC, column=self.pii_col)

        self.version.refresh_from_db()
        self.assertTrue(self.version.contains_pii)

    # --- karta zbioru ---------------------------------------------------------------------

    def test_detail_shows_form_only_to_authorized_users(self):
        detail = reverse("catalog:dataset_detail", args=[self.dataset.pk])

        self.client.force_login(self.steward)
        self.assertContains(self.client.get(detail), self.url())

        self.client.force_login(self.owner)
        response = self.client.get(detail)
        self.assertNotContains(response, self.url())
        self.assertContains(response, "Dane osobowe")


class ManualClassificationSurvivesProfilingTests(TestCase):
    """Ponowne profilowanie tej samej wersji nie nadpisuje ręcznego wyboru (IAP-83)."""

    @classmethod
    def setUpTestData(cls):
        cls.steward = make_user("steward_reprofile", Role.DATA_STEWARD)
        cls.owner = make_user("owner_reprofile", Role.DATA_OWNER)

    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name).resolve() / "datasets_volume"
        root.mkdir(parents=True)
        override = override_settings(
            STORAGES={
                **settings.STORAGES,
                "datasets": {
                    "BACKEND": "apps.catalog.storage.DatasetFileSystemStorage",
                    "OPTIONS": {"location": root},
                },
            }
        )
        override.enable()
        self.addCleanup(override.disable)
        dataset = Dataset.objects.create(name="Wnioski")
        self.version = DatasetVersion.objects.create(
            dataset=dataset,
            version_no=1,
            file_path=save_dataset_file(CSV, filename="dane.csv"),
            uploaded_by=self.owner,
        )

    def _profile(self):
        DatasetVersion.objects.filter(pk=self.version.pk).update(
            processing_status=Status.PENDING, processing_started_at=None
        )
        self.assertTrue(profile_dataset_version.delay(self.version.pk).successful())
        self.version.refresh_from_db()

    def test_manual_choice_is_kept_and_auto_columns_are_refreshed(self):
        self._profile()
        pesel = self.version.columns.get(name="pesel")
        self.assertEqual(pesel.classification, Classification.PII)
        self.assertTrue(self.version.contains_pii)

        change_column_classification(pesel, Classification.PUBLIC, by=self.steward)
        self.version.refresh_from_db()
        self.assertFalse(self.version.contains_pii)

        self._profile()

        pesel = self.version.columns.get(name="pesel")
        self.assertEqual(pesel.classification, Classification.PUBLIC)
        self.assertEqual(pesel.classified_by, ClassifiedBy.MANUAL)
        self.assertEqual(self.version.columns.filter(name="pesel").count(), 1)
        self.assertEqual(self.version.columns.count(), 3)
        self.assertFalse(self.version.contains_pii)
        self.assertTrue(
            self.version.columns.exclude(name="pesel")
            .filter(classified_by=ClassifiedBy.AUTO)
            .exists()
        )

    def test_contains_pii_counts_manual_pii_after_reprofiling(self):
        self._profile()
        kraj = self.version.columns.get(name="kraj")
        change_column_classification(kraj, Classification.SENSITIVE, by=self.steward)

        self._profile()

        self.assertEqual(
            self.version.columns.get(name="kraj").classification, Classification.SENSITIVE
        )
        self.assertTrue(self.version.contains_pii)


class ClassificationFormInHtmxFragmentTests(TestCase):
    """Fragment HTMX ``dataset_processing`` też pokazuje formularz klasyfikacji (IAP-83)."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin_htmx83", Role.ADMIN)
        cls.steward = make_user("steward_htmx83", Role.DATA_STEWARD)
        cls.other_steward = make_user("steward2_htmx83", Role.DATA_STEWARD)
        cls.owner = make_user("owner_htmx83", Role.DATA_OWNER)
        cls.dataset = Dataset.objects.create(name="Wnioski kredytowe")
        DatasetAssignment.objects.create(
            dataset=cls.dataset,
            user=cls.steward,
            role=DatasetAssignment.Role.STEWARD,
            assigned_by=cls.admin,
        )
        cls.version = DatasetVersion.objects.create(
            dataset=cls.dataset,
            version_no=1,
            file_path="v1.csv",
            uploaded_by=cls.owner,
            processing_status=Status.DONE,
        )
        cls.column = DatasetColumn.objects.create(
            version=cls.version,
            name="kraj",
            dtype="string",
            classification=Classification.PUBLIC,
            classified_by=ClassifiedBy.AUTO,
        )
        # Druga wersja w trakcie przetwarzania: odcisk stanu różni się od przesłanego w "stan".
        DatasetVersion.objects.create(
            dataset=cls.dataset, version_no=2, file_path="v2.csv", uploaded_by=cls.owner
        )
        cls.panel_url = reverse("catalog:dataset_processing", args=[cls.dataset.pk])
        cls.form_url = reverse(
            "catalog:column_classification", args=[cls.dataset.pk, 1, cls.column.pk]
        )

    def panel(self, user):
        self.client.force_login(user)
        return self.client.get(
            self.panel_url, {"stan": "stary-odcisk", "wersja": 1}, headers={"HX-Request": "true"}
        )

    def test_fragment_shows_form_to_assigned_steward_and_admin(self):
        for user in (self.steward, self.admin):
            with self.subTest(user=user.username):
                response = self.panel(user)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, self.form_url)

    def test_fragment_hides_form_from_other_roles(self):
        for user in (self.owner, self.other_steward):
            with self.subTest(user=user.username):
                response = self.panel(user)

                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, self.form_url)
                self.assertContains(response, "Publiczne")
