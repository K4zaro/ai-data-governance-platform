from __future__ import annotations

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.catalog.admin import DatasetVersionAdmin
from apps.catalog.models import Dataset, DatasetVersion
from apps.catalog.services import register_new_version
from apps.catalog.test_versions import V2_CSV, VersioningTestCase

User = get_user_model()


class VersionHistoryViewTests(VersioningTestCase):
    """Historia wersji zbioru (FR-1.2, IAP-51)."""

    def setUp(self) -> None:
        super().setUp()
        self.second_owner = self.make_user("drugi_owner", Role.DATA_OWNER)
        self.dataset.assignments.create(
            user=self.second_owner, role="OWNER", assigned_by=self.owner
        )
        self.version2 = register_new_version(
            user=self.second_owner, dataset=self.dataset, uploaded_file=self.upload(V2_CSV)
        )
        self.url = reverse("catalog:dataset_versions", args=[self.dataset.pk])

    def test_anonymous_user_is_redirected_to_login(self) -> None:
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])

    def test_history_shows_every_version_with_author_and_date(self) -> None:
        self.client.force_login(self.owner)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual([v.version_no for v in response.context["versions"]], [2, 1])
        self.assertContains(response, "owner")
        self.assertContains(response, "drugi_owner")
        for version in (self.version1, self.version2):
            version.refresh_from_db()
            self.assertContains(response, timezone.localtime(version.uploaded_at).strftime("%d.%m.%Y"))

    def test_older_versions_are_marked_read_only_and_latest_is_current(self) -> None:
        self.client.force_login(self.owner)

        response = self.client.get(self.url)

        self.assertContains(response, "tylko do odczytu", count=1)
        self.assertContains(response, "aktualna", count=1)

    def test_page_has_no_edit_or_delete_controls_for_versions(self) -> None:
        self.client.force_login(self.owner)

        response = self.client.get(self.url)

        # jedyny formularz na stronie to wylogowanie z menu
        self.assertEqual(response.content.decode().count("<form"), 1)
        self.assertNotContains(response, "Usuń")
        self.assertNotContains(response, "Edytuj")

    def test_history_does_not_accept_changes(self) -> None:
        self.client.force_login(self.owner)

        for method in ("post", "put", "patch", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(self.url)
                self.assertEqual(response.status_code, 405)
        self.assertEqual(self.dataset.versions.count(), 2)

    def test_upload_button_only_for_assigned_owner(self) -> None:
        upload_url = reverse("catalog:dataset_new_version", args=[self.dataset.pk])
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(self.url), upload_url)

        self.client.force_login(self.make_user("obcy_owner", Role.DATA_OWNER))
        self.assertNotContains(self.client.get(self.url), upload_url)

    def test_unknown_dataset_gives_404(self) -> None:
        self.client.force_login(self.owner)

        response = self.client.get(
            reverse("catalog:dataset_versions", args=["3f1c2f0e-6c9a-4a49-9d3e-1b2f4c5d6e7f"])
        )

        self.assertEqual(response.status_code, 404)

    def test_dataset_page_links_to_history(self) -> None:
        self.client.force_login(self.owner)

        response = self.client.get(reverse("catalog:dataset_assignments", args=[self.dataset.pk]))

        self.assertContains(response, self.url)


class VersionAdminReadOnlyTests(VersioningTestCase):
    """Panel admina nie pozwala zmieniać ani usuwać wersji (FR-1.2, IAP-51)."""

    def setUp(self) -> None:
        super().setUp()
        self.superuser = User.objects.create_superuser("root", password="StrongPassword123!")
        self.client.force_login(self.superuser)

    def test_version_admin_is_registered_and_read_only_even_for_superuser(self) -> None:
        self.assertIsInstance(admin.site._registry[DatasetVersion], DatasetVersionAdmin)
        model_admin = admin.site._registry[DatasetVersion]
        request = self.client.get(reverse("admin:index")).wsgi_request
        request.user = self.superuser

        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request, self.version1))
        self.assertFalse(model_admin.has_delete_permission(request, self.version1))
        self.assertTrue(model_admin.has_view_permission(request, self.version1))
        self.assertIsNone(model_admin.actions)

    def test_changelist_and_detail_are_viewable(self) -> None:
        changelist = reverse("admin:catalog_datasetversion_changelist")
        detail = reverse("admin:catalog_datasetversion_change", args=[self.version1.pk])

        self.assertContains(self.client.get(changelist), "Wnioski kredytowe")
        self.assertEqual(self.client.get(detail).status_code, 200)

    def test_edit_add_and_delete_are_forbidden(self) -> None:
        change = reverse("admin:catalog_datasetversion_change", args=[self.version1.pk])
        delete = reverse("admin:catalog_datasetversion_delete", args=[self.version1.pk])
        add = reverse("admin:catalog_datasetversion_add")

        self.assertEqual(self.client.post(change, {"version_no": 99}).status_code, 403)
        self.assertEqual(self.client.get(delete).status_code, 403)
        self.assertEqual(self.client.post(delete, {"post": "yes"}).status_code, 403)
        self.assertEqual(self.client.get(add).status_code, 403)
        self.assertEqual(self.client.post(add, {"version_no": 5}).status_code, 403)

        self.version1.refresh_from_db()
        self.assertEqual(self.version1.version_no, 1)
        self.assertEqual(self.dataset.versions.count(), 1)

    def test_bulk_delete_action_is_not_available(self) -> None:
        changelist = reverse("admin:catalog_datasetversion_changelist")

        response = self.client.post(
            changelist,
            {"action": "delete_selected", "_selected_action": [self.version1.pk], "post": "yes"},
        )

        self.assertEqual(response.status_code, 200)  # akcja nieznana: lista bez zmian
        self.assertEqual(self.dataset.versions.count(), 1)

    def test_dataset_is_not_exposed_in_admin(self) -> None:
        """Usunięcie zbioru w adminie skasowałoby wszystkie jego wersje."""
        self.assertNotIn(Dataset, admin.site._registry)
