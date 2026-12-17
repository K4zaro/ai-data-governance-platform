"""IAP-14 / FR-2.2: definiowanie reguł jakości (lista, usuwanie, uprawnienia, audit log)."""
from __future__ import annotations

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog
from apps.catalog.assignments import CatalogRuleError
from apps.catalog.models import Dataset, DatasetAssignment, DatasetColumn, DatasetVersion

from .models import QualityRule
from .rules import create_rule, delete_rule, describe_params

User = get_user_model()
Status = DatasetVersion.ProcessingStatus


def make_user(username, *roles):
    user = User.objects.create_user(username=username, password="haslo-testowe-123")
    for role in roles:
        user.groups.add(Group.objects.get(name=role.value))
    return user


class RulesTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin_iap14", Role.ADMIN)
        cls.steward = make_user("steward_iap14", Role.DATA_STEWARD)
        cls.other_steward = make_user("steward2_iap14", Role.DATA_STEWARD)
        cls.owner = make_user("owner_iap14", Role.DATA_OWNER)
        cls.engineer = make_user("engineer_iap14", Role.AI_ENGINEER)

    def setUp(self):
        self.dataset = Dataset.objects.create(name="Klienci", status=Dataset.Status.ACTIVE)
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
        self.columns = {
            name: DatasetColumn.objects.create(version=self.version, name=name, dtype=dtype)
            for name, dtype in [
                ("wiek", "integer"),
                ("kraj", "string"),
                ("data_od", "datetime"),
                ("data_do", "datetime"),
            ]
        }

    def _rule(self, kind=QualityRule.Kind.RANGE, columns=("wiek",), params=None):
        return create_rule(
            self.dataset,
            kind=kind,
            columns=list(columns),
            params=params if params is not None else {"min": 0, "max": 120},
            by=self.steward,
        )

    def rule_logs(self, action):
        return AuditLog.objects.filter(action=action, object_type="quality_rule")


class CreateDeleteRuleTests(RulesTestBase):
    def test_dimension_follows_kind(self):
        cases = [
            (QualityRule.Kind.RANGE, ["wiek"], QualityRule.Dimension.ACCURACY),
            (QualityRule.Kind.REGEX, ["kraj"], QualityRule.Dimension.ACCURACY),
            (QualityRule.Kind.ALLOWED_VALUES, ["kraj"], QualityRule.Dimension.ACCURACY),
            (QualityRule.Kind.CROSS_COLUMN, ["data_do", "data_od"], QualityRule.Dimension.CONSISTENCY),
        ]
        for kind, columns, dimension in cases:
            with self.subTest(kind=kind):
                self.assertEqual(self._rule(kind, columns, {}).dimension, dimension)

    def test_create_logs_id_kind_and_column_ids_without_names_or_params(self):
        rule = self._rule(
            QualityRule.Kind.ALLOWED_VALUES,
            ["kraj"],
            {"values": ["PL", "DE"], "ignore_case": False},
        )

        log = self.rule_logs(AuditAction.QUALITY_RULE_CREATED).get(object_id=str(rule.pk))
        self.assertEqual(
            log.after,
            {
                "id": rule.pk,
                "dataset_id": str(self.dataset.pk),
                "dimension": "ACCURACY",
                "kind": "ALLOWED_VALUES",
                "columns_version_id": self.version.pk,
                "column_ids": [self.columns["kraj"].pk],
            },
        )
        self.assertEqual(log.actor, self.steward)
        self.assertNotIn("PL", str(log.after))
        self.assertNotIn("kraj", str(log.after))

    def test_column_name_looking_like_personal_data_does_not_break_audit_log(self):
        # Plik bez nagłówka: nazwy kolumn to wartości z pierwszego wiersza.
        for name in ("jan.kowalski@example.com", "44051401458"):
            DatasetColumn.objects.create(version=self.version, name=name, dtype="string")
        rule = self._rule(
            QualityRule.Kind.CROSS_COLUMN,
            ["jan.kowalski@example.com", "44051401458"],
            {"operator": "!=", "compare_as": "text"},
        )

        log = self.rule_logs(AuditAction.QUALITY_RULE_CREATED).get(object_id=str(rule.pk))
        self.assertEqual(len(log.after["column_ids"]), 2)
        self.assertNotIn(None, log.after["column_ids"])

    def test_column_missing_from_latest_version_has_id_none(self):
        rule = self._rule(QualityRule.Kind.REGEX, ["usunieta"], {"pattern": "x"})

        log = self.rule_logs(AuditAction.QUALITY_RULE_CREATED).get(object_id=str(rule.pk))
        self.assertEqual(log.after["column_ids"], [None])

    def test_archived_dataset_rejects_new_rules(self):
        self.dataset.status = Dataset.Status.ARCHIVED
        self.dataset.save(update_fields=["status"])

        with self.assertRaisesMessage(CatalogRuleError, "zarchiwizowany"):
            self._rule()
        self.assertFalse(QualityRule.objects.exists())
        self.assertFalse(self.rule_logs(AuditAction.QUALITY_RULE_CREATED).exists())

    def test_delete_logs_state_before(self):
        rule = self._rule()
        rule_id = rule.pk

        delete_rule(rule, by=self.admin)

        self.assertFalse(QualityRule.objects.filter(pk=rule_id).exists())
        log = self.rule_logs(AuditAction.QUALITY_RULE_DELETED).get(object_id=str(rule_id))
        self.assertEqual(log.before["kind"], "RANGE")
        self.assertEqual(log.before["column_ids"], [self.columns["wiek"].pk])
        self.assertIsNone(log.after)
        self.assertEqual(log.actor, self.admin)


