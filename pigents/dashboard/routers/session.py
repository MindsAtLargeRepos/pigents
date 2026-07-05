"""Login/logout routes (Phase 2)."""
from __future__ import annotations

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from pigents.dashboard import auth, deps
from pigents.dashboard.auth import SESSION_COOKIE
from pigents.dashboard.deps import templates

router = APIRouter()


@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request) -> Response:
    settings = deps.get_settings()
    if settings is None or settings.insecure_no_auth:
        return RedirectResponse("/", status_code=303)
    if await deps.is_authenticated(request, settings):
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(
        request, "login.html", context={"error": None}
    )


@router.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request, password: str = Form(...)) -> Response:
    settings = deps.get_settings()
    if settings is None or settings.insecure_no_auth:
        return RedirectResponse("/", status_code=303)

    ip = deps.client_ip(request)
    if not deps.state.login_limiter.allowed(ip):
        return templates.TemplateResponse(
            request,
            "login.html",
            context={"error": "Too many failed attempts — try again in a few minutes."},
            status_code=429,
        )

    ok = bool(settings.admin_password_hash) and await auth.verify_password_async(
        password, settings.admin_password_hash or ""
    )
    if not ok:
        deps.state.login_limiter.record_failure(ip)
        return templates.TemplateResponse(
            request,
            "login.html",
            context={"error": "Incorrect password."},
            status_code=401,
        )

    deps.state.login_limiter.reset(ip)
    epoch = await deps.state.session_epoch.get(deps.state.session_factory)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(
        SESSION_COOKIE,
        auth.issue_session(settings.session_secret, epoch),
        max_age=settings.session_max_age,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    return resp


@router.post("/logout", response_class=HTMLResponse)
async def logout() -> Response:
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


@router.post("/logout-all", response_class=HTMLResponse)
async def logout_all() -> Response:
    """Invalidate every outstanding session by bumping the global epoch."""
    if deps.state.session_factory is not None:
        await deps.state.session_epoch.bump(deps.state.session_factory)
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE)
    return resp
