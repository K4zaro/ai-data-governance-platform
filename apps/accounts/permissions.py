from functools import wraps

from django.conf import settings
from django.contrib.auth.mixins import AccessMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import resolve_url

from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event

from .roles import Role


def _role_names(roles):
    if not roles or any(not isinstance(role, Role) for role in roles):
        raise ValueError("Podaj co najmniej jedną rolę z apps.accounts.roles.Role.")
    return tuple(role.value for role in roles)


def has_any_role(user, *roles):
    """Return whether an authenticated user has any required role."""
    names = _role_names(roles)
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return user.groups.filter(name__in=names).exists()


def has_user_admin_access(user):
    """Match the Django admin's staff requirement and the ADMIN role policy."""
    return (
        user.is_authenticated
        and user.is_active
        and user.is_staff
        and has_any_role(user, Role.ADMIN)
    )


def _check_role_access(request, roles, login_url):
    names = _role_names(roles)
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), resolve_url(login_url))
    if has_any_role(request.user, *roles):
        return None

    route = getattr(request, "resolver_match", None)
    view_name = getattr(route, "view_name", "") or "unknown"
    log_audit_event(
        action=AuditAction.ACCESS_DENIED,
        object_type="view",
        object_id=view_name,
        request=request,
        after={"required_roles": names},
    )
    raise PermissionDenied("Nie masz uprawnień do tej strony.")


def role_required(*roles):
    """Protect a function view; any one of the given roles grants access."""
    _role_names(roles)

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            response = _check_role_access(request, roles, settings.LOGIN_URL)
            if response is not None:
                return response
            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator


class RoleRequiredMixin(AccessMixin):
    """Protect a class-based view with one or more role groups."""

    required_roles = ()

    def dispatch(self, request, *args, **kwargs):
        response = _check_role_access(request, self.required_roles, self.get_login_url())
        if response is not None:
            return response
        return super().dispatch(request, *args, **kwargs)