class DescribeParamsTests(RulesTestBase):
    def test_descriptions(self):
        cases = [
            (QualityRule.Kind.RANGE, ["wiek"], {"min": 0, "max": 120}, "od 0 do 120"),
            (QualityRule.Kind.RANGE, ["wiek"], {"min": 18, "max": None}, "co najmniej 18"),
            (QualityRule.Kind.RANGE, ["wiek"], {"min": None, "max": 99}, "co najwyżej 99"),
            (QualityRule.Kind.REGEX, ["kraj"], {"pattern": "^[A-Z]{2}$"}, "wzorzec ^[A-Z]{2}$"),
            (
                QualityRule.Kind.ALLOWED_VALUES,
                ["kraj"],
                {"values": ["PL", "DE"], "ignore_case": True},
                "jedna z: PL, DE (bez rozróżniania wielkości liter)",
            ),
            (
                QualityRule.Kind.CROSS_COLUMN,
                ["data_do", "data_od"],
                {"operator": ">=", "compare_as": "date"},
                "data_do ≥ data_od jako daty",
            ),
        ]
        for kind, columns, params, expected in cases:
            with self.subTest(expected=expected):
                rule = QualityRule(dataset=self.dataset, kind=kind, columns=columns, params=params)
                self.assertEqual(describe_params(rule), expected)


class RulesListViewTests(RulesTestBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("quality:dataset_rules", args=[self.dataset.pk])

    def test_requires_login(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)

    def test_every_logged_in_user_sees_rules_but_only_managers_see_delete(self):
        rule = self._rule()
        delete_url = reverse("quality:rule_delete", args=[self.dataset.pk, rule.pk])
        for user, can_manage in [
            (self.admin, True),
            (self.steward, True),
            (self.other_steward, False),
            (self.owner, False),
            (self.engineer, False),
        ]:
            with self.subTest(user=user.username):
                self.client.force_login(user)

                response = self.client.get(self.url)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "od 0 do 120")
                self.assertEqual(delete_url in response.content.decode(), can_manage)

    def test_rule_column_missing_from_latest_version_is_marked(self):
        self._rule(QualityRule.Kind.REGEX, ["usunieta"], {"pattern": "x"})
        self.client.force_login(self.engineer)

        response = self.client.get(self.url)

        self.assertContains(response, "Brak w wersji 1: usunieta")

    def test_empty_list_message(self):
        self.client.force_login(self.engineer)

        response = self.client.get(self.url)

        self.assertContains(response, "nie ma jeszcze reguł jakości")

    def test_dataset_detail_links_to_rules(self):
        self.client.force_login(self.engineer)

        response = self.client.get(reverse("catalog:dataset_detail", args=[self.dataset.pk]))

        self.assertContains(response, self.url)


