"""Cashier POS, cart, draft management, kitchen submission, and order history routes."""

from datetime import date, datetime, time, timezone
from urllib.parse import quote_plus

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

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
from app.models.catalog import Category, Product
from app.models.order import Order
from app.services.pos_service import (
    PosError,
    PosPermissionError,
    add_product_to_draft,
    clear_draft_cart,
    consume_submission_token,
    create_draft_order,
    generate_submission_token,
    get_owned_draft,
    remove_draft_item,
    submit_draft_to_kitchen,
    update_draft_details,
    update_draft_item_quantity,
)

router = APIRouter(prefix="/pos", tags=["pos"])


def _render_pos(
    request: Request,
    template_name: str,
    user: Employee,
    *,
    active_nav: str,
    context: dict | None = None,
    status_code: int = 200,
) -> Response:
    settings = get_settings()
    csrf_token = get_or_create_csrf_token(request)
    full_context = {
        "app_name": settings.APP_NAME,
        "current_user": user,
        "user_permissions": get_employee_permissions(user),
        "logout_url": get_logout_url("cashier"),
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


def _pos_redirect(order_id: int | None = None, *, msg: str | None = None, err: str | None = None) -> RedirectResponse:
    params: list[str] = []
    if order_id is not None:
        params.append(f"order_id={order_id}")
    if msg:
        params.append(f"msg={quote_plus(msg)}")
    if err:
        params.append(f"err={quote_plus(err)}")
    query = f"?{'&'.join(params)}" if params else ""
    return RedirectResponse(url=f"/pos{query}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("", response_class=HTMLResponse)
def pos_home(
    request: Request,
    q: str = "",
    category_id: str = "",
    order_id: str = "",
    user: Employee = Depends(require_permission("pos.use")),
    db: Session = Depends(get_db),
) -> Response:
    """Render the Cashier POS workspace: active catalogue + active draft cart."""
    categories = list(
        db.scalars(
            select(Category)
            .where(Category.is_active.is_(True))
            .order_by(Category.display_order.asc(), Category.name.asc())
        ).all()
    )

    product_stmt = (
        select(Product)
        .join(Category, Category.id == Product.category_id)
        .options(joinedload(Product.category))
        .where(Product.is_active.is_(True), Category.is_active.is_(True))
        .order_by(Category.display_order.asc(), Product.name.asc())
    )

    search_term = q.strip()
    if search_term:
        product_stmt = product_stmt.where(Product.name.ilike(f"%{search_term}%"))

    selected_cat_id: int | None = None
    if category_id.strip().isdigit():
        selected_cat_id = int(category_id.strip())
        product_stmt = product_stmt.where(Product.category_id == selected_cat_id)

    products = list(db.scalars(product_stmt).all())

    active_draft: Order | None = None
    draft_error: str | None = None
    if order_id.strip().isdigit():
        try:
            active_draft = get_owned_draft(db, int(order_id.strip()), user.id)
        except PosPermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except PosError as exc:
            draft_error = str(exc)

    if active_draft is None:
        active_draft = db.scalar(
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.created_by == user.id, Order.status == "DRAFT")
            .order_by(Order.updated_at.desc(), Order.id.desc())
        )

    item_count = sum(i.quantity for i in active_draft.items) if active_draft else 0

    return _render_pos(
        request,
        "pos/index.html",
        user,
        active_nav="pos",
        context={
            "categories": categories,
            "products": products,
            "q": search_term,
            "selected_category_id": selected_cat_id,
            "draft": active_draft,
            "item_count": item_count,
            "submission_token": generate_submission_token(),
            "error": draft_error,
        },
    )


@router.get("/drafts", response_class=HTMLResponse)
def list_drafts(
    request: Request,
    user: Employee = Depends(require_permission("orders.create")),
    db: Session = Depends(get_db),
) -> Response:
    """List open DRAFT orders owned by the current cashier."""
    drafts = list(
        db.scalars(
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.created_by == user.id, Order.status == "DRAFT")
            .order_by(Order.updated_at.desc(), Order.id.desc())
        ).all()
    )
    return _render_pos(
        request,
        "pos/drafts.html",
        user,
        active_nav="drafts",
        context={"drafts": drafts, "submission_token": generate_submission_token()},
    )


