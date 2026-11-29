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


@role_required(Role.DATA_OWNER, Role.DATA_STEWARD)
def owner_or_steward(request):
    return HttpResponse("Widok Ownera lub Stewarda")


def role_probe(role):
    @role_required(role)
    def view(request):
        return HttpResponse("Dostęp przyznany")

    return view


ROLE_CASES = [
    (f"/role/{role.value.lower()}/", {role}) for role in Role
] + [
    ("/owner-only/", {Role.DATA_OWNER}),
    ("/steward-only/", {Role.DATA_STEWARD}),
    ("/owner-or-steward/", {Role.DATA_OWNER, Role.DATA_STEWARD}),
]


urlpatterns = [
    path("owner-only/", owner_only, name="owner_only"),
    path("steward-only/", StewardOnly.as_view(), name="steward_only"),
    path("owner-or-steward/", owner_or_steward, name="owner_or_steward"),
    *[
        path(f"role/{role.value.lower()}/", role_probe(role), name=f"role_{role.value.lower()}")
        for role in Role
    ],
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


@override_settings(ROOT_URLCONF=__name__)
class RoleAccessMatrixTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.role_users = {}
        for role in Role:
            user = User.objects.create_user(
                username=f"user_{role.value.lower()}",
                password="ExamplePassword123!",
            )
            user.groups.add(Group.objects.get(name=role.value))
            cls.role_users[role] = user

        cls.no_role_user = User.objects.create_user(
            username="no_role",
            password="ExamplePassword123!",
        )
        cls.multi_role_user = User.objects.create_user(
            username="owner_and_steward",
            password="ExamplePassword123!",
        )
        cls.multi_role_user.groups.add(
            Group.objects.get(name=Role.DATA_OWNER),
            Group.objects.get(name=Role.DATA_STEWARD),
        )
        cls.superuser = User.objects.create_superuser(
            username="superuser",
            password="ExamplePassword123!",
        )

    def assert_access_matrix(self, user, assigned_roles=(), *, superuser=False):
        self.client.force_login(user)
        for url, allowed_roles in ROLE_CASES:
            with self.subTest(username=user.username, url=url):
                audit_count = AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count()
                response = self.client.get(url)

                if superuser or set(assigned_roles) & allowed_roles:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(
                        AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count(),
                        audit_count,
                    )
                else:
                    self.assertEqual(response.status_code, 403)
                    self.assertTemplateUsed(response, "403.html")
                    self.assertContains(response, "Brak uprawnień", status_code=403)
                    self.assertEqual(
                        AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count(),
                        audit_count + 1,
                    )
                    entry = AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).first()
                    self.assertEqual(entry.actor_id, user.pk)
                    self.assertEqual(entry.object_id, response.wsgi_request.resolver_match.view_name)

    def test_each_single_role_against_every_protected_view(self):
        for role, user in self.role_users.items():
            self.assert_access_matrix(user, {role})

    def test_user_without_role_is_denied_every_protected_view(self):
        self.assert_access_matrix(self.no_role_user)

    def test_user_with_multiple_roles_has_combined_access(self):
        self.assert_access_matrix(
            self.multi_role_user,
            {Role.DATA_OWNER, Role.DATA_STEWARD},
        )

    def test_superuser_can_access_every_protected_view(self):
        self.assert_access_matrix(self.superuser, superuser=True)

    def test_anonymous_user_is_redirected_for_every_protected_view(self):
        for url, _ in ROLE_CASES:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response["Location"], f"/login/?next={url}")
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).exists())

    def test_login_only_home_is_available_to_every_authenticated_role(self):
        self.assertEqual(self.client.get("/").status_code, 302)
        for user in (
            *self.role_users.values(),
            self.no_role_user,
            self.multi_role_user,
            self.superuser,
        ):
            with self.subTest(username=user.username):
                self.client.force_login(user)
                self.assertEqual(self.client.get("/").status_code, 200)

    def test_role_changes_take_effect_without_logging_in_again(self):
        owner = self.role_users[Role.DATA_OWNER]
        group = Group.objects.get(name=Role.DATA_OWNER)
        self.client.force_login(owner)
        self.assertEqual(self.client.get("/owner-only/").status_code, 200)

        owner.groups.remove(group)
        self.assertEqual(self.client.get("/owner-only/").status_code, 403)
        self.assertEqual(
            AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED, actor=owner).count(),
            1,
        )

        owner.groups.add(group)
        self.assertEqual(self.client.get("/owner-only/").status_code, 200)

    def test_direct_post_is_denied_without_required_role(self):
        self.client.force_login(self.role_users[Role.AI_ENGINEER])
        response = self.client.post("/owner-only/")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            AuditLog.objects.filter(action=AuditAction.ACCESS_DENIED).count(),
            1,
        )

        self.client.force_login(self.role_users[Role.DATA_OWNER])
        self.assertEqual(self.client.post("/owner-only/").status_code, 200)