class RuleDeleteViewTests(RulesTestBase):
    def setUp(self):
        super().setUp()
        self.rule = self._rule()
        self.url = reverse("quality:rule_delete", args=[self.dataset.pk, self.rule.pk])

    def test_steward_and_admin_can_delete(self):
        for user in (self.steward, self.admin):
            with self.subTest(user=user.username):
                rule = self._rule()
                self.client.force_login(user)

                response = self.client.post(
                    reverse("quality:rule_delete", args=[self.dataset.pk, rule.pk])
                )

                self.assertRedirects(response, reverse("quality:dataset_rules", args=[self.dataset.pk]))
                self.assertFalse(QualityRule.objects.filter(pk=rule.pk).exists())

    def test_others_get_403_with_access_denied_log_and_rule_stays(self):
        for user in (self.other_steward, self.owner, self.engineer):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                before = AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count()

                response = self.client.post(self.url)

                self.assertEqual(response.status_code, 403)
                self.assertEqual(
                    AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count(), before + 1
                )
        self.assertTrue(QualityRule.objects.filter(pk=self.rule.pk).exists())
        self.assertFalse(self.rule_logs(AuditAction.QUALITY_RULE_DELETED).exists())

    def test_get_is_not_allowed(self):
        self.client.force_login(self.steward)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 405)
        self.assertTrue(QualityRule.objects.filter(pk=self.rule.pk).exists())

    def test_rule_of_another_dataset_returns_404(self):
        other = Dataset.objects.create(name="Inny")
        url = reverse("quality:rule_delete", args=[other.pk, self.rule.pk])
        self.client.force_login(self.admin)

        response = self.client.post(url)

        self.assertEqual(response.status_code, 404)
        self.assertTrue(QualityRule.objects.filter(pk=self.rule.pk).exists())

    def test_archived_dataset_still_allows_delete(self):
        self.dataset.status = Dataset.Status.ARCHIVED
        self.dataset.save(update_fields=["status"])
        self.client.force_login(self.steward)

        self.client.post(self.url)

        self.assertFalse(QualityRule.objects.filter(pk=self.rule.pk).exists())


