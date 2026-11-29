from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError

from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event

from .roles import ROLE_NAMES, Role


User = get_user_model()
admin.site.unregister(User)


@admin.register(User)
class RoleUserAdmin(UserAdmin):
    def _deny_admin_operation(self, request, required_access):
        route = getattr(request, "resolver_match", None)
        log_audit_event(
            action=AuditAction.ACCESS_DENIED,
            object_type="view",
            object_id=getattr(route, "view_name", "") or "admin_user",
            request=request,
            after={"required_access": required_access},
        )
        raise PermissionDenied("Nie masz uprawnień do tej operacji.")

    def _is_role_admin(self, request):
        user = request.user
        return (
            user.is_authenticated
            and user.is_active
            and user.is_staff
            and user.groups.filter(name=Role.ADMIN.value).exists()
        )

    def has_module_permission(self, request):
        return request.user.is_superuser or self._is_role_admin(request)

    def has_view_permission(self, request, obj=None):
        if request.user.is_superuser:
            return super().has_view_permission(request, obj)
        return self._is_role_admin(request) and (obj is None or not obj.is_superuser)

    def has_change_permission(self, request, obj=None):
        if request.user.is_superuser:
            return super().has_change_permission(request, obj)
        return self._is_role_admin(request) and (obj is None or not obj.is_superuser)

    def has_add_permission(self, request):
        return request.user.is_superuser and super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser and super().has_delete_permission(request, obj)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        if not request.user.is_superuser:
            if not self._is_role_admin(request):
                self._deny_admin_operation(request, Role.ADMIN.value)
            try:
                edits_superuser = User.objects.filter(pk=object_id, is_superuser=True).exists()
            except (ValueError, ValidationError):
                edits_superuser = False
            if edits_superuser:
                self._deny_admin_operation(request, "superuser")
        return super().change_view(request, object_id, form_url, extra_context)

    def user_change_password(self, request, id, form_url=""):
        if not request.user.is_superuser:
            self._deny_admin_operation(request, "superuser")
        return super().user_change_password(request, id, form_url)

    def add_view(self, request, form_url="", extra_context=None):
        if not request.user.is_superuser:
            self._deny_admin_operation(request, "superuser")
        return super().add_view(request, form_url, extra_context)

    def delete_view(self, request, object_id, extra_context=None):
        if not request.user.is_superuser:
            self._deny_admin_operation(request, "superuser")
        return super().delete_view(request, object_id, extra_context)

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if request.user.is_superuser:
            return queryset
        return queryset.filter(is_superuser=False)

    def get_fieldsets(self, request, obj=None):
        if request.user.is_superuser:
            return super().get_fieldsets(request, obj)
        return ((None, {"fields": ("username", "groups")}),)

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if request.user.is_superuser:
            return fields
        return (*fields, "username")

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "groups" and not request.user.is_superuser:
            kwargs["queryset"] = Group.objects.filter(name__in=ROLE_NAMES)
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    def save_related(self, request, form, formsets, change):
        user = form.instance
        before_roles = (
            sorted(user.groups.filter(name__in=ROLE_NAMES).values_list("name", flat=True))
            if change
            else []
        )
        other_group_ids = []
        if change and not request.user.is_superuser:
            other_group_ids = list(
                user.groups.exclude(name__in=ROLE_NAMES).values_list("pk", flat=True)
            )

        super().save_related(request, form, formsets, change)
        if other_group_ids:
            user.groups.add(*other_group_ids)

        after_roles = sorted(
            user.groups.filter(name__in=ROLE_NAMES).values_list("name", flat=True)
        )
        if Role.ADMIN.value not in before_roles and Role.ADMIN.value in after_roles:
            user.is_staff = True
            user.save(update_fields=["is_staff"])
        elif (
            Role.ADMIN.value in before_roles
            and Role.ADMIN.value not in after_roles
            and not user.is_superuser
        ):
            # Odebranie roli ADMIN zawsze odbiera dostęp do panelu, nawet jeśli
            # is_staff ustawiono wcześniej z innego powodu. Superuser go zachowuje.
            user.is_staff = False
            user.save(update_fields=["is_staff"])

        if before_roles != after_roles:
            log_audit_event(
                action=AuditAction.ROLE_CHANGED,
                object_type="user",
                object_id=user.pk,
                request=request,
                before={"roles": before_roles},
                after={"roles": after_roles},
            )
