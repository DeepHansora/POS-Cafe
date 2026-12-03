"""Shared rendering and validation helpers for Admin routes."""

from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import Request
from fastapi.responses import Response

from app.core.config import get_settings
from app.core.deps import get_employee_permissions, get_logout_url, get_or_create_csrf_token
from app.core.security import set_csrf_cookie
from app.core.templating import templates
from app.models.auth import Employee


def render_admin(
    request: Request,
    template_name: str,
    user: Employee,
    *,
    active_nav: str,
    context: dict[str, Any] | None = None,
    status_code: int = 200,
) -> Response:
    """Render an Admin Jinja2 template with standard navigation and CSRF context."""
    settings = get_settings()
    csrf_token = get_or_create_csrf_token(request)
    full_context: dict[str, Any] = {
        "app_name": settings.APP_NAME,
        "current_user": user,
        "user_permissions": get_employee_permissions(user),
        "logout_url": get_logout_url("admin"),
        "csrf_token": csrf_token,
        "active_nav": active_nav,
        "flash_success": request.query_params.get("msg"),
        "flash_error": request.query_params.get("err"),
    }
    if context:
        full_context.update(context)

    response = templates.TemplateResponse(
        request=request,
        name=template_name,
        context=full_context,
        status_code=status_code,
    )
    set_csrf_cookie(response, csrf_token)
    return response


def parse_decimal(raw_value: str, field_label: str) -> Decimal:
    """Parse a string into a Decimal rounded to 2 decimal places, raising ValueError on failure."""
    try:
        value = Decimal(raw_value.strip())
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError(f"{field_label} must be a valid number.") from exc
    if not value.is_finite():
        raise ValueError(f"{field_label} must be a finite number.")
    return value.quantize(Decimal("0.01"))
