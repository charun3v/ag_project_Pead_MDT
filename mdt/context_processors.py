from django.conf import settings

from .permissions import get_role_permissions, is_admin


def role_permissions_context(request):
    """Injects role permission flags consistently across all templates."""
    user = getattr(request, 'user', None)
    perms = get_role_permissions(user)
    return {
        'role_perms': perms,
        'user_is_admin': is_admin(user),
        'ai_cdis_enabled': bool(getattr(settings, 'AI_CDIS_ENABLED', False)),
        'idle_logout_seconds': int(getattr(settings, 'SESSION_COOKIE_AGE', 300)),
    }
