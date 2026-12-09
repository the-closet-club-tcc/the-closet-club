from urllib.parse import urlsplit

from django.conf import settings
from rest_framework.permissions import BasePermission


def _origin_parts(value):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username or parsed.password or parsed.path not in ('', '/')
                or parsed.query or parsed.fragment):
            return None
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == 'https' else 80)
        return parsed.scheme, parsed.hostname.lower(), port
    except (ValueError, TypeError):
        return None


def _matches_origin(origin, trusted):
    target = _origin_parts(trusted)
    if target is None:
        return False
    if target[1].startswith('*.'):
        domain = target[1][2:]
        return (origin[0] == target[0] and origin[2] == target[2]
                and (origin[1] == domain or origin[1].endswith('.' + domain)))
    return origin == target


class SwapBrowserOriginPermission(BasePermission):
    """Limit browser access without changing shared session authentication.

    Native CookieRequest calls have no Origin header. Browser clients must use
    the backend's own origin, an explicitly trusted origin, or local development.
    This is additional protection for Swap, not a replacement for team-wide
    CORS and CSRF configuration.
    """

    message = 'This browser origin is not allowed to access Swap.'

    def has_permission(self, request, view):
        header = request.headers.get('Origin')
        if header is None:
            return True
        origin = _origin_parts(header)
        if origin is None:
            return False
        own_origin = _origin_parts(request.build_absolute_uri('/'))
        trusted = [
            *getattr(settings, 'CSRF_TRUSTED_ORIGINS', []),
            *getattr(settings, 'CORS_ALLOWED_ORIGINS', []),
        ]
        if origin == own_origin or any(_matches_origin(origin, entry) for entry in trusted):
            return True
        return (settings.DEBUG and not getattr(settings, 'PRODUCTION', False)
                and origin[1] in ('localhost', '127.0.0.1', '::1', '10.0.2.2'))
