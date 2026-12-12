from __future__ import annotations

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog
from apps.catalog.evaluation_settings import uniqueness_key, update_evaluation_settings
from apps.catalog.models import (
    Dataset,
    DatasetAssignment,
    DatasetColumn,
    DatasetVersion,
)
from apps.catalog.profiling import DTYPE_INTEGER, DTYPE_STRING

User = get_user_model()
Status = DatasetVersion.ProcessingStatus


def make_user(username: str, role: Role):
    user = User.objects.create_user(username=username, password="StrongPassword123!")
    user.groups.add(Group.objects.get(name=role.value))
    return user


class EvaluationSettingsTests(TestCase):
    """SLA odświeżania i klucz unikalności zbioru (IAP-88)."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.admin = make_user("admin_iap88", Role.ADMIN)
        cls.steward = make_user("steward_iap88", Role.DATA_STEWARD)
        cls.other_steward = make_user("steward2_iap88", Role.DATA_STEWARD)
        cls.owner = make_user("owner_iap88", Role.DATA_OWNER)
        cls.engineer = make_user("engineer_iap88", Role.AI_ENGINEER)

    def setUp(self) -> None:
        self.dataset = Dataset.objects.create(name="Wnioski kredytowe")
        for user, role in ((self.steward, "STEWARD"), (self.owner, "OWNER")):
            DatasetAssignment.objects.create(
                dataset=self.dataset, user=user, role=role, assigned_by=self.admin
            )
        self.v1 = DatasetVersion.objects.create(
            dataset=self.dataset,
            version_no=1,
            file_path="v1.csv",
            uploaded_by=self.owner,
            processing_status=Status.DONE,
        )
        for name in ("stara_kolumna", "id"):
            DatasetColumn.objects.create(version=self.v1, name=name, dtype=DTYPE_STRING)
        self.v2 = DatasetVersion.objects.create(
            dataset=self.dataset,
            version_no=2,
            file_path="v2.csv",
            uploaded_by=self.owner,
            processing_status=Status.DONE,
        )
        for name, dtype in (("id", DTYPE_INTEGER), ("pesel", DTYPE_STRING), ("data_wniosku", DTYPE_STRING)):
            DatasetColumn.objects.create(version=self.v2, name=name, dtype=dtype)
        self.url = reverse("catalog:dataset_evaluation_settings", args=[self.dataset.pk])
        self.card_url = reverse("catalog:dataset_detail", args=[self.dataset.pk])
        self.client.force_login(self.steward)

    def post(self, sla="", keys=()):
        return self.client.post(self.url, {"refresh_sla_days": sla, "key_columns": list(keys)})

    def settings_logs(self):
        return AuditLog.objects.filter(action=AuditAction.EVALUATION_SETTINGS_CHANGED)

    # --- zapis ---

    def test_steward_saves_sla_and_key(self) -> None:
        response = self.post(sla="7", keys=["id", "pesel"])

        self.assertRedirects(response, self.card_url)
        self.dataset.refresh_from_db()
        self.assertEqual(self.dataset.refresh_sla_days, 7)
        self.assertEqual(self.dataset.key_columns, ["id", "pesel"])

    def test_admin_saves_settings(self) -> None:
        self.client.force_login(self.admin)

        self.assertRedirects(self.post(sla="30"), self.card_url)
        self.dataset.refresh_from_db()
        self.assertEqual(self.dataset.refresh_sla_days, 30)

    def test_empty_sla_is_stored_as_null(self) -> None:
        Dataset.objects.filter(pk=self.dataset.pk).update(refresh_sla_days=14)

        self.post(sla="")

        self.dataset.refresh_from_db()
        self.assertIsNone(self.dataset.refresh_sla_days)

    def test_empty_key_means_whole_row(self) -> None:
        Dataset.objects.filter(pk=self.dataset.pk).update(key_columns=["id"])

        self.post(sla="7", keys=[])

        self.dataset.refresh_from_db()
        self.assertEqual(self.dataset.key_columns, [])

    def test_key_columns_are_stored_in_file_order_without_duplicates(self) -> None:
        self.post(keys=["data_wniosku", "id", "data_wniosku"])

        self.dataset.refresh_from_db()
        self.assertEqual(self.dataset.key_columns, ["id", "data_wniosku"])

    def test_post_without_any_field_clears_settings(self) -> None:
        # Puste pole liczbowe i brak zaznaczonych kolumn: przeglądarka może nie wysłać żadnego pola.
        Dataset.objects.filter(pk=self.dataset.pk).update(refresh_sla_days=14, key_columns=["id"])

        response = self.client.post(self.url, {})

        self.assertRedirects(response, self.card_url)
        self.dataset.refresh_from_db()
        self.assertIsNone(self.dataset.refresh_sla_days)
        self.assertEqual(self.dataset.key_columns, [])

    def test_new_dataset_has_no_sla_and_whole_row_key(self) -> None:
        dataset = Dataset.objects.create(name="Nowy")

        self.assertIsNone(dataset.refresh_sla_days)
        self.assertEqual(dataset.key_columns, [])

    # --- błędne dane ---

    def test_invalid_sla_is_rejected(self) -> None:
        for value in ("0", "-3", "abc", "1.5", "3651"):
            with self.subTest(sla=value):
                response = self.post(sla=value)

                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["form"].errors["refresh_sla_days"])
                self.dataset.refresh_from_db()
                self.assertIsNone(self.dataset.refresh_sla_days)
        self.assertFalse(self.settings_logs().exists())

    def test_sla_limits_are_accepted(self) -> None:
        for value in (1, 3650):
            with self.subTest(sla=value):
                self.post(sla=str(value))
                self.dataset.refresh_from_db()
                self.assertEqual(self.dataset.refresh_sla_days, value)

    def test_unknown_column_is_rejected(self) -> None:
        response = self.post(sla="7", keys=["id", "nie_ma_takiej"])

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "Kolumna nie_ma_takiej nie istnieje w najnowszej wersji zbioru.",
            response.context["form"].errors["key_columns"],
        )
        self.dataset.refresh_from_db()
        self.assertEqual(self.dataset.key_columns, [])
        self.assertIsNone(self.dataset.refresh_sla_days)

    def test_column_from_older_version_is_rejected(self) -> None:
        response = self.post(keys=["stara_kolumna"])

        self.assertEqual(response.status_code, 200)
        self.assertIn("key_columns", response.context["form"].errors)

    def test_database_rejects_sla_out_of_range(self) -> None:
        for value in (0, 3651):
            with self.subTest(sla=value), self.assertRaises(IntegrityError), transaction.atomic():
                Dataset.objects.filter(pk=self.dataset.pk).update(refresh_sla_days=value)

    def test_service_validates_sla(self) -> None:
        with self.assertRaises(ValidationError):
            update_evaluation_settings(self.dataset, refresh_sla_days=0, key_columns=None, by=self.steward)

    # --- kolumny do wyboru ---

    def test_key_choices_come_from_latest_processed_version(self) -> None:
        DatasetVersion.objects.create(
            dataset=self.dataset, version_no=3, file_path="v3.csv", uploaded_by=self.owner
        )

        response = self.client.get(self.url)

        form = response.context["form"]
        self.assertEqual(response.context["version"], self.v2)
        self.assertEqual(
            [value for value, _ in form.fields["key_columns"].choices], ["id", "pesel", "data_wniosku"]
        )

    def test_without_processed_version_only_sla_is_editable(self) -> None:
        dataset = Dataset.objects.create(name="Bez wersji", key_columns=["id"])
        DatasetAssignment.objects.create(
            dataset=dataset, user=self.steward, role="STEWARD", assigned_by=self.admin
        )
        url = reverse("catalog:dataset_evaluation_settings", args=[dataset.pk])

        response = self.client.get(url)
        self.assertNotIn("key_columns", response.context["form"].fields)
        self.assertContains(response, "po przetworzeniu pierwszej wersji")

        self.client.post(url, {"refresh_sla_days": "5"})
        dataset.refresh_from_db()
        self.assertEqual(dataset.refresh_sla_days, 5)
        self.assertEqual(dataset.key_columns, ["id"])

    def test_warns_about_saved_key_missing_in_latest_version(self) -> None:
        Dataset.objects.filter(pk=self.dataset.pk).update(key_columns=["stara_kolumna", "id"])

        response = self.client.get(self.url)

        self.assertEqual(response.context["missing_key_columns"], ["stara_kolumna"])
        self.assertContains(response, "nie występują w najnowszej wersji")

    def test_form_shows_saved_values(self) -> None:
        Dataset.objects.filter(pk=self.dataset.pk).update(refresh_sla_days=10, key_columns=["pesel"])

        response = self.client.get(self.url)

        self.assertContains(response, 'value="10"')
        self.assertContains(
            response,
            '<input type="checkbox" name="key_columns" value="pesel" '
            'class="form-check-input" id="id_key_columns_1" checked>',
            html=True,
        )

    # --- audit log ---

    def test_change_is_logged_with_before_and_after(self) -> None:
        self.post(sla="7", keys=["id"])

        log = self.settings_logs().get()
        id_column = self.v2.columns.get(name="id")
        self.assertEqual(log.actor, self.steward)
        self.assertEqual(log.object_type, "dataset")
        self.assertEqual(log.object_id, str(self.dataset.pk))
        self.assertEqual(
            log.before, {"refresh_sla_days": None, "key_columns_version_id": self.v2.pk, "key_column_ids": []}
        )
        self.assertEqual(
            log.after,
            {"refresh_sla_days": 7, "key_columns_version_id": self.v2.pk, "key_column_ids": [id_column.pk]},
        )

    def test_audit_log_has_no_column_names(self) -> None:
        # Nagłówki wyglądające jak dane osobowe (np. plik bez nagłówka) nie mogą zablokować zapisu.
        for name in ("jan.kowalski@example.com", "44051401458"):
            DatasetColumn.objects.create(version=self.v2, name=name, dtype=DTYPE_STRING)

        response = self.post(sla="7", keys=["jan.kowalski@example.com", "44051401458"])

        self.assertRedirects(response, self.card_url)
        self.dataset.refresh_from_db()
        self.assertEqual(self.dataset.key_columns, ["jan.kowalski@example.com", "44051401458"])
        log = self.settings_logs().get()
        self.assertNotIn("kowalski", str(log.after))
        self.assertNotIn("44051401458", str(log.after))
        self.assertEqual(len(log.after["key_column_ids"]), 2)

    def test_only_sla_change_works_with_personal_looking_key(self) -> None:
        DatasetColumn.objects.create(version=self.v2, name="anna.nowak@example.com", dtype=DTYPE_STRING)
        Dataset.objects.filter(pk=self.dataset.pk).update(key_columns=["anna.nowak@example.com"])

        self.assertRedirects(self.post(sla="30", keys=["anna.nowak@example.com"]), self.card_url)
        self.dataset.refresh_from_db()
        self.assertEqual(self.dataset.refresh_sla_days, 30)

    def test_key_column_missing_in_version_is_logged_as_none(self) -> None:
        Dataset.objects.filter(pk=self.dataset.pk).update(key_columns=["stara_kolumna"])

        self.post(sla="7", keys=["id"])

        self.assertEqual(self.settings_logs().get().before["key_column_ids"], [None])

    def test_saving_unchanged_settings_is_not_logged(self) -> None:
        self.post(sla="7", keys=["id"])

        response = self.post(sla="7", keys=["id"])

        self.assertEqual(self.settings_logs().count(), 1)
        self.assertContains(self.client.get(response.url), "Ustawienia oceny się nie zmieniły.")

    # --- uprawnienia ---

    def test_other_users_get_403_and_access_denied_entry(self) -> None:
        for user in (self.owner, self.engineer, self.other_steward):
            for method in ("get", "post"):
                with self.subTest(user=user.username, method=method):
                    self.client.force_login(user)
                    before = AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count()

                    response = getattr(self.client, method)(self.url, {"refresh_sla_days": "7"})

                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(
                        AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count(), before + 1
                    )
        self.dataset.refresh_from_db()
        self.assertIsNone(self.dataset.refresh_sla_days)
        self.assertFalse(self.settings_logs().exists())

    def test_unknown_dataset_returns_404(self) -> None:
        url = reverse("catalog:dataset_evaluation_settings", args=["3f1c2f0e-6c9a-4a49-9d3e-1b2f4c5d6e7f"])

        self.assertEqual(self.client.get(url).status_code, 404)

    def test_anonymous_user_is_redirected_to_login(self) -> None:
        self.client.logout()

        response = self.client.get(self.url)

        self.assertRedirects(response, f"{reverse('login')}?next={self.url}", fetch_redirect_response=False)

    # --- karta zbioru ---

    def test_card_shows_settings(self) -> None:
        Dataset.objects.filter(pk=self.dataset.pk).update(refresh_sla_days=7, key_columns=["id", "pesel"])

        response = self.client.get(self.card_url)

        self.assertContains(response, "7 dni")
        self.assertContains(response, "id, pesel")

    def test_card_shows_one_day_in_singular(self) -> None:
        Dataset.objects.filter(pk=self.dataset.pk).update(refresh_sla_days=1)

        self.assertContains(self.client.get(self.card_url), "1 dzień")

    def test_card_shows_defaults(self) -> None:
        response = self.client.get(self.card_url)

        self.assertContains(response, "aktualność nie będzie oceniana")
        self.assertContains(response, "cały wiersz")

    def test_card_link_only_for_steward_and_admin(self) -> None:
        for user, visible in (
            (self.steward, True),
            (self.admin, True),
            (self.owner, False),
            (self.engineer, False),
            (self.other_steward, False),
        ):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(self.card_url)
                if visible:
                    self.assertContains(response, self.url)
                else:
                    self.assertNotContains(response, self.url)


class UniquenessKeyTests(TestCase):
    """Klucz, którego używa ocena unikalności (IAP-88, dla IAP-87)."""

    columns = ("id", "pesel", "dochod")

    def test_empty_key_means_whole_row(self) -> None:
        dataset = Dataset(name="Zbiór", key_columns=[])

        self.assertEqual(uniqueness_key(dataset, self.columns), ["id", "pesel", "dochod"])

    def test_saved_key_is_used(self) -> None:
        dataset = Dataset(name="Zbiór", key_columns=["id", "pesel"])

        self.assertEqual(uniqueness_key(dataset, self.columns), ["id", "pesel"])

    def test_key_column_missing_in_version_means_not_assessed(self) -> None:
        dataset = Dataset(name="Zbiór", key_columns=["id", "nr_klienta"])

        self.assertIsNone(uniqueness_key(dataset, self.columns))
