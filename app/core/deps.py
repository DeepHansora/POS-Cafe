"""FastAPI authentication, RBAC, and CSRF dependencies."""

from collections.abc import Callable

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.security import (
    ACCESS_TOKEN_COOKIE,
    CSRF_COOKIE,
    decode_access_token,
    generate_csrf_token,
    validate_csrf_tokens,
    verify_csrf_signature,
)
from app.database.connection import get_db
from app.models.auth import Employee, Role


def get_employee_permissions(employee: Employee) -> set[str]:
    """Collect all permission codes granted to an employee across all assigned roles."""
    return {
        perm.code
        for role in employee.roles
        for perm in role.permissions
    }


def get_portal_url(employee: Employee) -> str:
    """Determine the default landing portal URL based on the employee's permissions."""
    perms = get_employee_permissions(employee)
    if "dashboard.view" in perms:
        return "/admin/dashboard"
    if "pos.use" in perms:
        return "/pos"
    if "kitchen.view" in perms:
        return "/kitchen"
    return "/"


def get_or_create_csrf_token(request: Request) -> str:
    """Return the existing valid CSRF cookie token or generate a new one."""
    existing = request.cookies.get(CSRF_COOKIE)
    if existing and verify_csrf_signature(existing):
        return existing
    return generate_csrf_token()


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> Employee | None:
    """Resolve the currently authenticated Employee from the JWT cookie, or None."""
    token = request.cookies.get(ACCESS_TOKEN_COOKIE)
    if not token:
        return None

    payload = decode_access_token(token)
    if payload is None:
        return None

    try:
        employee_id = int(payload["sub"])
        token_version = int(payload["ver"])
    except (TypeError, ValueError):
        return None

    employee = db.scalar(
        select(Employee)
        .options(selectinload(Employee.roles).selectinload(Role.permissions))
        .where(Employee.id == employee_id)
    )
    if employee is None or not employee.is_active:
        return None
    if employee.token_version != token_version:
        return None

    request.state.user = employee
    request.state.permissions = get_employee_permissions(employee)
    return employee


def require_authentication(
    user: Employee | None = Depends(get_current_user),
) -> Employee:
    """Require a valid, active authenticated employee."""
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    return user


def require_permission(permission_code: str) -> Callable[..., Employee]:
    """Require the authenticated employee to hold a specific permission code."""

    def _dependency(
        user: Employee = Depends(require_authentication),
    ) -> Employee:
        perms = get_employee_permissions(user)
        if permission_code not in perms:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to access this resource.",
            )
        return user

    return _dependency


def require_any_permission(*permission_codes: str) -> Callable[..., Employee]:
    """Require the authenticated employee to hold at least one of the given permissions."""

    def _dependency(
        user: Employee = Depends(require_authentication),
    ) -> Employee:
        perms = get_employee_permissions(user)
        if not any(code in perms for code in permission_codes):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to access this resource.",
            )
        return user

    return _dependency


async def require_csrf(request: Request) -> None:
    """Validate the submitted hidden csrf_token against the signed CSRF cookie."""
    form = await request.form()
    form_token = form.get("csrf_token")
    cookie_token = request.cookies.get(CSRF_COOKIE)
    if not isinstance(form_token, str) or not validate_csrf_tokens(cookie_token, form_token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token.",
        )
