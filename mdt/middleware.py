import time
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from .services import write_audit_log


class InactivityTimeoutMiddleware:
    """
    Enforces server-side idle session timeout (default 300 seconds / 5 minutes).
    Clears stale authenticated sessions on idle requests and logs AUTO_LOGOUT_INACTIVITY.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            timeout_seconds = max(30, int(getattr(settings, 'SESSION_COOKIE_AGE', 300)))
            now_ts = time.time()
            last_ts = request.session.get('_last_activity_ts')

            if last_ts is not None:
                try:
                    elapsed = now_ts - float(last_ts)
                except (TypeError, ValueError):
                    elapsed = 0.0

                if elapsed > timeout_seconds:
                    uname = user.username
                    mins = max(1, round(timeout_seconds / 60))
                    write_audit_log(
                        user,
                        "AUTO_LOGOUT_INACTIVITY",
                        "tblUsers",
                        uname,
                        f"Session auto-logged out after {mins} minute(s) of inactivity",
                    )
                    logout(request)
                    messages.warning(
                        request,
                        f"You were automatically logged out due to {mins} minutes of inactivity. Please sign in again.",
                    )
                    login_url = reverse('login')
                    if (
                        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
                        or 'application/json' in (request.headers.get('Accept') or '')
                    ):
                        return JsonResponse(
                            {'session_expired': True, 'login_url': login_url},
                            status=401,
                        )
                    return redirect(login_url)

            request.session['_last_activity_ts'] = now_ts

        return self.get_response(request)
