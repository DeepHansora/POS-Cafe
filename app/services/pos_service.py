"""Cashier POS, cart, draft order, and kitchen submission service."""

from collections import deque
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import secrets

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models.catalog import CafeSettings, Product
from app.models.order import Order, OrderActivityLog, OrderItem


class PosError(ValueError):
    """Raised when a POS or cart operation violates business or validation rules."""


class PosPermissionError(PermissionError):
    """Raised when a cashier attempts to modify another user's draft order."""


_CONSUMED_SUBMISSION_TOKENS: deque[str] = deque(maxlen=1000)


def generate_submission_token() -> str:
    """Generate a one-time token to prevent duplicate draft creation on form resubmission."""
    return secrets.token_urlsafe(16)


def consume_submission_token(token: str | None) -> bool:
    """Return True if token is unused and record it; False if already consumed."""
    if not token:
        return True
    if token in _CONSUMED_SUBMISSION_TOKENS:
        return False
    _CONSUMED_SUBMISSION_TOKENS.append(token)
    return True


def round_2dp(value: Decimal) -> Decimal:
    """Round a Decimal to 2 decimal places using ROUND_HALF_UP."""
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _get_gst_percent(db: Session) -> Decimal:
    settings_row = db.get(CafeSettings, 1)
    if settings_row is not None:
        return settings_row.gst_percent
    return Decimal("5.00")


def _generate_order_number(db: Session) -> str:
    now = datetime.now(timezone.utc)
    prefix = f"ORD-{now.strftime('%Y%m%d')}-"
    count_today = db.scalar(
        select(func.count(Order.id)).where(Order.order_number.like(f"{prefix}%"))
    ) or 0
    seq = int(count_today) + 1
    candidate = f"{prefix}{seq:04d}"
    while db.scalar(select(Order.id).where(Order.order_number == candidate)) is not None:
        seq += 1
        candidate = f"{prefix}{seq:04d}"
    return candidate


def recalculate_order_totals(db: Session, order: Order) -> None:
    """Recalculate subtotal, discount, GST, and item line_totals using Decimal."""
    gst_percent = _get_gst_percent(db)
    discount_percent = order.discount_percent or Decimal("0.00")

    subtotal = Decimal("0.00")
    for item in order.items:
        item.discount_percent_snapshot = discount_percent
        item.gst_percent_snapshot = gst_percent
        item.line_subtotal = round_2dp(item.unit_price_snapshot * item.quantity)
        subtotal += item.line_subtotal

    discount_amount = round_2dp(subtotal * (discount_percent / Decimal("100")))
    taxable_amount = subtotal - discount_amount
    gst_amount = round_2dp(taxable_amount * (gst_percent / Decimal("100")))
    final_total = taxable_amount + gst_amount

    order.subtotal = subtotal
    order.discount_percent = discount_percent
    order.discount_amount = discount_amount
    order.taxable_amount = taxable_amount
    order.gst_percent = gst_percent
    order.gst_amount = gst_amount
    order.final_total = final_total

    # Proportional item totals + rounding reconciliation on the last item
    if order.items:
        running_total = Decimal("0.00")
        for item in order.items:
            item_discount = round_2dp(item.line_subtotal * (discount_percent / Decimal("100")))
            item_taxable = item.line_subtotal - item_discount
            item_gst = round_2dp(item_taxable * (gst_percent / Decimal("100")))
            item.line_total = item_taxable + item_gst
            running_total += item.line_total

        remainder = final_total - running_total
        if remainder != Decimal("0.00"):
            order.items[-1].line_total += remainder


def get_owned_draft(db: Session, order_id: int, cashier_id: int) -> Order:
    """Fetch a DRAFT order and enforce ownership and mutability."""
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id)
    )
    if order is None:
        raise PosError("Draft order not found.")
    if order.created_by != cashier_id:
        raise PosPermissionError("You do not have permission to modify another cashier's draft.")
    if order.status != "DRAFT":
        raise PosError("Submitted or completed orders cannot be edited.")
    return order


def get_or_create_active_draft(
    db: Session,
    cashier_id: int,
    order_id: int | None = None,
) -> Order:
    """Return the specified owned draft, the cashier's latest draft, or create a new one."""
    if order_id is not None:
        return get_owned_draft(db, order_id, cashier_id)

    latest = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.created_by == cashier_id, Order.status == "DRAFT")
        .order_by(Order.updated_at.desc(), Order.id.desc())
    )
    if latest is not None:
        return latest

    return create_draft_order(db, cashier_id=cashier_id)


def create_draft_order(
    db: Session,
    *,
    cashier_id: int,
    order_type: str = "DINE_IN",
    customer_name: str | None = None,
    special_instructions: str | None = None,
) -> Order:
    """Create a new DRAFT order in PostgreSQL."""
    if order_type not in ("DINE_IN", "TAKEAWAY"):
        raise PosError("Order type must be DINE_IN or TAKEAWAY.")

    cleaned_customer = customer_name.strip() if customer_name else None
    cleaned_notes = special_instructions.strip() if special_instructions else None
    gst_percent = _get_gst_percent(db)

    order = Order(
        order_number=_generate_order_number(db),
        order_type=order_type,
        status="DRAFT",
        customer_name=cleaned_customer or None,
        special_instructions=cleaned_notes or None,
        gst_percent=gst_percent,
        created_by=cashier_id,
    )
    db.add(order)
    db.flush()
    db.add(
        OrderActivityLog(
            order_id=order.id,
            actor_id=cashier_id,
            action="CREATED",
            to_status="DRAFT",
        )
    )
    db.commit()
    db.refresh(order)
    return order


