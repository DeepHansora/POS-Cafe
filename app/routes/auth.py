"""Authentication routes: login and logout."""

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.deps import (
    get_current_user,
    get_or_create_csrf_token,
    get_portal_url,
    require_csrf,
)
from app.core.security import (
    clear_auth_cookie,
    create_access_token,
    login_rate_limiter,
    set_auth_cookie,
    set_csrf_cookie,
    verify_password,
)
from app.core.templating import templates
from app.database.connection import get_db
from app.models.auth import Employee, Role

router = APIRouter(tags=["auth"])
GENERIC_LOGIN_ERROR = "Invalid username or password"


def _safe_next_url(next_url: str | None) -> str | None:
    if next_url and next_url.startswith("/") and not next_url.startswith("//"):
        return next_url
    return None


@router.get("/login", response_class=HTMLResponse)
def login_page(
    request: Request,
    next: str | None = None,
    user: Employee | None = Depends(get_current_user),
) -> Response:
    """Render the login form or redirect already authenticated users to their portal."""
    if user is not None:
        return RedirectResponse(url=get_portal_url(user), status_code=status.HTTP_303_SEE_OTHER)

    settings = get_settings()
    csrf_token = get_or_create_csrf_token(request)
    response = templates.TemplateResponse(
        request=request,
        name="auth/login.html",
        context={
            "app_name": settings.APP_NAME,
            "csrf_token": csrf_token,
            "error": None,
            "next_url": _safe_next_url(next) or "",
            "username": "",
        },
    )
    set_csrf_cookie(response, csrf_token)
    return response


@router.post("/login", response_class=HTMLResponse)
def login_submit(
    request: Request,
    _: None = Depends(require_csrf),
    username: str = Form(""),
    password: str = Form(""),
    next_url: str = Form("", alias="next"),
    db: Session = Depends(get_db),
) -> Response:
    """Authenticate an employee, issue an HTTP-only JWT cookie, and redirect via 303."""
    settings = get_settings()
    identifier = username.strip()
    client_ip = request.client.host if request.client else "unknown"
    csrf_token = get_or_create_csrf_token(request)

    def _error_response(status_code: int) -> Response:
        resp = templates.TemplateResponse(
            request=request,
            name="auth/login.html",
            context={
                "app_name": settings.APP_NAME,
                "csrf_token": csrf_token,
                "error": GENERIC_LOGIN_ERROR,
                "next_url": _safe_next_url(next_url) or "",
                "username": identifier,
            },
            status_code=status_code,
        )
        set_csrf_cookie(resp, csrf_token)
        return resp

    if login_rate_limiter.is_blocked(client_ip, identifier):
        return _error_response(status.HTTP_429_TOO_MANY_REQUESTS)

    if not identifier or not password:
        login_rate_limiter.record_failure(client_ip, identifier)
        return _error_response(status.HTTP_401_UNAUTHORIZED)

    employee = db.scalar(
        select(Employee)
        .options(selectinload(Employee.roles).selectinload(Role.permissions))
        .where(or_(Employee.username == identifier, Employee.email == identifier))
    )

    if employee is None or not employee.is_active or not verify_password(password, employee.password_hash):
        login_rate_limiter.record_failure(client_ip, identifier)
        return _error_response(status.HTTP_401_UNAUTHORIZED)

    login_rate_limiter.reset(client_ip, identifier)
    token = create_access_token(employee.id, employee.token_version)
    target = _safe_next_url(next_url) or get_portal_url(employee)

    response = RedirectResponse(url=target, status_code=status.HTTP_303_SEE_OTHER)
    set_auth_cookie(response, token)
    return response


@router.post("/logout")
def logout(
    _: None = Depends(require_csrf),
    user: Employee | None = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Invalidate the employee's active tokens and clear the auth cookie."""
    if user is not None:
        user.token_version += 1
        db.commit()

    response = RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    clear_auth_cookie(response)
    return response