@router.post("/drafts/new")
def new_draft(
    _: None = Depends(require_csrf),
    order_type: str = Form("DINE_IN"),
    customer_name: str = Form(""),
    special_instructions: str = Form(""),
    submission_token: str = Form(""),
    user: Employee = Depends(require_permission("orders.create")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Create a new DRAFT order with duplicate-submission protection."""
    if not consume_submission_token(submission_token.strip() or None):
        return _pos_redirect(err="Duplicate draft submission ignored.")

    try:
        order = create_draft_order(
            db,
            cashier_id=user.id,
            order_type=order_type.strip(),
            customer_name=customer_name,
            special_instructions=special_instructions,
        )
    except PosError as exc:
        return _pos_redirect(err=str(exc))

    return _pos_redirect(order.id, msg="New draft order created")


@router.post("/cart/add")
def cart_add(
    _: None = Depends(require_csrf),
    product_id: str = Form(""),
    quantity: str = Form("1"),
    order_id: str = Form(""),
    special_instructions: str = Form(""),
    user: Employee = Depends(require_permission("orders.create")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Add an active product to the cashier's draft cart."""
    target_order_id = int(order_id.strip()) if order_id.strip().isdigit() else None

    if not product_id.strip().isdigit():
        return _pos_redirect(target_order_id, err="Invalid product selected.")
    try:
        parsed_qty = int(quantity.strip())
    except ValueError:
        return _pos_redirect(target_order_id, err="Quantity must be a positive integer.")

    try:
        order = add_product_to_draft(
            db,
            cashier_id=user.id,
            product_id=int(product_id.strip()),
            quantity=parsed_qty,
            order_id=target_order_id,
            special_instructions=special_instructions,
        )
    except PosPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except PosError as exc:
        return _pos_redirect(target_order_id, err=str(exc))

    return _pos_redirect(order.id, msg="Item added to cart")


@router.post("/cart/update")
def cart_update(
    _: None = Depends(require_csrf),
    order_id: str = Form(""),
    item_id: str = Form(""),
    quantity: str = Form(""),
    action: str = Form("set"),
    user: Employee = Depends(require_permission("orders.create")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Update cart item quantity (direct set, increment, or decrement)."""
    if not order_id.strip().isdigit() or not item_id.strip().isdigit():
        return _pos_redirect(err="Invalid order or cart item.")

    oid = int(order_id.strip())
    iid = int(item_id.strip())

    try:
        draft = get_owned_draft(db, oid, user.id)
        item = next((i for i in draft.items if i.id == iid), None)
        if item is None:
            return _pos_redirect(oid, err="Cart item not found.")

        if action == "inc":
            new_qty = item.quantity + 1
        elif action == "dec":
            new_qty = item.quantity - 1
        else:
            try:
                new_qty = int(quantity.strip())
            except ValueError:
                return _pos_redirect(oid, err="Quantity must be a positive integer.")
            if new_qty <= 0:
                return _pos_redirect(oid, err="Quantity must be a positive integer.")

        update_draft_item_quantity(
            db,
            cashier_id=user.id,
            order_id=oid,
            item_id=iid,
            quantity=new_qty,
        )
    except PosPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except PosError as exc:
        return _pos_redirect(oid, err=str(exc))

    return _pos_redirect(oid, msg="Cart updated")


@router.post("/cart/remove")
def cart_remove(
    _: None = Depends(require_csrf),
    order_id: str = Form(""),
    item_id: str = Form(""),
    user: Employee = Depends(require_permission("orders.create")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Remove an item from the draft cart."""
    if not order_id.strip().isdigit() or not item_id.strip().isdigit():
        return _pos_redirect(err="Invalid order or cart item.")

    oid = int(order_id.strip())
    try:
        remove_draft_item(
            db,
            cashier_id=user.id,
            order_id=oid,
            item_id=int(item_id.strip()),
        )
    except PosPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except PosError as exc:
        return _pos_redirect(oid, err=str(exc))

    return _pos_redirect(oid, msg="Item removed")


@router.post("/cart/clear")
def cart_clear(
    _: None = Depends(require_csrf),
    order_id: str = Form(""),
    user: Employee = Depends(require_permission("orders.create")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Clear all items from the draft cart."""
    if not order_id.strip().isdigit():
        return _pos_redirect(err="Invalid draft order.")

    oid = int(order_id.strip())
    try:
        clear_draft_cart(db, cashier_id=user.id, order_id=oid)
    except PosPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except PosError as exc:
        return _pos_redirect(oid, err=str(exc))

    return _pos_redirect(oid, msg="Cart cleared")


@router.post("/orders/{order_id}/details")
def save_draft_details(
    order_id: int,
    _: None = Depends(require_csrf),
    order_type: str = Form("DINE_IN"),
    customer_name: str = Form(""),
    special_instructions: str = Form(""),
    user: Employee = Depends(require_permission("orders.create")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Update draft order type, optional customer name, and special instructions."""
    try:
        update_draft_details(
            db,
            cashier_id=user.id,
            order_id=order_id,
            order_type=order_type.strip(),
            customer_name=customer_name,
            special_instructions=special_instructions,
        )
    except PosPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except PosError as exc:
        return _pos_redirect(order_id, err=str(exc))

    return _pos_redirect(order_id, msg="Draft details saved")


@router.post("/orders/{order_id}/submit")
def submit_order_to_kitchen(
    order_id: int,
    _: None = Depends(require_csrf),
    user: Employee = Depends(require_permission("orders.create")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Submit a non-empty DRAFT order to the kitchen (DRAFT -> SUBMITTED)."""
    try:
        order = submit_draft_to_kitchen(db, cashier_id=user.id, order_id=order_id)
    except PosPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except PosError as exc:
        return _pos_redirect(order_id, err=str(exc))

    return RedirectResponse(
        url=f"/pos/orders/{order.id}?msg=Order+submitted+to+kitchen",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.get("/orders", response_class=HTMLResponse)
def cashier_order_history(
    request: Request,
    order_number: str = "",
    status_filter: str = "",
    start_date: str = "",
    end_date: str = "",
    user: Employee = Depends(require_permission("orders.view_all")),
    db: Session = Depends(get_db),
) -> Response:
    """View historical orders created by all cashiers with filters."""
    stmt = select(Order).order_by(Order.created_at.desc())

    cleaned_num = order_number.strip()
    if cleaned_num:
        stmt = stmt.where(Order.order_number.ilike(f"%{cleaned_num}%"))

    if status_filter in {"DRAFT", "SUBMITTED", "PREPARING", "READY", "COMPLETED", "CANCELLED"}:
        stmt = stmt.where(Order.status == status_filter)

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
    creator_ids = {o.created_by for o in orders}
    creators = (
        {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(creator_ids))).all()}
        if creator_ids
        else {}
    )

    return _render_pos(
        request,
        "pos/orders/list.html",
        user,
        active_nav="pos_orders",
        context={
            "orders": orders,
            "creators": creators,
            "order_number": cleaned_num,
            "status_filter": status_filter,
            "start_date": start_date,
            "end_date": end_date,
            "error": date_error,
        },
        status_code=422 if date_error else 200,
    )


@router.get("/orders/{order_id}", response_class=HTMLResponse)
def cashier_order_detail(
    order_id: int,
    request: Request,
    user: Employee = Depends(require_permission("orders.view_all")),
    db: Session = Depends(get_db),
) -> Response:
    """View order details, item price snapshots, and activity log."""
    order = db.scalar(
        select(Order)
        .options(
            selectinload(Order.items),
            selectinload(Order.activity_logs),
        )
        .where(Order.id == order_id)
    )
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")

    actor_ids = {order.created_by}
    for log in order.activity_logs:
        if log.actor_id:
            actor_ids.add(log.actor_id)
    actors = {
        e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(actor_ids))).all()
    }

    return _render_pos(
        request,
        "pos/orders/detail.html",
        user,
        active_nav="pos_orders",
        context={"order": order, "actors": actors},
    )
