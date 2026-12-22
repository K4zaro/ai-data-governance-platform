from __future__ import annotations

import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.views import redirect_to_login
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.catalog.models import Dataset, DatasetVersion
from apps.catalog.storage import save_dataset_file
from apps.catalog.tasks import profile_dataset_version
from apps.quality.models import QualityAssessment, QualitySettings
from apps.quality.tasks import assess_dataset_version

User = get_user_model()
Status = QualityAssessment.Status
POLLING = 'hx-trigger="every 3s"'

FULL_DETAILS = {
    "row_count": 200,
    "columns": {
        "id": {"completeness": 100.0, "missing": 0, "violations": 0},
        "dochod": {"completeness": 88.0, "missing": 24},
        "wiek": {"completeness": 99.0, "missing": 2, "violations": 7},
        "miasto": {"completeness": 100.0, "missing": 0},
    },
    "uniqueness": {"key_columns": ["id"], "duplicates": 3},
    "timeliness": {"sla_days": 7, "age_days": 9.5},
    "warnings": [],
}


class DashboardTestCase(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username="ai_engineer_dash", password="StrongPassword123!")
        cls.user.groups.add(Group.objects.get(name=Role.AI_ENGINEER.value))
        cls.owner = User.objects.create_user(username="owner_dash", password="StrongPassword123!")

    def setUp(self) -> None:
        self.dataset = Dataset.objects.create(name="Wnioski kredytowe")
        self.version = DatasetVersion.objects.create(
            dataset=self.dataset,
            version_no=1,
            file_path="v1.csv",
            uploaded_by=self.owner,
            processing_status=DatasetVersion.ProcessingStatus.DONE,
        )
        self.url = reverse("quality:dataset_dashboard", args=[self.dataset.pk])
        self.panel_url = reverse("quality:dashboard_panel", args=[self.dataset.pk])
        self.client.force_login(self.user)

    def assess(self, version=None, **fields) -> QualityAssessment:
        defaults = {"status": Status.DONE, "evaluated_at": timezone.now()}
        defaults.update(fields)
        return QualityAssessment.objects.create(version=version or self.version, **defaults)

    def full_assessment(self, **fields) -> QualityAssessment:
        values = {
            "completeness": 96.5,
            "uniqueness": 98.5,
            "accuracy": 99.0,
            "consistency": 97.0,
            "timeliness": 60.0,
            "dqs": 90.2,
            "column_details": FULL_DETAILS,
        }
        values.update(fields)
        return self.assess(**values)

    def panel(self, **params):
        return self.client.get(self.panel_url, params, headers={"HX-Request": "true"})


