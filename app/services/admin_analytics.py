"""Dashboard metrics and reporting queries for the Admin portal."""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.models.order import Order, OrderItem
from app.models.payment import Payment


def _to_decimal(value: object) -> Decimal:
    if value is None:
        return Decimal("0.00")
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _date_bounds(start_date: date, end_date: date) -> tuple[datetime, datetime]:
    start_dt = datetime.combine(start_date, time.min, tzinfo=timezone.utc)
    end_dt = datetime.combine(end_date, time.max, tzinfo=timezone.utc)
    return start_dt, end_dt


def resolve_report_range(
    period: str,
    start_date: date | None,
    end_date: date | None,
) -> tuple[str, date, date, str | None]:
    """Resolve period preset or custom date range into (period, start_date, end_date, error)."""
    today = datetime.now(timezone.utc).date()
    normalized = period if period in {"daily", "weekly", "monthly", "custom"} else "daily"

    if normalized == "daily":
        return normalized, today, today, None
    if normalized == "weekly":
        return normalized, today - timedelta(days=6), today, None
    if normalized == "monthly":
        return normalized, today.replace(day=1), today, None

    # custom
    s = start_date or today
    e = end_date or today
    if s > e:
        return normalized, s, e, "Start date cannot be after end date."
    return normalized, s, e, None


def get_dashboard_metrics(db: Session) -> dict:
    """Compute today's operational metrics and recent payment transactions."""
    today = datetime.now(timezone.utc).date()
    start_dt, end_dt = _date_bounds(today, today)

    today_revenue_raw = db.scalar(
        select(func.coalesce(func.sum(Order.final_total), 0))
        .join(Payment, Payment.order_id == Order.id)
        .where(
            Order.status == "COMPLETED",
            Payment.status == "PAID",
            Order.created_at >= start_dt,
            Order.created_at <= end_dt,
        )
    )
    today_order_count = db.scalar(
        select(func.count(Order.id)).where(
            Order.status != "DRAFT",
            Order.created_at >= start_dt,
            Order.created_at <= end_dt,
        )
    ) or 0
    pending_kitchen_count = db.scalar(
        select(func.count(Order.id)).where(Order.status.in_(["SUBMITTED", "PREPARING"]))
    ) or 0
    completed_orders_count = db.scalar(
        select(func.count(Order.id)).where(
            Order.status == "COMPLETED",
            Order.created_at >= start_dt,
            Order.created_at <= end_dt,
        )
    ) or 0

    recent_payments = list(
        db.scalars(
            select(Payment)
            .options(joinedload(Payment.order))
            .order_by(Payment.created_at.desc())
            .limit(10)
        ).all()
    )

    return {
        "today_revenue": _to_decimal(today_revenue_raw),
        "today_order_count": int(today_order_count),
        "pending_kitchen_count": int(pending_kitchen_count),
        "completed_orders_count": int(completed_orders_count),
        "recent_payments": recent_payments,
    }


def get_report_analytics(db: Session, start_date: date, end_date: date) -> dict:
    """Compute revenue, AOV, best-selling products, payment breakdown, and order outcomes."""
    start_dt, end_dt = _date_bounds(start_date, end_date)

    eligible_row = db.execute(
        select(
            func.coalesce(func.sum(Order.final_total), 0).label("revenue"),
            func.count(Order.id).label("paid_completed_count"),
        )
        .join(Payment, Payment.order_id == Order.id)
        .where(
            Order.status == "COMPLETED",
            Payment.status == "PAID",
            Order.created_at >= start_dt,
            Order.created_at <= end_dt,
        )
    ).one()

    total_revenue = _to_decimal(eligible_row.revenue)
    paid_completed_count = int(eligible_row.paid_completed_count or 0)
    average_order_value = (
        (total_revenue / paid_completed_count).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if paid_completed_count > 0
        else Decimal("0.00")
    )

    total_orders = db.scalar(
        select(func.count(Order.id)).where(
            Order.status != "DRAFT",
            Order.created_at >= start_dt,
            Order.created_at <= end_dt,
        )
    ) or 0
    completed_count = db.scalar(
        select(func.count(Order.id)).where(
            Order.status == "COMPLETED",
            Order.created_at >= start_dt,
            Order.created_at <= end_dt,
        )
    ) or 0
    cancelled_count = db.scalar(
        select(func.count(Order.id)).where(
            Order.status == "CANCELLED",
            Order.created_at >= start_dt,
            Order.created_at <= end_dt,
        )
    ) or 0

    best_sellers_rows = db.execute(
        select(
            OrderItem.product_name_snapshot.label("product_name"),
            func.coalesce(func.sum(OrderItem.quantity), 0).label("total_qty"),
            func.coalesce(func.sum(OrderItem.line_total), 0).label("total_revenue"),
        )
        .join(Order, Order.id == OrderItem.order_id)
        .join(Payment, Payment.order_id == Order.id)
        .where(
            Order.status == "COMPLETED",
            Payment.status == "PAID",
            Order.created_at >= start_dt,
            Order.created_at <= end_dt,
        )
        .group_by(OrderItem.product_name_snapshot)
        .order_by(func.sum(OrderItem.quantity).desc(), func.sum(OrderItem.line_total).desc())
        .limit(10)
    ).all()

    max_qty = max((int(r.total_qty) for r in best_sellers_rows), default=0)
    best_sellers = [
        {
            "product_name": r.product_name,
            "total_qty": int(r.total_qty),
            "total_revenue": _to_decimal(r.total_revenue),
            "bar_percent": int((int(r.total_qty) / max_qty) * 100) if max_qty > 0 else 0,
        }
        for r in best_sellers_rows
    ]

    payment_rows = db.execute(
        select(
            Payment.method.label("method"),
            func.count(Payment.id).label("tx_count"),
            func.coalesce(func.sum(Payment.amount), 0).label("tx_total"),
        )
        .join(Order, Order.id == Payment.order_id)
        .where(
            Order.status == "COMPLETED",
            Payment.status == "PAID",
            Order.created_at >= start_dt,
            Order.created_at <= end_dt,
        )
        .group_by(Payment.method)
        .order_by(func.sum(Payment.amount).desc())
    ).all()

    payment_breakdown = []
    for r in payment_rows:
        amt = _to_decimal(r.tx_total)
        pct = int((amt / total_revenue) * 100) if total_revenue > 0 else 0
        payment_breakdown.append(
            {
                "method": r.method,
                "tx_count": int(r.tx_count),
                "tx_total": amt,
                "bar_percent": pct,
            }
        )

    return {
        "total_revenue": total_revenue,
        "total_orders": int(total_orders),
        "average_order_value": average_order_value,
        "completed_count": int(completed_count),
        "cancelled_count": int(cancelled_count),
        "best_sellers": best_sellers,
        "payment_breakdown": payment_breakdown,
    }
