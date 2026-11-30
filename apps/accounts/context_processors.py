from .permissions import has_user_admin_access


def navigation(request):
    user = request.user
    return {"show_user_admin_link": has_user_admin_access(user)}