class RuleAddViewTests(RulesTestBase):
    def url(self, kind):
        return reverse("quality:rule_add", args=[self.dataset.pk, kind])

    def post(self, kind, data, user=None):
        self.client.force_login(user or self.steward)
        return self.client.post(self.url(kind), data)

    def test_range_rule(self):
        response = self.post("zakres", {"column": "wiek", "min_value": "0", "max_value": "120,5"})

        self.assertRedirects(response, reverse("quality:dataset_rules", args=[self.dataset.pk]))
        rule = QualityRule.objects.get()
        self.assertEqual(
            (rule.kind, rule.dimension, rule.columns, rule.params),
            ("RANGE", "ACCURACY", ["wiek"], {"min": 0, "max": 120.5}),
        )
        self.assertEqual(rule.created_by, self.steward)

    def test_range_rule_with_one_bound(self):
        self.post("zakres", {"column": "wiek", "min_value": "18"})

        self.assertEqual(QualityRule.objects.get().params, {"min": 18, "max": None})

    def test_regex_rule(self):
        self.post("format", {"column": "kraj", "pattern": "^[A-Z]{2}$"})

        rule = QualityRule.objects.get()
        self.assertEqual((rule.kind, rule.params), ("REGEX", {"pattern": "^[A-Z]{2}$"}))

    def test_allowed_values_rule(self):
        self.post("slownik", {"column": "kraj", "values": " PL \n\nDE\nCZ\n", "ignore_case": "on"})

        rule = QualityRule.objects.get()
        self.assertEqual(rule.kind, "ALLOWED_VALUES")
        self.assertEqual(rule.params, {"values": ["PL", "DE", "CZ"], "ignore_case": True})

    def test_allowed_values_case_sensitive_by_default(self):
        self.post("slownik", {"column": "kraj", "values": "PL\npl"})

        self.assertEqual(
            QualityRule.objects.get().params, {"values": ["PL", "pl"], "ignore_case": False}
        )

    def test_admin_can_add(self):
        self.post("format", {"column": "kraj", "pattern": "x"}, user=self.admin)

        self.assertEqual(QualityRule.objects.get().created_by, self.admin)

    def test_creation_is_logged(self):
        self.post("zakres", {"column": "wiek", "max_value": "99"})

        rule = QualityRule.objects.get()
        log = self.rule_logs(AuditAction.QUALITY_RULE_CREATED).get(object_id=str(rule.pk))
        self.assertEqual(log.after["kind"], "RANGE")
        self.assertEqual(log.after["column_ids"], [self.columns["wiek"].pk])

    def test_invalid_params_show_polish_messages(self):
        cases = [
            ("zakres", {"column": "wiek", "min_value": "10", "max_value": "5"},
             "Minimum nie może być większe od maksimum."),
            ("zakres", {"column": "wiek"}, "Podaj minimum, maksimum albo obie granice."),
            ("zakres", {"column": "wiek", "min_value": "abc"}, "Minimum musi być liczbą."),
            ("zakres", {"column": "kraj", "min_value": "1"},
             "Kolumny kraj nie ma w najnowszej przetworzonej wersji zbioru."),
            ("format", {"column": "kraj", "pattern": "[A-Z"},
             "Wzorzec nie jest poprawnym wyrażeniem regularnym (znak 1)."),
            ("format", {"column": "kraj", "pattern": "   "}, "Podaj wzorzec."),
            ("format", {"column": "kraj", "pattern": "a" * 201},
             "Wzorzec może mieć najwyżej 200 znaków."),
            ("slownik", {"column": "kraj", "values": " \n \n"},
             "Podaj co najmniej jedną dozwoloną wartość."),
            ("slownik", {"column": "kraj", "values": "PL\nDE\nPL"}, "Wartości powtarzają się: PL."),
            ("slownik", {"column": "kraj", "values": "PL\npl", "ignore_case": "on"},
             "Wartości powtarzają się: pl."),
            ("slownik", {"column": "kraj", "values": "\n".join(str(i) for i in range(101))},
             "Podaj najwyżej 100 wartości."),
            ("slownik", {"column": "usunieta", "values": "PL"},
             "Kolumny usunieta nie ma w najnowszej przetworzonej wersji zbioru."),
            ("format", {"pattern": "x"}, "Wybierz kolumnę."),
        ]
        self.client.force_login(self.steward)
        for kind, data, message in cases:
            with self.subTest(message=message):
                response = self.client.post(self.url(kind), data)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, message)
        self.assertFalse(QualityRule.objects.exists())
        self.assertFalse(self.rule_logs(AuditAction.QUALITY_RULE_CREATED).exists())

    def test_range_bounds_are_limited_to_18_digits_and_6_decimal_places(self):
        # 1e999 zapisane bez limitu wywala float() przy wykonywaniu reguły (IAP-90).
        cases = [
            ({"min_value": "1e999"}, "Minimum może mieć najwyżej 18 cyfr."),
            ({"max_value": "-1E999"}, "Maksimum może mieć najwyżej 18 cyfr."),
            ({"min_value": "1234567890123"},
             "Minimum może mieć najwyżej 12 cyfr przed przecinkiem."),
            ({"min_value": "0,1234567"}, "Minimum może mieć najwyżej 6 cyfr po przecinku."),
            ({"max_value": "inf"}, "Maksimum musi być liczbą."),
            ({"min_value": "NaN"}, "Minimum musi być liczbą."),
        ]
        self.client.force_login(self.steward)
        for data, message in cases:
            with self.subTest(data=data):
                response = self.client.post(self.url("zakres"), {"column": "wiek", **data})

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, message)
        self.assertFalse(QualityRule.objects.exists())

    def test_range_bounds_at_the_limit_are_saved_and_convert_to_float(self):
        self.post(
            "zakres",
            {"column": "wiek", "min_value": "-999999999999,999999", "max_value": "999999999999"},
        )

        params = QualityRule.objects.get().params
        self.assertEqual(params, {"min": -999999999999.999999, "max": 999999999999})
        self.assertEqual(float(params["max"]), 999999999999.0)

    def test_range_offers_only_numeric_columns(self):
        self.client.force_login(self.steward)

        response = self.client.get(self.url("zakres"))

        self.assertContains(response, 'value="wiek"')
        self.assertNotContains(response, 'value="kraj"')

    def test_columns_come_from_latest_processed_version(self):
        newer_failed = DatasetVersion.objects.create(
            dataset=self.dataset, version_no=2, file_path="y.csv", uploaded_by=self.owner,
            processing_status=Status.FAILED,
        )
        DatasetColumn.objects.create(version=newer_failed, name="z_nieudanej", dtype="string")
        self.client.force_login(self.steward)

        response = self.client.get(self.url("format"))

        self.assertContains(response, 'value="kraj"')
        self.assertNotContains(response, "z_nieudanej")
        self.assertContains(response, "wersji 1")

    def test_without_processed_version_there_is_no_form(self):
        self.version.processing_status = Status.RUNNING
        self.version.save(update_fields=["processing_status"])
        self.client.force_login(self.steward)

        response = self.client.post(self.url("format"), {"column": "kraj", "pattern": "x"})

        self.assertContains(response, "nie ma jeszcze przetworzonej wersji")
        self.assertNotContains(response, "<form method=\"post\" class=\"col-lg-8\"")
        self.assertFalse(QualityRule.objects.exists())

    def test_others_get_403_with_access_denied_log(self):
        for user in (self.other_steward, self.owner, self.engineer):
            for method in ("get", "post"):
                with self.subTest(user=user.username, method=method):
                    self.client.force_login(user)
                    before = AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count()

                    response = getattr(self.client, method)(
                        self.url("format"), {"column": "kraj", "pattern": "x"}
                    )

                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(
                        AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count(),
                        before + 1,
                    )
        self.assertFalse(QualityRule.objects.exists())

    def test_archived_dataset_redirects_with_message(self):
        self.dataset.status = Dataset.Status.ARCHIVED
        self.dataset.save(update_fields=["status"])

        response = self.post("format", {"column": "kraj", "pattern": "x"})

        self.assertRedirects(response, reverse("quality:dataset_rules", args=[self.dataset.pk]))
        self.assertFalse(QualityRule.objects.exists())

    def test_unknown_kind_returns_404(self):
        self.client.force_login(self.steward)

        self.assertEqual(self.client.get(self.url("nieznany")).status_code, 404)

    def test_rules_list_shows_add_buttons_only_to_managers(self):
        list_url = reverse("quality:dataset_rules", args=[self.dataset.pk])
        for user, visible in [(self.steward, True), (self.engineer, False)]:
            with self.subTest(user=user.username):
                self.client.force_login(user)

                response = self.client.get(list_url)

                self.assertEqual(self.url("slownik") in response.content.decode(), visible)


