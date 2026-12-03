"""Authentication routes: global and portal-specific login and logout."""

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.deps import (
    get_current_user,
    get_or_create_csrf_token,
    get_portal_for_employee,
    get_portal_from_path,
    get_portal_url,
    require_csrf,
)
from app.core.security import (
    ACCESS_TOKEN_COOKIE,
    clear_auth_cookie,
    clear_portal_auth_cookie,
    create_access_token,
    login_rate_limiter,
    set_auth_cookie,
    set_csrf_cookie,
    set_portal_auth_cookie,
    verify_password,
)
from app.core.templating import templates
from app.database.connection import get_db
from app.models.auth import Employee, Role

router = APIRouter(tags=["auth"])
GENERIC_LOGIN_ERROR = "Invalid username or password"

PORTAL_DEFAULT_TARGET: dict[str, str] = {
    "admin": "/admin/dashboard",
    "cashier": "/pos",
    "kitchen": "/kitchen",
}

PORTAL_LABELS: dict[str, str] = {
    "admin": "Admin Portal",
    "cashier": "Cashier POS",
    "kitchen": "Kitchen Display",
}


def _safe_next_url(next_url: str | None) -> str | None:
    if next_url and next_url.startswith("/") and not next_url.startswith("//"):
        return next_url
    return None


def _render_login(
    request: Request,
    *,
    portal: str | None,
    login_action: str,
    csrf_token: str,
    error: str | None = None,
    next_url: str = "",
    username: str = "",
    status_code: int = 200,
) -> Response:
    settings = get_settings()
    resp = templates.TemplateResponse(
        request=request,
        name="auth/login.html",
        context={
            "app_name": settings.APP_NAME,
            "portal_label": PORTAL_LABELS.get(portal or "", "Employee Login"),
            "login_action": login_action,
            "csrf_token": csrf_token,
            "error": error,
            "next_url": next_url,
            "username": username,
        },
        status_code=status_code,
    )
    set_csrf_cookie(resp, csrf_token)
    return resp


