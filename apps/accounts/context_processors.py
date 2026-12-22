from .permissions import has_any_role, has_user_admin_access
from .roles import Role


def navigation(request):
    user = request.user
    return {
        "show_user_admin_link": has_user_admin_access(user),
        # Ta sama reguła co w widoku dataset_upload (role_required(Role.DATA_OWNER)).
        "show_dataset_upload_link": has_any_role(user, Role.DATA_OWNER),
        "show_access_request_link": has_any_role(user, Role.AI_ENGINEER),
    }
