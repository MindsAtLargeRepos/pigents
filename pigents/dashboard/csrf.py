"""CSRF protection for the dashboard (Phase 2).

Double-submit-style tokens signed with the session secret via
``itsdangerous``. The token is injected three ways so every mutation path
carries it:

- ``<meta name="csrf-token">`` in ``base.html`` (read by ``chat.js`` fetches),
- ``hx-headers`` on ``<body>`` (inherited by every htmx request),
- a hidden ``csrf_token`` input in plain (non-htmx) POST forms.

The middleware rejects any POST/PATCH/PUT/DELETE without a valid token.
``/login`` is exempt — an attacker gains nothing by forging a login attempt,
and it is rate-limited instead.
"""
from __future__ import annotations

from itsdangerous import BadSignature, URLSafeTimedSerializer

CSRF_HEADER = "X-CSRFToken"
CSRF_FORM_FIELD = "csrf_token"
_CSRF_SALT = "pigents-csrf"

_MUTATING_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})
_EXEMPT_PATHS = frozenset({"/login"})


def _serializer(secret: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secret, salt=_CSRF_SALT)


def issue_csrf(secret: str) -> str:
    """Mint a signed CSRF token."""
    return _serializer(secret).dumps({"v": 1})


def verify_csrf(token: str | None, secret: str, max_age: int) -> bool:
    """True when the token is validly signed and not older than max_age."""
    if not token:
        return False
    try:
        payload = _serializer(secret).loads(token, max_age=max_age)
    except BadSignature:
        return False
    return isinstance(payload, dict) and payload.get("v") == 1


def requires_csrf(method: str, path: str) -> bool:
    """True when a request with this method/path must present a CSRF token."""
    return method.upper() in _MUTATING_METHODS and path not in _EXEMPT_PATHS


async def extract_token(request) -> str | None:  # type: ignore[no-untyped-def]
    """Pull the CSRF token from the header or the form body, if present."""
    header = request.headers.get(CSRF_HEADER)
    if isinstance(header, str) and header:
        return header
    content_type = request.headers.get("content-type", "")
    if "form" in content_type:
        form = await request.form()
        value = form.get(CSRF_FORM_FIELD)
        if isinstance(value, str):
            return value
    return None
