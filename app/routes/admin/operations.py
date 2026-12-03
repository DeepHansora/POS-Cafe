"""Admin order history, payment history, refund management, and cafe settings routes."""

from datetime import date, datetime, time, timezone
from decimal import Decimal
from urllib.parse import quote_plus

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.deps import require_csrf, require_permission
from app.database.connection import get_db
from app.models.auth import Employee
from app.models.catalog import CafeSettings
from app.models.order import Order
from app.models.payment import Payment, Refund
from app.routes.admin.helpers import parse_decimal, render_admin
from app.services.refund_service import (
    RefundError,
    get_remaining_refundable,
    process_admin_refund,
)

router = APIRouter()


# ---------------------------------------------------------------------------
# Orders & Payments History
# ---------------------------------------------------------------------------


@router.get("/orders", response_class=HTMLResponse)
def list_orders(
    request: Request,
    status_filter: str = "",
    order_type: str = "",
    start_date: str = "",
    end_date: str = "",
    user: Employee = Depends(require_permission("orders.view_all")),
    db: Session = Depends(get_db),
) -> Response:
    """View historical orders with status, order type, and date-range filters."""
    stmt = (
        select(Order)
        .options(selectinload(Order.payments))
        .order_by(Order.created_at.desc())
    )

    if status_filter in {"DRAFT", "SUBMITTED", "PREPARING", "READY", "COMPLETED", "CANCELLED"}:
        stmt = stmt.where(Order.status == status_filter)
    if order_type in {"DINE_IN", "TAKEAWAY"}:
        stmt = stmt.where(Order.order_type == order_type)

    date_error: str | None = None
    try:
        if start_date.strip():
            s_dt = datetime.combine(date.fromisoformat(start_date.strip()), time.min, tzinfo=timezone.utc)
            stmt = stmt.where(Order.created_at >= s_dt)
        if end_date.strip():
            e_dt = datetime.combine(date.fromisoformat(end_date.strip()), time.max, tzinfo=timezone.utc)
            stmt = stmt.where(Order.created_at <= e_dt)
    except ValueError:
        date_error = "Invalid date format. Please use YYYY-MM-DD."

    orders = [] if date_error else list(db.scalars(stmt.limit(100)).all())

    return render_admin(
        request,
        "admin/orders/list.html",
        user,
        active_nav="orders",
        context={
            "orders": orders,
            "status_filter": status_filter,
            "order_type": order_type,
            "start_date": start_date,
            "end_date": end_date,
            "error": date_error,
        },
        status_code=422 if date_error else 200,
    )


@router.get("/orders/{order_id}", response_class=HTMLResponse)
def order_detail(
    order_id: int,
    request: Request,
    user: Employee = Depends(require_permission("orders.view_all")),
    db: Session = Depends(get_db),
) -> Response:
    """View full order details, item snapshots, payments, refunds, and activity logs."""
    order = db.scalar(
        select(Order)
        .options(
            selectinload(Order.items),
            selectinload(Order.payments).selectinload(Payment.refunds),
            selectinload(Order.activity_logs),
        )
        .where(Order.id == order_id)
    )
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")

    actor_ids = {order.created_by}
    if order.cancelled_by:
        actor_ids.add(order.cancelled_by)
    for log in order.activity_logs:
        if log.actor_id:
            actor_ids.add(log.actor_id)
    for payment in order.payments:
        for refund in payment.refunds:
            actor_ids.add(refund.processed_by)

    actors = {
        e.id: e
        for e in db.scalars(select(Employee).where(Employee.id.in_(actor_ids))).all()
    }
    refunds = [refund for payment in order.payments for refund in payment.refunds]

    return render_admin(
        request,
        "admin/orders/detail.html",
        user,
        active_nav="orders",
        context={
            "order": order,
            "actors": actors,
            "refunds": refunds,
        },
    )


@router.get("/payments", response_class=HTMLResponse)
def list_payments(
    request: Request,
    method: str = "",
    status_filter: str = "",
    user: Employee = Depends(require_permission("payments.view")),
    db: Session = Depends(get_db),
) -> Response:
    """View all payment transactions with method and status filters."""
    stmt = select(Payment).options(joinedload(Payment.order)).order_by(Payment.created_at.desc())

    if method in {"CASH", "UPI_QR", "RAZORPAY"}:
        stmt = stmt.where(Payment.method == method)
    if status_filter in {"PENDING", "PAID", "FAILED", "REFUNDED", "PARTIALLY_REFUNDED"}:
        stmt = stmt.where(Payment.status == status_filter)

    payments = list(db.scalars(stmt.limit(100)).all())
    return render_admin(
        request,
        "admin/payments/list.html",
        user,
        active_nav="payments",
        context={
            "payments": payments,
            "method": method,
            "status_filter": status_filter,
        },
    )


# ---------------------------------------------------------------------------
# Refunds
# ---------------------------------------------------------------------------


