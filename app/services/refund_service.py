"""Refund validation and processing service for the Admin portal."""

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.order import OrderActivityLog
from app.models.payment import Payment, Refund


class RefundError(ValueError):
    """Raised when a refund request fails validation or external gateway boundaries."""


def get_remaining_refundable(db: Session, payment: Payment) -> Decimal:
    """Return remaining refundable amount for a payment."""
    refunded_total = db.scalar(
        select(func.coalesce(func.sum(Refund.amount), 0)).where(
            Refund.payment_id == payment.id,
            Refund.status == "PROCESSED",
        )
    )
    already_refunded = Decimal(str(refunded_total or "0.00"))
    remaining = payment.amount - already_refunded
    return max(remaining, Decimal("0.00"))


def process_admin_refund(
    db: Session,
    *,
    payment_id: int,
    amount: Decimal,
    reason: str,
    actor_id: int,
) -> Refund:
    """Validate and record a manual CASH/UPI_QR refund, or enforce Razorpay boundary."""
    cleaned_reason = reason.strip()
    if not cleaned_reason:
        raise RefundError("Refund reason is required.")
    if amount <= Decimal("0.00"):
        raise RefundError("Refund amount must be greater than zero.")

    payment = db.get(Payment, payment_id)
    if payment is None:
        raise RefundError("Selected payment record was not found.")
    if payment.status not in ("PAID", "PARTIALLY_REFUNDED"):
        raise RefundError("Only PAID or PARTIALLY_REFUNDED payments can be refunded.")

    remaining = get_remaining_refundable(db, payment)
    if amount > remaining:
        raise RefundError(
            f"Refund amount ({amount:.2f}) exceeds remaining refundable balance ({remaining:.2f})."
        )

    if payment.method == "RAZORPAY":
        settings = get_settings()
        if not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET:
            raise RefundError(
                "Razorpay refund operation is not yet enabled because gateway credentials are not configured."
            )
        raise RefundError(
            "Razorpay refund operation is not yet enabled; live gateway confirmation is required."
        )

    now = datetime.now(timezone.utc)
    refund = Refund(
        payment_id=payment.id,
        order_id=payment.order_id,
        amount=amount,
        method=payment.method,
        status="PROCESSED",
        reason=cleaned_reason,
        processed_by=actor_id,
        processed_at=now,
    )
    db.add(refund)

    new_remaining = remaining - amount
    payment.status = "REFUNDED" if new_remaining == Decimal("0.00") else "PARTIALLY_REFUNDED"

    db.add(
        OrderActivityLog(
            order_id=payment.order_id,
            actor_id=actor_id,
            action="REFUND_PROCESSED",
            notes=f"{payment.method} refund of {amount:.2f}: {cleaned_reason}",
        )
    )
    db.commit()
    db.refresh(refund)
    return refund