class DashboardResultTests(DashboardTestCase):
    """Wynik pełny i częściowy, progi, tabela problemów (IAP-115, IAP-116)."""

    def test_full_result_shows_five_dimensions_dqs_and_date(self) -> None:
        assessment = self.full_assessment()

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual([card.key for card in response.context["cards"]], [
            "completeness", "uniqueness", "accuracy", "consistency", "timeliness",
        ])
        for label in ("Kompletność", "Unikalność", "Poprawność", "Spójność", "Aktualność"):
            self.assertContains(response, label)
        self.assertContains(response, "90,2%")
        self.assertContains(response, timezone.localtime(assessment.evaluated_at).strftime("%d.%m.%Y %H:%M"))
        self.assertNotContains(response, "nieoceniony")

    def test_partial_result_shows_unassessed_instead_of_zero(self) -> None:
        self.full_assessment(accuracy=None, consistency=None, timeliness=None, dqs=97.5)

        response = self.client.get(self.url)

        cards = {card.key: card for card in response.context["cards"]}
        for key in ("accuracy", "consistency", "timeliness"):
            with self.subTest(dimension=key):
                self.assertFalse(cards[key].assessed)
                self.assertTrue(cards[key].reason)
        self.assertContains(response, "nieoceniony", count=3)
        self.assertContains(response, "Zbiór nie ma reguł poprawności")
        self.assertContains(response, "Zbiór nie ma reguł spójności")
        self.assertContains(response, "Zbiór nie ma ustawionego SLA odświeżania")
        self.assertNotContains(response, "0,0%")

    def test_missing_key_columns_explain_unassessed_uniqueness(self) -> None:
        details = {**FULL_DETAILS, "warnings": [{
            "code": "KEY_COLUMNS_MISSING",
            "columns": ["nr_klienta"],
            "message": "Kolumn klucza nie ma w tej wersji, więc unikalność nie została oceniona.",
        }]}
        self.full_assessment(uniqueness=None, column_details=details)

        response = self.client.get(self.url)

        self.assertContains(response, "Kolumn klucza nie ma w tej wersji")

    def test_skipped_rules_are_not_described_as_missing_rules(self) -> None:
        # Format column_details z IAP-90: reguły były, ale wszystkie pominięto.
        details = {
            **FULL_DETAILS,
            "rules": {
                "accuracy": {"evaluated": 0, "skipped": 2, "failed_rows": 0, "items": []},
                "consistency": {"evaluated": 1, "skipped": 0, "failed_rows": 0, "items": []},
            },
            "warnings": [{
                "code": "RULE_COLUMN_MISSING",
                "rule_id": 7,
                "columns": ["nr_klienta"],
                "message": "Kolumny reguły nie ma w tej wersji, więc reguła została pominięta.",
            }],
        }
        self.full_assessment(accuracy=None, column_details=details)

        response = self.client.get(self.url)

        cards = {card.key: card for card in response.context["cards"]}
        self.assertIn("wszystkie reguły poprawności zostały pominięte", cards["accuracy"].reason)
        self.assertNotContains(response, "Zbiór nie ma reguł poprawności")
        self.assertContains(response, "Kolumny reguły nie ma w tej wersji")

    def test_no_assessed_dimension_shows_unassessed_dqs(self) -> None:
        self.assess(column_details={"row_count": 0, "columns": {}})

        response = self.client.get(self.url)

        self.assertContains(response, "Żaden wymiar nie został oceniony.")
        self.assertContains(response, "Plik nie ma wierszy")

    def test_scores_below_thresholds_are_highlighted_with_text(self) -> None:
        QualitySettings.objects.filter(pk=QualitySettings.SINGLETON_ID).update(
            dimension_threshold=95.0, dqs_threshold=80.0
        )
        self.full_assessment(completeness=90.0, dqs=75.0)

        response = self.client.get(self.url)

        cards = {card.key: card for card in response.context["cards"]}
        self.assertTrue(cards["completeness"].below_threshold)
        self.assertTrue(cards["timeliness"].below_threshold)
        self.assertFalse(cards["uniqueness"].below_threshold)
        self.assertTrue(response.context["dqs_below_threshold"])
        self.assertContains(response, "Ostrzeżenie: poniżej progu 95%", count=2)
        self.assertContains(response, "Alert: poniżej progu 80%")

    def test_scores_at_threshold_are_not_highlighted(self) -> None:
        self.full_assessment(completeness=95.0, uniqueness=95.0, accuracy=95.0, consistency=95.0,
                             timeliness=95.0, dqs=80.0)

        response = self.client.get(self.url)

        self.assertNotContains(response, "poniżej progu")
        self.assertContains(response, "Na poziomie progu 80% lub powyżej")

    def test_problems_table_lists_columns_with_problems_first(self) -> None:
        self.full_assessment()

        response = self.client.get(self.url)

        problems = response.context["column_problems"]
        self.assertEqual([p.name for p in problems], ["dochod", "wiek"])
        self.assertEqual((problems[0].missing, problems[0].violations), (24, None))
        self.assertEqual((problems[1].missing, problems[1].violations), (2, 7))
        self.assertEqual(response.context["columns_without_problems"], 2)
        self.assertContains(response, "brak reguł")
        self.assertContains(response, "Kolumny bez problemów: 2.")

    def test_dataset_level_problems(self) -> None:
        self.full_assessment()

        response = self.client.get(self.url)

        self.assertContains(response, "3 zduplikowanych wierszy")
        self.assertContains(response, "klucz: id")
        self.assertContains(response, "Wiek danych: 9,5 dni przy SLA 7 dni")
        self.assertContains(response, "dane nieaktualne")

    def test_skipped_rule_is_marked_in_problems_table(self) -> None:
        details = {
            **FULL_DETAILS,
            "columns": {
                **FULL_DETAILS["columns"],
                "email": {"completeness": 95.0, "missing": 10},
            },
            "warnings": [{
                "code": "RULE_TIMEOUT",
                "rule_id": 3,
                "columns": ["email"],
                "message": "Sprawdzenie formatu przekroczyło limit czasu, więc reguła została pominięta.",
            }],
        }
        self.full_assessment(column_details=details)

        response = self.client.get(self.url)

        problems = {p.name: p for p in response.context["column_problems"]}
        self.assertTrue(problems["email"].rule_skipped)
        self.assertFalse(problems["dochod"].rule_skipped)
        self.assertContains(response, "reguła pominięta", count=1)
        self.assertContains(response, "brak reguł", count=1)

    def test_clean_result_has_no_problem_rows(self) -> None:
        details = {
            "row_count": 10,
            "columns": {"id": {"completeness": 100.0, "missing": 0}},
            "uniqueness": {"key_columns": [], "duplicates": 0},
            "timeliness": {"sla_days": None, "age_days": 1.0},
            "warnings": [],
        }
        self.full_assessment(column_details=details)

        response = self.client.get(self.url)

        self.assertEqual(response.context["column_problems"], [])
        self.assertContains(response, "Żadna kolumna nie ma pustych komórek ani naruszeń reguł.")
        self.assertContains(response, "Brak duplikatów")
        self.assertContains(response, "klucz: cały wiersz")

    def test_shows_latest_assessment_of_selected_version(self) -> None:
        self.full_assessment(dqs=70.0)
        self.full_assessment(dqs=88.8)
        version2 = DatasetVersion.objects.create(
            dataset=self.dataset, version_no=2, file_path="v2.csv", uploaded_by=self.owner,
            processing_status=DatasetVersion.ProcessingStatus.DONE,
        )
        self.assess(version=version2, dqs=55.5)

        default = self.client.get(self.url)
        first = self.client.get(self.url, {"wersja": 1})

        self.assertEqual(default.context["selected"], version2)
        self.assertContains(default, "55,5%")
        self.assertContains(first, "88,8%")
        self.assertNotContains(first, "70,0%")

    def test_unknown_or_invalid_version_returns_404(self) -> None:
        for value in ("99", "abc"):
            with self.subTest(wersja=value):
                self.assertEqual(self.client.get(self.url, {"wersja": value}).status_code, 404)

    def test_unknown_dataset_returns_404(self) -> None:
        url = reverse("quality:dataset_dashboard", args=["3f1c2f0e-6c9a-4a49-9d3e-1b2f4c5d6e7f"])

        self.assertEqual(self.client.get(url).status_code, 404)


