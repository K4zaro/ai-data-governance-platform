from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import include, path
from django.views import View

from apps.accounts.permissions import RoleRequiredMixin, role_required
from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog


@role_required(Role.DATA_OWNER)
def owner_only(request):
    return HttpResponse("Widok właściciela")


class StewardOnly(RoleRequiredMixin, View):
    required_roles = (Role.DATA_STEWARD,)

    def get(self, request):
        return HttpResponse("Widok Stewarda")


urlpatterns = [
    path("owner-only/", owner_only, name="owner_only"),
    path("steward-only/", StewardOnly.as_view(), name="steward_only"),
    path("", include("apps.accounts.urls")),
]


@override_settings(ROOT_URLCONF=__name__)
class RolePermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.owner = User.objects.create_user(username="owner", password="ExamplePassword123!")
        cls.owner.groups.add(Group.objects.get(name=Role.DATA_OWNER))
        cls.steward = User.objects.create_user(username="steward", password="ExamplePassword123!")
        cls.steward.groups.add(Group.objects.get(name=Role.DATA_STEWARD))

    def test_decorator_redirects_anonymous_user_to_login(self):
        response = self.client.get("/owner-only/")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/login/?next=/owner-only/")

    def test_decorator_allows_owner_and_audits_denial(self):
        self.client.force_login(self.owner)
        self.assertContains(self.client.get("/owner-only/"), "Widok właściciela")

        self.client.force_login(self.steward)
        response = self.client.get("/owner-only/")

        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "Brak uprawnień", status_code=403)
        log_entry = AuditLog.objects.get(action=AuditAction.ACCESS_DENIED)
        self.assertEqual(log_entry.actor_id, self.steward.pk)
        self.assertEqual(log_entry.object_id, "owner_only")
        self.assertEqual(log_entry.after, {"required_roles": [Role.DATA_OWNER.value]})

    def test_mixin_checks_role_on_server(self):
        self.client.force_login(self.steward)
        self.assertContains(self.client.get("/steward-only/"), "Widok Stewarda")

        self.client.force_login(self.owner)
        response = self.client.get("/steward-only/")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count(), 1)