class CrossColumnRuleTests(RulesTestBase):
    def setUp(self):
        super().setUp()
        DatasetColumn.objects.create(version=self.version, name="dochod", dtype="float")
        self.url = reverse("quality:rule_add", args=[self.dataset.pk, "relacja"])
        self.client.force_login(self.steward)

    def test_cross_column_rule(self):
        response = self.client.post(
            self.url,
            {"column": "data_do", "operator": ">=", "right_column": "data_od", "compare_as": "date"},
        )

        self.assertRedirects(response, reverse("quality:dataset_rules", args=[self.dataset.pk]))
        rule = QualityRule.objects.get()
        self.assertEqual(
            (rule.kind, rule.dimension, rule.columns, rule.params),
            (
                "CROSS_COLUMN",
                "CONSISTENCY",
                ["data_do", "data_od"],
                {"operator": ">=", "compare_as": "date"},
            ),
        )

    def test_every_operator_and_text_comparison(self):
        for operator in ("<", "<=", "=", "!=", ">=", ">"):
            with self.subTest(operator=operator):
                self.client.post(
                    self.url,
                    {"column": "kraj", "operator": operator, "right_column": "wiek",
                     "compare_as": "text"},
                )
        self.assertEqual(
            sorted(QualityRule.objects.values_list("params__operator", flat=True)),
            sorted(["<", "<=", "=", "!=", ">=", ">"]),
        )

    def test_number_comparison(self):
        self.client.post(
            self.url,
            {"column": "dochod", "operator": ">", "right_column": "wiek", "compare_as": "number"},
        )

        self.assertEqual(QualityRule.objects.get().columns, ["dochod", "wiek"])

    def test_invalid_params_show_polish_messages(self):
        cases = [
            ({"column": "wiek", "operator": "<", "right_column": "wiek", "compare_as": "number"},
             "Wybierz dwie różne kolumny."),
            ({"column": "kraj", "operator": "<", "right_column": "wiek", "compare_as": "number"},
             "Kolumna kraj nie jest liczbowa."),
            ({"column": "kraj", "operator": "<", "right_column": "wiek", "compare_as": "date"},
             "Kolumny kraj, wiek nie zawierają dat."),
            ({"column": "wiek", "operator": "~", "right_column": "dochod", "compare_as": "number"},
             "Wybierz warunek z listy."),
            ({"column": "wiek", "operator": "<", "right_column": "dochod", "compare_as": "regex"},
             "Wybierz sposób porównania z listy."),
            ({"column": "wiek", "operator": "<", "right_column": "usunieta", "compare_as": "number"},
             "Kolumny usunieta nie ma w najnowszej przetworzonej wersji zbioru."),
            ({"column": "wiek", "operator": "<", "compare_as": "number"}, "Wybierz kolumnę."),
        ]
        for data, message in cases:
            with self.subTest(message=message):
                response = self.client.post(self.url, data)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, message)
        self.assertFalse(QualityRule.objects.exists())

    def test_version_with_single_column_has_no_form(self):
        version = DatasetVersion.objects.create(
            dataset=self.dataset, version_no=2, file_path="y.csv", uploaded_by=self.owner,
            processing_status=Status.DONE,
        )
        DatasetColumn.objects.create(version=version, name="jedyna", dtype="string")

        response = self.client.get(self.url)

        self.assertContains(response, "nie ma kolumn, dla których można dodać taką regułę")

    def test_rule_is_listed_with_description(self):
        self.client.post(
            self.url,
            {"column": "data_do", "operator": ">=", "right_column": "data_od", "compare_as": "date"},
        )

        response = self.client.get(reverse("quality:dataset_rules", args=[self.dataset.pk]))

        self.assertContains(response, "data_do ≥ data_od jako daty")
        self.assertContains(response, "Spójność")