class DashboardStateTests(DashboardTestCase):
    """W toku, błąd, brak oceny, odświeżanie i dostęp (IAP-117)."""

    def test_no_assessment(self) -> None:
        response = self.client.get(self.url)

        self.assertContains(response, "Ta wersja nie ma jeszcze oceny jakości.")
        self.assertNotContains(response, "hx-trigger")

    def test_dataset_without_versions(self) -> None:
        dataset = Dataset.objects.create(name="Pusty")

        response = self.client.get(reverse("quality:dataset_dashboard", args=[dataset.pk]))

        self.assertContains(response, "Zbiór nie ma jeszcze żadnej wersji.")

    def test_assessment_in_progress_polls(self) -> None:
        for status in (Status.PENDING, Status.RUNNING):
            with self.subTest(status=status):
                assessment = self.assess(status=status, evaluated_at=None)

                response = self.client.get(self.url)

                self.assertContains(response, POLLING)
                self.assertContains(
                    response,
                    f'hx-get="{self.panel_url}?stan={self.version.pk}%3ADONE%3A{assessment.pk}%3A{status}'
                    f'&amp;wersja=1"',
                )
                self.assertContains(response, "Wynik pojawi się bez przeładowania strony.")

    def test_profiling_in_progress_polls(self) -> None:
        DatasetVersion.objects.filter(pk=self.version.pk).update(
            processing_status=DatasetVersion.ProcessingStatus.RUNNING
        )

        response = self.client.get(self.url)

        self.assertContains(response, POLLING)
        self.assertContains(response, "jest jeszcze przetwarzana")

    def test_failed_assessment_shows_reason_and_stops_polling(self) -> None:
        self.assess(status=Status.FAILED, evaluated_at=None, error="Nie udało się odczytać pliku wersji.")

        response = self.client.get(self.url)

        self.assertContains(response, "Ocena jakości tej wersji nie powiodła się.")
        self.assertContains(response, "Przyczyna: Nie udało się odczytać pliku wersji.")
        self.assertNotContains(response, "hx-trigger")

    def test_failed_profiling_shows_reason(self) -> None:
        DatasetVersion.objects.filter(pk=self.version.pk).update(
            processing_status=DatasetVersion.ProcessingStatus.FAILED,
            processing_error="Plik nie jest poprawnym plikiem CSV.",
        )

        response = self.client.get(self.url)

        self.assertContains(response, "Przyczyna: Plik nie jest poprawnym plikiem CSV.")
        self.assertNotContains(response, "hx-trigger")

    def test_error_reason_is_escaped(self) -> None:
        self.assess(status=Status.FAILED, evaluated_at=None, error="<script>alert(1)</script>")

        response = self.client.get(self.url)

        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(response, "&lt;script&gt;")

    def test_panel_returns_204_when_state_unchanged(self) -> None:
        assessment = self.assess(status=Status.RUNNING, evaluated_at=None)

        response = self.panel(stan=f"{self.version.pk}:DONE:{assessment.pk}:RUNNING", wersja=1)

        self.assertEqual(response.status_code, 204)

    def test_panel_returns_result_when_assessment_finished(self) -> None:
        assessment = self.assess(status=Status.RUNNING, evaluated_at=None)
        QualityAssessment.objects.filter(pk=assessment.pk).update(
            status=Status.DONE, evaluated_at=timezone.now(), completeness=100.0, dqs=100.0,
            column_details=FULL_DETAILS,
        )

        response = self.panel(stan=f"{self.version.pk}:DONE:{assessment.pk}:RUNNING", wersja=1)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "quality/_dashboard_panel.html")
        self.assertTemplateNotUsed(response, "base.html")
        self.assertNotContains(response, "hx-trigger")
        self.assertContains(response, "Wymiary jakości")

    def test_panel_direct_visit_redirects_to_dashboard(self) -> None:
        self.assertRedirects(self.client.get(self.panel_url), self.url)
        self.assertRedirects(self.client.get(self.panel_url, {"wersja": 1}), f"{self.url}?wersja=1")

    def test_panel_varies_on_htmx_header(self) -> None:
        self.assertIn("HX-Request", self.panel()["Vary"])

    def test_expired_session_sends_htmx_redirect_to_login(self) -> None:
        self.client.logout()

        response = self.panel(stan="x", wersja=1)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["HX-Redirect"], redirect_to_login(f"{self.url}?wersja=1").url)
        self.assertEqual(response.content, b"")

    def test_expired_session_without_version_returns_to_dashboard(self) -> None:
        self.client.logout()

        response = self.panel(stan="x")

        self.assertEqual(response["HX-Redirect"], f"{reverse('login')}?next={self.url}")

    def test_anonymous_user_is_redirected_to_login(self) -> None:
        self.client.logout()

        response = self.client.get(self.url)

        self.assertRedirects(response, f"{reverse('login')}?next={self.url}", fetch_redirect_response=False)

    def test_every_logged_in_role_has_access(self) -> None:
        self.full_assessment()
        for role in Role:
            with self.subTest(role=role):
                user = User.objects.create_user(username=f"dash_{role.value.lower()}", password="x")
                user.groups.add(Group.objects.get(name=role.value))
                self.client.force_login(user)

                self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_card_links_to_dashboard_of_selected_version(self) -> None:
        self.full_assessment()

        response = self.client.get(reverse("catalog:dataset_detail", args=[self.dataset.pk]))

        self.assertContains(response, f"{self.url}?wersja=1")


