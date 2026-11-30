from .permissions import has_any_role
from .roles import Role


def navigation(request):
    user = request.user
    return {
        "show_user_admin_link": (
            user.is_authenticated
            and user.is_active
            and user.is_staff
            and has_any_role(user, Role.ADMIN)
        ),
    }
