from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from apps.accounts.roles import Role

from .models import Dataset


class DatasetListTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.engineer = User.objects.create_user(username="engineer", password="ExamplePassword123!")
        cls.engineer.groups.add(Group.objects.get(name=Role.AI_ENGINEER.value))
        cls.no_role_user = User.objects.create_user(
            username="no_role", password="ExamplePassword123!"
        )
        cls.credit = Dataset.objects.create(
            name="Kredyty", description="Dane finansowe", tags=["bank", "2026"]
        )
        cls.telemetry = Dataset.objects.create(
            name="Telemetria", description="Dane z czujników MIASTA", tags=["iot"]
        )
        cls.recruitment = Dataset.objects.create(
            name="Rekrutacja", description="Profile kandydatów", tags=["praca", "hr"]
        )
        cls.url = reverse("catalog:dataset_list")

    def setUp(self):
        self.client.force_login(self.engineer)

    def result_ids(self, response):
        return {dataset.pk for dataset in response.context["page_obj"]}

    def test_list_is_available_to_any_authenticated_user(self):
        for user in (self.engineer, self.no_role_user):
            with self.subTest(username=user.username):
                self.client.force_login(user)
                response = self.client.get(self.url)
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, "catalog/dataset_list.html")
                self.assertTemplateUsed(response, "base.html")
                self.assertEqual(
                    self.result_ids(response),
                    {self.credit.pk, self.telemetry.pk, self.recruitment.pk},
                )
                self.assertContains(response, f'href="{self.url}"')

    def test_searches_name_case_insensitively(self):
        response = self.client.get(self.url, {"q": "  kReD  "})
        self.assertEqual(response.context["query"], "kReD")
        self.assertEqual(self.result_ids(response), {self.credit.pk})

    def test_searches_description_case_insensitively(self):
        response = self.client.get(self.url, {"q": "mIaStA"})
        self.assertEqual(self.result_ids(response), {self.telemetry.pk})

    def test_searches_tag_case_insensitively(self):
        response = self.client.get(self.url, {"q": "praCA"})
        self.assertEqual(self.result_ids(response), {self.recruitment.pk})

    def test_uppercase_phrase_matches_lowercase_tag(self):
        tagged = Dataset.objects.create(name="Archiwum", tags=["kredyty", "ryzyko"])

        response = self.client.get(self.url, {"q": "KREDYTY"})

        self.assertIn(tagged.pk, self.result_ids(response))

    def test_json_punctuation_and_boundary_between_tags_do_not_match(self):
        tagged = Dataset.objects.create(name="Archiwum", tags=["kredyty", "ryzyko"])

        for phrase in ('"', '[', 'ty", "ry'):
            with self.subTest(phrase=phrase):
                response = self.client.get(self.url, {"q": phrase})
                self.assertNotIn(tagged.pk, self.result_ids(response))

    def test_tag_prefix_does_not_match_whole_tag(self):
        tagged = Dataset.objects.create(name="Archiwum", tags=["kredyty"])

        response = self.client.get(self.url, {"q": "kred"})

        self.assertNotIn(tagged.pk, self.result_ids(response))

    def test_dataset_name_links_to_existing_dataset_page(self):
        response = self.client.get(self.url)
        detail_url = reverse("catalog:dataset_assignments", args=[self.credit.pk])

        self.assertContains(response, f'<a href="{detail_url}">{self.credit.name}</a>')
        detail_response = self.client.get(detail_url)
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(detail_response.context["dataset"].pk, self.credit.pk)

    def test_no_results_shows_message(self):
        response = self.client.get(self.url, {"q": "nieistniejacy"})
        self.assertEqual(self.result_ids(response), set())
        self.assertContains(response, "Nie znaleziono zbiorów pasujących do wyszukiwania.")

    def test_empty_catalog_shows_distinct_message(self):
        Dataset.objects.all().delete()

        response = self.client.get(self.url)

        self.assertEqual(self.result_ids(response), set())
        self.assertContains(response, "Katalog jest pusty. Nie dodano jeszcze żadnych zbiorów.")
        self.assertNotContains(response, "Nie znaleziono zbiorów pasujących do wyszukiwania.")

    def test_pagination_keeps_search_query(self):
        Dataset.objects.bulk_create(
            Dataset(name=f"Zbiór {index:02d}", description="Seria testowa")
            for index in range(12)
        )

        first = self.client.get(self.url, {"q": "seria"})
        second = self.client.get(self.url, {"q": "seria", "page": "2"})

        self.assertEqual(len(first.context["page_obj"]), 10)
        self.assertEqual(len(second.context["page_obj"]), 2)
        self.assertEqual(first.context["page_obj"].paginator.count, 12)
        self.assertTrue(self.result_ids(first).isdisjoint(self.result_ids(second)))
        self.assertContains(first, "q=seria&amp;page=2")
        self.assertContains(second, "q=seria&amp;page=1")

    def test_htmx_returns_only_results_fragment(self):
        full_page = self.client.get(self.url)
        self.assertContains(full_page, 'hx-trigger="input delay:300ms, submit"')
        self.assertContains(full_page, 'hx-target="#dataset-results"')
        self.assertContains(full_page, 'hx-push-url="true"')

        response = self.client.get(self.url, {"q": "kred"}, HTTP_HX_REQUEST="true")

        self.assertTemplateUsed(response, "catalog/_dataset_results.html")
        self.assertNotContains(response, "<html")
        self.assertContains(response, 'id="dataset-results"')
        self.assertEqual(self.result_ids(response), {self.credit.pk})
        self.assertEqual(response["Vary"], "HX-Request, Cookie")

    def test_htmx_pagination_returns_next_fragment_and_keeps_query(self):
        Dataset.objects.bulk_create(
            Dataset(name=f"Zbiór {index:02d}", description="Seria testowa")
            for index in range(12)
        )

        response = self.client.get(
            self.url, {"q": "seria", "page": "2"}, HTTP_HX_REQUEST="true"
        )

        self.assertEqual(response.context["page_obj"].number, 2)
        self.assertEqual(len(response.context["page_obj"]), 2)
        self.assertNotContains(response, "<html")
        self.assertContains(response, "q=seria&amp;page=1")

    def test_anonymous_is_redirected_to_login_for_full_and_htmx_requests(self):
        self.client.logout()
        for headers in ({}, {"HTTP_HX_REQUEST": "true"}):
            with self.subTest(headers=headers):
                response = self.client.get(self.url, {"q": "kred"}, **headers)
                self.assertRedirects(
                    response,
                    f'{reverse("login")}?next={self.url}%3Fq%3Dkred',
                    fetch_redirect_response=False,
                )