@router.get("/refunds", response_class=HTMLResponse)
def list_refunds(
    request: Request,
    user: Employee = Depends(require_permission("refunds.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Display refund history and eligible paid payments for refunding."""
    refunds = list(
        db.scalars(
            select(Refund)
            .options(joinedload(Refund.payment))
            .order_by(Refund.created_at.desc())
            .limit(100)
        ).all()
    )
    order_ids = {r.order_id for r in refunds}
    eligible_payments = list(
        db.scalars(
            select(Payment)
            .options(joinedload(Payment.order), selectinload(Payment.refunds))
            .where(Payment.status.in_(["PAID", "PARTIALLY_REFUNDED"]))
            .order_by(Payment.created_at.desc())
            .limit(50)
        ).unique().all()
    )
    for p in eligible_payments:
        order_ids.add(p.order_id)

    orders_by_id = (
        {o.id: o for o in db.scalars(select(Order).where(Order.id.in_(order_ids))).all()}
        if order_ids
        else {}
    )

    eligible_items = []
    for p in eligible_payments:
        remaining = get_remaining_refundable(db, p)
        if remaining > Decimal("0.00"):
            eligible_items.append({"payment": p, "remaining": remaining})

    return render_admin(
        request,
        "admin/refunds/list.html",
        user,
        active_nav="refunds",
        context={
            "refunds": refunds,
            "eligible_items": eligible_items,
            "orders_by_id": orders_by_id,
        },
    )


@router.post("/refunds/new")
def create_refund(
    _: None = Depends(require_csrf),
    payment_id: str = Form(""),
    amount: str = Form(""),
    reason: str = Form(""),
    user: Employee = Depends(require_permission("refunds.manage")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Record a manual CASH/UPI_QR refund or enforce Razorpay refund boundary."""
    if not payment_id.strip().isdigit():
        return RedirectResponse(
            url="/admin/refunds?err=Please+select+a+valid+payment.",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    try:
        parsed_amount = parse_decimal(amount, "Refund amount")
        process_admin_refund(
            db,
            payment_id=int(payment_id.strip()),
            amount=parsed_amount,
            reason=reason,
            actor_id=user.id,
        )
    except (ValueError, RefundError) as exc:
        return RedirectResponse(
            url=f"/admin/refunds?err={quote_plus(str(exc))}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    return RedirectResponse(
        url="/admin/refunds?msg=Refund+recorded+successfully",
        status_code=status.HTTP_303_SEE_OTHER,
    )


# ---------------------------------------------------------------------------
# Cafe Settings
# ---------------------------------------------------------------------------


@router.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    user: Employee = Depends(require_permission("settings.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Render the single-row cafe settings form."""
    cafe_settings = db.get(CafeSettings, 1)
    if cafe_settings is None:
        cafe_settings = CafeSettings(
            id=1,
            gst_percent=Decimal("5.00"),
            max_discount_percent=Decimal("20.00"),
        )
        db.add(cafe_settings)
        db.commit()
        db.refresh(cafe_settings)

    return render_admin(
        request,
        "admin/settings.html",
        user,
        active_nav="settings",
        context={
            "cafe_settings": cafe_settings,
            "form_data": {
                "gst_percent": f"{cafe_settings.gst_percent:.2f}",
                "max_discount_percent": f"{cafe_settings.max_discount_percent:.2f}",
            },
            "error": None,
        },
    )


@router.post("/settings", response_class=HTMLResponse)
def update_settings(
    request: Request,
    _: None = Depends(require_csrf),
    gst_percent: str = Form(""),
    max_discount_percent: str = Form(""),
    user: Employee = Depends(require_permission("settings.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Validate and update GST and maximum discount percentages on CafeSettings(id=1)."""
    cafe_settings = db.get(CafeSettings, 1)
    if cafe_settings is None:
        cafe_settings = CafeSettings(id=1)
        db.add(cafe_settings)

    def _error(msg: str) -> Response:
        return render_admin(
            request,
            "admin/settings.html",
            user,
            active_nav="settings",
            context={
                "cafe_settings": cafe_settings,
                "form_data": {
                    "gst_percent": gst_percent,
                    "max_discount_percent": max_discount_percent,
                },
                "error": msg,
            },
            status_code=422,
        )

    try:
        parsed_gst = parse_decimal(gst_percent, "GST percentage")
        parsed_max_discount = parse_decimal(max_discount_percent, "Maximum discount percentage")
    except ValueError as exc:
        return _error(str(exc))

    if parsed_gst < Decimal("0.00") or parsed_gst > Decimal("100.00"):
        return _error("GST percentage must be between 0 and 100.")
    if parsed_max_discount < Decimal("0.00") or parsed_max_discount > Decimal("100.00"):
        return _error("Maximum discount percentage must be between 0 and 100.")

    cafe_settings.gst_percent = parsed_gst
    cafe_settings.max_discount_percent = parsed_max_discount
    cafe_settings.updated_by = user.id
    cafe_settings.updated_at = datetime.now(timezone.utc)
    db.commit()

    return RedirectResponse(
        url="/admin/settings?msg=Cafe+settings+updated",
        status_code=status.HTTP_303_SEE_OTHER,
    )
