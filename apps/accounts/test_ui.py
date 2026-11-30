from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles import finders
from django.shortcuts import render
from django.templatetags.static import static
from django.test import TestCase, override_settings
from django.urls import include, path, reverse

from .roles import Role


def message_page(request):
    messages.success(request, "Zapisano zmiany.")
    messages.error(request, "Nie udało się zapisać.")
    return render(request, "accounts/home.html")


urlpatterns = [
    path("message-test/", message_page),
    path("admin/", admin.site.urls),
    path("", include("apps.accounts.urls")),
]


@override_settings(ROOT_URLCONF=__name__)
class BaseTemplateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.owner = User.objects.create_user(username="owner", password="ExamplePassword123!")
        cls.owner.groups.add(Group.objects.get(name=Role.DATA_OWNER.value))
        cls.admin = User.objects.create_user(
            username="role_admin", password="ExamplePassword123!", is_staff=True
        )
        cls.admin.groups.add(Group.objects.get(name=Role.ADMIN.value))
        cls.staff_without_role = User.objects.create_user(
            username="other_staff", password="ExamplePassword123!", is_staff=True
        )
        cls.admin_without_staff = User.objects.create_user(
            username="admin_without_staff", password="ExamplePassword123!"
        )
        cls.admin_without_staff.groups.add(Group.objects.get(name=Role.ADMIN.value))
        cls.admin_with_multiple_roles = User.objects.create_user(
            username="multi_role_admin", password="ExamplePassword123!", is_staff=True
        )
        cls.admin_with_multiple_roles.groups.add(
            Group.objects.get(name=Role.ADMIN.value),
            Group.objects.get(name=Role.DATA_OWNER.value),
        )
        cls.superuser = User.objects.create_superuser(
            username="superuser", password="ExamplePassword123!"
        )

    def test_login_uses_base_and_hides_navigation(self):
        response = self.client.get(reverse("login"))

        self.assertTemplateUsed(response, "registration/login.html")
        self.assertTemplateUsed(response, "base.html")
        self.assertNotContains(response, "<nav")
        self.assertNotContains(response, f'action="{reverse("logout")}"')
        self.assertContains(response, "Zaloguj się")
        self.assertContains(response, 'class="form-control"')

    def test_home_uses_base_and_local_static_assets(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("home"))

        self.assertTemplateUsed(response, "accounts/home.html")
        self.assertTemplateUsed(response, "base.html")
        self.assertContains(response, "Witaj, owner.")
        for asset in (
            "vendor/bootstrap/css/bootstrap.min.css",
            "vendor/bootstrap/js/bootstrap.bundle.min.js",
            "vendor/htmx/htmx.min.js",
        ):
            with self.subTest(asset=asset):
                self.assertIsNotNone(finders.find(asset))
                self.assertContains(response, static(asset))
        self.assertNotContains(response, "cdn.jsdelivr.net")

    def test_messages_are_shown_with_bootstrap_styles(self):
        self.client.force_login(self.owner)
        response = self.client.get("/message-test/")

        self.assertContains(response, 'class="alert alert-success" role="status">Zapisano zmiany.')
        self.assertContains(response, 'class="alert alert-danger" role="alert">Nie udało się zapisać.')

    def test_navigation_depends_on_real_admin_access(self):
        admin_url = reverse("admin:auth_user_changelist")
        for user, has_admin_link in (
            (self.owner, False),
            (self.staff_without_role, False),
            (self.admin_without_staff, False),
            (self.admin, True),
            (self.admin_with_multiple_roles, True),
            (self.superuser, True),
        ):
            with self.subTest(username=user.username):
                self.client.force_login(user)
                response = self.client.get(reverse("home"))
                self.assertContains(response, "<nav")
                self.assertContains(response, 'href="/"')
                if has_admin_link:
                    self.assertContains(response, f'href="{admin_url}"')
                else:
                    self.assertNotContains(response, f'href="{admin_url}"')

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(admin_url).status_code, 200)

    def test_new_role_is_reflected_in_navigation_on_next_request(self):
        self.client.force_login(self.staff_without_role)
        admin_url = reverse("admin:auth_user_changelist")
        self.assertNotContains(self.client.get(reverse("home")), f'href="{admin_url}"')

        self.staff_without_role.groups.add(Group.objects.get(name=Role.ADMIN.value))

        self.assertContains(self.client.get(reverse("home")), f'href="{admin_url}"')

        self.staff_without_role.groups.remove(Group.objects.get(name=Role.ADMIN.value))

        self.assertNotContains(self.client.get(reverse("home")), f'href="{admin_url}"')
