"""Kitchen portal routes: 3-column live queue and preparation status transitions."""

from datetime import datetime, timezone
from urllib.parse import quote_plus

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.deps import (
    get_employee_permissions,
    get_logout_url,
    get_or_create_csrf_token,
    require_csrf,
    require_permission,
)
from app.core.security import set_csrf_cookie
from app.core.templating import templates
from app.database.connection import get_db
from app.models.auth import Employee
from app.models.order import Order, OrderActivityLog

router = APIRouter(prefix="/kitchen", tags=["kitchen"])


def _render_kitchen(
    request: Request,
    user: Employee,
    db: Session,
    *,
    focus_column: str = "all",
) -> Response:
    settings = get_settings()
    csrf_token = get_or_create_csrf_token(request)

    active_orders = list(
        db.scalars(
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.status.in_(["SUBMITTED", "PREPARING", "READY"]))
            .order_by(Order.submitted_at.asc(), Order.created_at.asc())
        ).all()
    )

    to_cook_orders = [o for o in active_orders if o.status == "SUBMITTED"]
    preparing_orders = [o for o in active_orders if o.status == "PREPARING"]
    ready_orders = [o for o in active_orders if o.status == "READY"]

    response = templates.TemplateResponse(
        request=request,
        name="kitchen/index.html",
        context={
            "app_name": settings.APP_NAME,
            "current_user": user,
            "user_permissions": get_employee_permissions(user),
            "logout_url": get_logout_url("kitchen"),
            "csrf_token": csrf_token,
            "focus_column": focus_column,
            "to_cook_orders": to_cook_orders,
            "preparing_orders": preparing_orders,
            "ready_orders": ready_orders,
            "flash_success": request.query_params.get("msg"),
            "flash_error": request.query_params.get("err"),
        },
    )
    set_csrf_cookie(response, csrf_token)
    return response


@router.get("", response_class=HTMLResponse)
def kitchen_dashboard(
    request: Request,
    user: Employee = Depends(require_permission("kitchen.view")),
    db: Session = Depends(get_db),
) -> Response:
    """Render the 3-column Kitchen Display queue (To Cook, Preparing, Ready)."""
    return _render_kitchen(request, user, db, focus_column="all")


@router.get("/to-cook", response_class=HTMLResponse)
def kitchen_to_cook(
    request: Request,
    user: Employee = Depends(require_permission("kitchen.view")),
    db: Session = Depends(get_db),
) -> Response:
    """Render the focused To Cook (SUBMITTED) queue."""
    return _render_kitchen(request, user, db, focus_column="to_cook")


@router.post("/orders/{order_id}/start")
def start_preparing_order(
    order_id: int,
    _: None = Depends(require_csrf),
    user: Employee = Depends(require_permission("kitchen.update_status")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Transition an order from SUBMITTED to PREPARING."""
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")

    if order.status != "SUBMITTED":
        err = quote_plus("Only SUBMITTED orders can be started.")
        return RedirectResponse(url=f"/kitchen?err={err}", status_code=status.HTTP_303_SEE_OTHER)

    now = datetime.now(timezone.utc)
    order.status = "PREPARING"
    order.preparing_at = now
    db.add(
        OrderActivityLog(
            order_id=order.id,
            actor_id=user.id,
            action="PREPARING_STARTED",
            from_status="SUBMITTED",
            to_status="PREPARING",
            notes="Kitchen started preparing order",
        )
    )
    db.commit()

    return RedirectResponse(
        url="/kitchen?msg=Order+moved+to+Preparing",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/orders/{order_id}/ready")
def mark_order_ready(
    order_id: int,
    _: None = Depends(require_csrf),
    user: Employee = Depends(require_permission("kitchen.update_status")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Transition an order from PREPARING to READY."""
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")

    if order.status != "PREPARING":
        err = quote_plus("Only PREPARING orders can be marked ready.")
        return RedirectResponse(url=f"/kitchen?err={err}", status_code=status.HTTP_303_SEE_OTHER)

    now = datetime.now(timezone.utc)
    order.status = "READY"
    order.ready_at = now
    db.add(
        OrderActivityLog(
            order_id=order.id,
            actor_id=user.id,
            action="MARKED_READY",
            from_status="PREPARING",
            to_status="READY",
            notes="Order marked ready for pickup/service",
        )
    )
    db.commit()

    return RedirectResponse(
        url="/kitchen?msg=Order+marked+Ready",
        status_code=status.HTTP_303_SEE_OTHER,
    )
