"""Dashboard middleware: CSRF verification and the login gate (Phase 2)."""
from __future__ import annotations

from fastapi import Request, Response
from fastapi.responses import RedirectResponse

from pigents.dashboard import auth, csrf, deps
from pigents.dashboard.auth import SESSION_COOKIE

# Paths that never require a session: the login form itself, static assets,
# and the unauthenticated liveness probe.
_AUTH_EXEMPT_PREFIXES = ("/static",)
_AUTH_EXEMPT_PATHS = frozenset({"/login", "/healthz"})


class CSRFMiddleware:
    """Reject mutating requests without a valid CSRF token.

    Pure-ASGI so the urlencoded body can be buffered and replayed to the
    handler; BaseHTTPMiddleware cannot re-serve a consumed request body.
    """

    def __init__(self, app) -> None:  # type: ignore[no-untyped-def]
        self.app = app

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["type"] != "http" or not csrf.requires_csrf(
            scope["method"], scope["path"]
        ):
            return await self.app(scope, receive, send)
        settings = deps.get_settings()
        if settings is None or settings.insecure_no_auth:
            return await self.app(scope, receive, send)

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        token = headers.get(csrf.CSRF_HEADER.lower())
        if token is None and "application/x-www-form-urlencoded" in headers.get(
            "content-type", ""
        ):
            chunks: list[bytes] = []
            while True:
                message = await receive()
                chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    break
            body = b"".join(chunks)
            from urllib.parse import parse_qs

            token = (
                parse_qs(body.decode("utf-8", errors="replace"))
                .get(csrf.CSRF_FORM_FIELD, [None])[0]
            )
            replayed = False

            async def receive_replay():  # type: ignore[no-untyped-def]
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return {"type": "http.disconnect"}

            receive = receive_replay

        if not csrf.verify_csrf(
            token, settings.session_secret, settings.session_max_age
        ):
            response = Response("CSRF token missing or invalid", status_code=403)
            return await response(scope, receive, send)
        await self.app(scope, receive, send)


async def auth_gate(request: Request, call_next):  # type: ignore[no-untyped-def]
    """Login gate: bcrypt admin password + itsdangerous session cookies bound
    to the global session epoch. Registered after the CSRF middleware so it
    runs first: unauthenticated requests bounce before any CSRF check."""
    if not deps.auth_active():
        return await call_next(request)
    path = request.url.path
    if path in _AUTH_EXEMPT_PATHS or path.startswith(_AUTH_EXEMPT_PREFIXES):
        return await call_next(request)
    settings = deps.get_settings()
    assert settings is not None
    epoch = await deps.state.session_epoch.get(deps.state.session_factory)
    if auth.verify_session(
        request.cookies.get(SESSION_COOKIE),
        settings.session_secret,
        settings.session_max_age,
        epoch,
    ):
        return await call_next(request)
    # Unauthenticated: HTMX fragments get an HX-Redirect so the whole page
    # navigates to the login form; plain navigations get a 303 redirect.
    if request.headers.get("HX-Request") == "true":
        resp = Response(status_code=401)
        resp.headers["HX-Redirect"] = "/login"
        return resp
    return RedirectResponse("/login", status_code=303)