def add_product_to_draft(
    db: Session,
    *,
    cashier_id: int,
    product_id: int,
    quantity: int,
    order_id: int | None = None,
    special_instructions: str | None = None,
) -> Order:
    """Add an active product from the DB to the cashier's draft order."""
    if quantity <= 0:
        raise PosError("Quantity must be a positive integer.")

    product = db.get(Product, product_id)
    if product is None or not product.is_active:
        raise PosError("Selected product is unavailable or inactive.")

    order = get_or_create_active_draft(db, cashier_id, order_id)
    cleaned_note = special_instructions.strip() if special_instructions else None

    existing_item = next(
        (
            item
            for item in order.items
            if item.product_id == product.id
            and (item.special_instructions or None) == cleaned_note
        ),
        None,
    )
    if existing_item is not None:
        existing_item.quantity += quantity
        existing_item.product_name_snapshot = product.name
        existing_item.unit_price_snapshot = product.price
    else:
        item = OrderItem(
            order_id=order.id,
            product_id=product.id,
            product_name_snapshot=product.name,
            unit_price_snapshot=product.price,
            quantity=quantity,
            line_subtotal=round_2dp(product.price * quantity),
            line_total=round_2dp(product.price * quantity),
            special_instructions=cleaned_note,
        )
        order.items.append(item)

    recalculate_order_totals(db, order)
    db.commit()
    db.refresh(order)
    return order


def update_draft_item_quantity(
    db: Session,
    *,
    cashier_id: int,
    order_id: int,
    item_id: int,
    quantity: int,
) -> Order:
    """Update a draft item's quantity, or remove it if quantity is 0."""
    order = get_owned_draft(db, order_id, cashier_id)
    item = next((i for i in order.items if i.id == item_id), None)
    if item is None:
        raise PosError("Cart item not found.")

    if quantity < 0:
        raise PosError("Quantity cannot be negative.")

    if quantity == 0:
        order.items.remove(item)
    else:
        product = db.get(Product, item.product_id)
        if product is None or not product.is_active:
            raise PosError("Product is no longer active.")
        item.quantity = quantity
        item.product_name_snapshot = product.name
        item.unit_price_snapshot = product.price

    recalculate_order_totals(db, order)
    db.commit()
    db.refresh(order)
    return order


def remove_draft_item(
    db: Session,
    *,
    cashier_id: int,
    order_id: int,
    item_id: int,
) -> Order:
    """Remove a single item from a draft order."""
    order = get_owned_draft(db, order_id, cashier_id)
    item = next((i for i in order.items if i.id == item_id), None)
    if item is None:
        raise PosError("Cart item not found.")

    order.items.remove(item)
    recalculate_order_totals(db, order)
    db.commit()
    db.refresh(order)
    return order


def clear_draft_cart(db: Session, *, cashier_id: int, order_id: int) -> Order:
    """Remove all items from a draft order."""
    order = get_owned_draft(db, order_id, cashier_id)
    order.items.clear()
    recalculate_order_totals(db, order)
    db.commit()
    db.refresh(order)
    return order


def update_draft_details(
    db: Session,
    *,
    cashier_id: int,
    order_id: int,
    order_type: str,
    customer_name: str | None,
    special_instructions: str | None,
) -> Order:
    """Update draft order type, optional customer name, and special instructions."""
    if order_type not in ("DINE_IN", "TAKEAWAY"):
        raise PosError("Order type must be DINE_IN or TAKEAWAY.")

    order = get_owned_draft(db, order_id, cashier_id)
    order.order_type = order_type
    order.customer_name = customer_name.strip() or None if customer_name else None
    order.special_instructions = special_instructions.strip() or None if special_instructions else None
    db.commit()
    db.refresh(order)
    return order


def submit_draft_to_kitchen(db: Session, *, cashier_id: int, order_id: int) -> Order:
    """Revalidate items, recalculate DB prices, transition DRAFT -> SUBMITTED, and log."""
    order = get_owned_draft(db, order_id, cashier_id)
    if not order.items:
        raise PosError("Cannot submit an empty order to the kitchen.")

    for item in order.items:
        if item.quantity <= 0:
            raise PosError("All item quantities must be positive.")
        product = db.get(Product, item.product_id)
        if product is None or not product.is_active:
            raise PosError(f"Product '{item.product_name_snapshot}' is no longer active.")
        item.product_name_snapshot = product.name
        item.unit_price_snapshot = product.price

    recalculate_order_totals(db, order)
    now = datetime.now(timezone.utc)
    order.status = "SUBMITTED"
    order.submitted_at = now

    db.add(
        OrderActivityLog(
            order_id=order.id,
            actor_id=cashier_id,
            action="SUBMITTED",
            from_status="DRAFT",
            to_status="SUBMITTED",
            notes="Submitted to kitchen",
        )
    )
    db.commit()
    db.refresh(order)
    return order