class DashboardRealAssessmentTests(TestCase):
    """Ścieżka od pliku przez profilowanie i ocenę do dashboardu, bez wartości z pliku."""

    CSV = (
        b"id;imie;email;pesel;dochod\n"
        b"1;Jan;jan.kowalski@example.com;44051401458;5200\n"
        b"2;Anna;anna.nowak@example.com;02070803628;\n"
        b"2;Ewa;ewa.lis@example.com;90010112345;6100\n"
    )

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        storage = override_settings(STORAGES={
            **settings.STORAGES,
            "datasets": {
                "BACKEND": "apps.catalog.storage.DatasetFileSystemStorage",
                "OPTIONS": {"location": Path(tmp.name).resolve()},
            },
        })
        storage.enable()
        self.addCleanup(storage.disable)
        owner = User.objects.create_user(username="owner_real", password="StrongPassword123!")
        self.dataset = Dataset.objects.create(name="Klienci", key_columns=["id"], refresh_sla_days=30)
        version = DatasetVersion.objects.create(
            dataset=self.dataset, version_no=1, uploaded_by=owner,
            file_path=save_dataset_file(self.CSV, filename="klienci.csv"),
        )
        profile_dataset_version(version.pk)
        version.refresh_from_db()
        assessment = QualityAssessment.objects.create(version=version)
        assess_dataset_version(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.status, Status.DONE)
        self.client.force_login(owner)
        self.response = self.client.get(reverse("quality:dataset_dashboard", args=[self.dataset.pk]))

    def test_shows_scores_and_problem_columns(self) -> None:
        self.assertContains(self.response, "Wymiary jakości")
        self.assertEqual([p.name for p in self.response.context["column_problems"]], ["dochod"])
        self.assertContains(self.response, "1 zduplikowany wiersz")

    def test_no_value_from_file_is_shown(self) -> None:
        for value in ("Jan", "Anna", "Ewa", "kowalski", "nowak@", "44051401458", "02070803628",
                      "5200", "6100"):
            with self.subTest(value=value):
                self.assertNotContains(self.response, value)