def _handle_login_post(
    request: Request,
    *,
    portal: str | None,
    login_action: str,
    username: str,
    password: str,
    next_url: str,
    db: Session,
) -> Response:
    identifier = username.strip()
    client_ip = request.client.host if request.client else "unknown"
    csrf_token = get_or_create_csrf_token(request)
    safe_next = _safe_next_url(next_url) or ""

    if login_rate_limiter.is_blocked(client_ip, identifier):
        return _render_login(
            request,
            portal=portal,
            login_action=login_action,
            csrf_token=csrf_token,
            error=GENERIC_LOGIN_ERROR,
            next_url=safe_next,
            username=identifier,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )

    if not identifier or not password:
        login_rate_limiter.record_failure(client_ip, identifier)
        return _render_login(
            request,
            portal=portal,
            login_action=login_action,
            csrf_token=csrf_token,
            error=GENERIC_LOGIN_ERROR,
            next_url=safe_next,
            username=identifier,
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    employee = db.scalar(
        select(Employee)
        .options(selectinload(Employee.roles).selectinload(Role.permissions))
        .where(or_(Employee.username == identifier, Employee.email == identifier))
    )

    if employee is None or not employee.is_active or not verify_password(password, employee.password_hash):
        login_rate_limiter.record_failure(client_ip, identifier)
        return _render_login(
            request,
            portal=portal,
            login_action=login_action,
            csrf_token=csrf_token,
            error=GENERIC_LOGIN_ERROR,
            next_url=safe_next,
            username=identifier,
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    login_rate_limiter.reset(client_ip, identifier)
    token = create_access_token(employee.id, employee.token_version)

    target_portal = portal or (get_portal_from_path(safe_next) if safe_next else None) or get_portal_for_employee(employee)
    target_url = safe_next or (PORTAL_DEFAULT_TARGET[portal] if portal else get_portal_url(employee))

    response = RedirectResponse(url=target_url, status_code=status.HTTP_303_SEE_OTHER)
    if target_portal in PORTAL_DEFAULT_TARGET:
        set_portal_auth_cookie(response, target_portal, token)
        if ACCESS_TOKEN_COOKIE in request.cookies:
            clear_auth_cookie(response)
    else:
        set_auth_cookie(response, token)
    return response


def _handle_logout_post(
    *,
    portal: str | None,
    redirect_to: str,
    user: Employee | None,
    db: Session,
) -> RedirectResponse:
    if user is not None:
        user.token_version += 1
        db.commit()

    response = RedirectResponse(url=redirect_to, status_code=status.HTTP_303_SEE_OTHER)
    if portal is not None:
        clear_portal_auth_cookie(response, portal)
    else:
        clear_auth_cookie(response)
    return response


# ---------------------------------------------------------------------------
# Generic /login & /logout (infers portal from ?next= or employee permissions)
# ---------------------------------------------------------------------------


@router.get("/login", response_class=HTMLResponse)
def login_page(
    request: Request,
    next: str | None = None,
) -> Response:
    """Render the login form and clear any legacy shared access_token cookie."""
    safe_next = _safe_next_url(next) or ""
    portal = get_portal_from_path(safe_next) if safe_next else None

    csrf_token = get_or_create_csrf_token(request)
    response = _render_login(
        request,
        portal=portal,
        login_action="/login",
        csrf_token=csrf_token,
        next_url=safe_next,
    )
    if ACCESS_TOKEN_COOKIE in request.cookies:
        clear_auth_cookie(response)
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
    """Authenticate an employee and set the appropriate portal-scoped JWT cookie."""
    return _handle_login_post(
        request,
        portal=None,
        login_action="/login",
        username=username,
        password=password,
        next_url=next_url,
        db=db,
    )


@router.post("/logout")
def logout(
    _: None = Depends(require_csrf),
    user: Employee | None = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Fallback logout for non-portal paths."""
    return _handle_logout_post(portal=None, redirect_to="/login", user=user, db=db)


# ---------------------------------------------------------------------------
# Portal-Specific Login & Logout Routes (Independent Sessions)
# ---------------------------------------------------------------------------


@router.get("/admin/login", response_class=HTMLResponse)
def admin_login_page(
    request: Request,
    next: str | None = None,
    user: Employee | None = Depends(get_current_user),
) -> Response:
    """Render Admin portal login or redirect if Admin session is already active."""
    if user is not None:
        return RedirectResponse(url="/admin/dashboard", status_code=status.HTTP_303_SEE_OTHER)
    return _render_login(
        request,
        portal="admin",
        login_action="/admin/login",
        csrf_token=get_or_create_csrf_token(request),
        next_url=_safe_next_url(next) or "",
    )


@router.post("/admin/login", response_class=HTMLResponse)
def admin_login_submit(
    request: Request,
    _: None = Depends(require_csrf),
    username: str = Form(""),
    password: str = Form(""),
    next_url: str = Form("", alias="next"),
    db: Session = Depends(get_db),
) -> Response:
    """Authenticate Admin session using admin_access_token (path=/admin)."""
    return _handle_login_post(
        request,
        portal="admin",
        login_action="/admin/login",
        username=username,
        password=password,
        next_url=next_url,
        db=db,
    )


@router.post("/admin/logout")
def admin_logout(
    _: None = Depends(require_csrf),
    user: Employee | None = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Log out ONLY the Admin portal session without touching Cashier or Kitchen."""
    return _handle_logout_post(portal="admin", redirect_to="/admin/login", user=user, db=db)


@router.get("/pos/login", response_class=HTMLResponse)
def cashier_login_page(
    request: Request,
    next: str | None = None,
    user: Employee | None = Depends(get_current_user),
) -> Response:
    """Render Cashier POS login or redirect if Cashier session is already active."""
    if user is not None:
        return RedirectResponse(url="/pos", status_code=status.HTTP_303_SEE_OTHER)
    return _render_login(
        request,
        portal="cashier",
        login_action="/pos/login",
        csrf_token=get_or_create_csrf_token(request),
        next_url=_safe_next_url(next) or "",
    )


@router.post("/pos/login", response_class=HTMLResponse)
def cashier_login_submit(
    request: Request,
    _: None = Depends(require_csrf),
    username: str = Form(""),
    password: str = Form(""),
    next_url: str = Form("", alias="next"),
    db: Session = Depends(get_db),
) -> Response:
    """Authenticate Cashier session using cashier_access_token (path=/pos)."""
    return _handle_login_post(
        request,
        portal="cashier",
        login_action="/pos/login",
        username=username,
        password=password,
        next_url=next_url,
        db=db,
    )


@router.post("/pos/logout")
def cashier_logout(
    _: None = Depends(require_csrf),
    user: Employee | None = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Log out ONLY the Cashier POS session without touching Admin or Kitchen."""
    return _handle_logout_post(portal="cashier", redirect_to="/pos/login", user=user, db=db)


@router.get("/kitchen/login", response_class=HTMLResponse)
def kitchen_login_page(
    request: Request,
    next: str | None = None,
    user: Employee | None = Depends(get_current_user),
) -> Response:
    """Render Kitchen Display login or redirect if Kitchen session is already active."""
    if user is not None:
        return RedirectResponse(url="/kitchen", status_code=status.HTTP_303_SEE_OTHER)
    return _render_login(
        request,
        portal="kitchen",
        login_action="/kitchen/login",
        csrf_token=get_or_create_csrf_token(request),
        next_url=_safe_next_url(next) or "",
    )


@router.post("/kitchen/login", response_class=HTMLResponse)
def kitchen_login_submit(
    request: Request,
    _: None = Depends(require_csrf),
    username: str = Form(""),
    password: str = Form(""),
    next_url: str = Form("", alias="next"),
    db: Session = Depends(get_db),
) -> Response:
    """Authenticate Kitchen session using kitchen_access_token (path=/kitchen)."""
    return _handle_login_post(
        request,
        portal="kitchen",
        login_action="/kitchen/login",
        username=username,
        password=password,
        next_url=next_url,
        db=db,
    )


@router.post("/kitchen/logout")
def kitchen_logout(
    _: None = Depends(require_csrf),
    user: Employee | None = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Log out ONLY the Kitchen session without touching Admin or Cashier."""
    return _handle_logout_post(portal="kitchen", redirect_to="/kitchen/login", user=user, db=db)
