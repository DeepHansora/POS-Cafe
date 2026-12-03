"""Comprehensive tests for Cashier POS, Cart, Draft Orders, and Kitchen Submission (Phase 4)."""

from decimal import Decimal
import re

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings
from app.core.security import hash_password, login_rate_limiter
from app.database.connection import get_db
from app.database.seed import seed_database
from app.main import app
from app.models import Base, Category, Employee, Order, OrderActivityLog, OrderItem, Product, Role


@pytest.fixture()
def pos_client():
    """Provide a TestClient with an isolated in-memory SQLite database seeded for POS tests."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    with TestingSession() as db:
        seed_database(db, settings=get_settings())
        roles = {r.name: r for r in db.scalars(select(Role)).all()}

        cashier1 = Employee(
            username="pos_cashier1",
            email="pos_cashier1@poscafe.local",
            full_name="Cashier One",
            password_hash=hash_password("CashierPass123!"),
            is_active=True,
        )
        cashier1.roles.append(roles["CASHIER"])

        cashier2 = Employee(
            username="pos_cashier2",
            email="pos_cashier2@poscafe.local",
            full_name="Cashier Two",
            password_hash=hash_password("CashierPass123!"),
            is_active=True,
        )
        cashier2.roles.append(roles["CASHIER"])

        kitchen = Employee(
            username="pos_kitchen",
            email="pos_kitchen@poscafe.local",
            full_name="Kitchen Staff",
            password_hash=hash_password("KitchenPass123!"),
            is_active=True,
        )
        kitchen.roles.append(roles["KITCHEN"])

        # Add an inactive product & inactive category to verify filtering
        coffee_cat = db.scalar(select(Category).where(Category.name == "Coffee"))
        assert coffee_cat is not None
        inactive_prod = Product(
            category_id=coffee_cat.id,
            name="Secret Inactive Latte",
            price=Decimal("999.00"),
            is_active=False,
        )
        inactive_cat = Category(name="Archived Category", is_active=False)
        db.add_all([cashier1, cashier2, kitchen, inactive_prod, inactive_cat])
        db.flush()
        db.add(
            Product(
                category_id=inactive_cat.id,
                name="Hidden Archived Item",
                price=Decimal("50.00"),
                is_active=True,
            )
        )
        db.commit()

    def _override_get_db():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_get_db
    login_rate_limiter.clear_all()

    with TestClient(app) as client:
        yield client, TestingSession

    app.dependency_overrides.clear()
    login_rate_limiter.clear_all()
    Base.metadata.drop_all(engine)
    engine.dispose()


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def _extract_submission_token(html: str) -> str:
    match = re.search(r'name="submission_token"\s+value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def _login(client: TestClient, username: str, password: str) -> None:
    page = client.get("/login")
    csrf = _extract_csrf(page.text)
    resp = client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert resp.status_code == 303


def _get_pos_csrf(client: TestClient) -> str:
    resp = client.get("/pos")
    assert resp.status_code == 200
    return _extract_csrf(resp.text)


def test_pos_catalogue_visibility_search_and_category_filter(pos_client) -> None:
    client, TestingSession = pos_client
    _login(client, "pos_cashier1", "CashierPass123!")

    resp = client.get("/pos")
    assert resp.status_code == 200
    assert "Espresso" in resp.text
    assert "Secret Inactive Latte" not in resp.text
    assert "Hidden Archived Item" not in resp.text
    assert "<script" not in resp.text.lower()

    # Search filter
    search = client.get("/pos?q=Cappuccino")
    assert search.status_code == 200
    assert "Cappuccino" in search.text
    assert "Butter Croissant" not in search.text

    # Category filter
    with TestingSession() as db:
        bakery = db.scalar(select(Category).where(Category.name == "Pastries & Bakery"))
        assert bakery is not None
        bakery_id = bakery.id

    cat_resp = client.get(f"/pos?category_id={bakery_id}")
    assert cat_resp.status_code == 200
    assert "Butter Croissant" in cat_resp.text
    assert "Espresso" not in cat_resp.text


def test_cart_add_update_remove_clear_and_decimal_accuracy(pos_client) -> None:
    client, TestingSession = pos_client
    _login(client, "pos_cashier1", "CashierPass123!")
    csrf = _get_pos_csrf(client)

    with TestingSession() as db:
        espresso = db.scalar(select(Product).where(Product.name == "Espresso"))  # 110.00
        muffin = db.scalar(select(Product).where(Product.name == "Blueberry Muffin"))  # 135.00
        assert espresso and muffin
        espresso_id, muffin_id = espresso.id, muffin.id

    # Add 2 Espresso (2 * 110.00 = 220.00)
    r1 = client.post(
        "/pos/cart/add",
        data={"product_id": str(espresso_id), "quantity": "2", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert r1.status_code == 303

    with TestingSession() as db:
        draft = db.scalar(select(Order).where(Order.status == "DRAFT"))
        assert draft is not None
        assert draft.subtotal == Decimal("220.00")
        assert draft.gst_percent == Decimal("5.00")
        assert draft.gst_amount == Decimal("11.00")
        assert draft.final_total == Decimal("231.00")
        draft_id = draft.id
        item_id = draft.items[0].id

    # Increment quantity -> 3 Espresso (330.00 + 16.50 = 346.50)
    client.post(
        "/pos/cart/update",
        data={"order_id": str(draft_id), "item_id": str(item_id), "action": "inc", "csrf_token": csrf},
        follow_redirects=False,
    )
    # Add 1 Muffin (135.00) -> subtotal = 465.00, gst = 23.25, total = 488.25
    client.post(
        "/pos/cart/add",
        data={"order_id": str(draft_id), "product_id": str(muffin_id), "quantity": "1", "csrf_token": csrf},
        follow_redirects=False,
    )

    with TestingSession() as db:
        draft = db.get(Order, draft_id)
        assert draft is not None
        assert draft.subtotal == Decimal("465.00")
        assert draft.gst_amount == Decimal("23.25")
        assert draft.final_total == Decimal("488.25")
        assert sum(i.line_total for i in draft.items) == draft.final_total

    # Remove Espresso item
    client.post(
        "/pos/cart/remove",
        data={"order_id": str(draft_id), "item_id": str(item_id), "csrf_token": csrf},
        follow_redirects=False,
    )
    with TestingSession() as db:
        draft = db.get(Order, draft_id)
        assert draft is not None
        assert len(draft.items) == 1
        assert draft.subtotal == Decimal("135.00")

    # Clear cart
    client.post("/pos/cart/clear", data={"order_id": str(draft_id), "csrf_token": csrf}, follow_redirects=False)
    with TestingSession() as db:
        draft = db.get(Order, draft_id)
        assert draft is not None
        assert len(draft.items) == 0
        assert draft.subtotal == Decimal("0.00")
        assert draft.final_total == Decimal("0.00")


def test_invalid_quantities_and_inactive_product_rejected(pos_client) -> None:
    client, TestingSession = pos_client
    _login(client, "pos_cashier1", "CashierPass123!")
    csrf = _get_pos_csrf(client)

    with TestingSession() as db:
        espresso = db.scalar(select(Product).where(Product.name == "Espresso"))
        inactive = db.scalar(select(Product).where(Product.name == "Secret Inactive Latte"))
        assert espresso and inactive
        espresso_id, inactive_id = espresso.id, inactive.id

    for bad_qty in ("0", "-3", "abc"):
        resp = client.post(
            "/pos/cart/add",
            data={"product_id": str(espresso_id), "quantity": bad_qty, "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert "err=" in resp.headers["location"]

    inact_resp = client.post(
        "/pos/cart/add",
        data={"product_id": str(inactive_id), "quantity": "1", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert inact_resp.status_code == 303
    assert "unavailable" in inact_resp.headers["location"].lower()


def test_draft_editing_empty_submission_rejection_and_kitchen_submit(pos_client) -> None:
    client, TestingSession = pos_client
    _login(client, "pos_cashier1", "CashierPass123!")
    pos_page = client.get("/pos")
    csrf = _extract_csrf(pos_page.text)
    sub_tok = _extract_submission_token(pos_page.text)

    # Create takeaway draft
    create_resp = client.post(
        "/pos/drafts/new",
        data={"order_type": "TAKEAWAY", "customer_name": "Aarav", "submission_token": sub_tok, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert create_resp.status_code == 303

    # Duplicate submission with same submission_token must NOT create a second draft
    dup_resp = client.post(
        "/pos/drafts/new",
        data={"order_type": "TAKEAWAY", "customer_name": "Aarav", "submission_token": sub_tok, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert dup_resp.status_code == 303
    assert "duplicate" in dup_resp.headers["location"].lower()

    with TestingSession() as db:
        drafts = db.scalars(select(Order).where(Order.status == "DRAFT")).all()
        assert len(drafts) == 1
        draft_id = drafts[0].id

    # Empty draft submission rejected
    empty_sub = client.post(
        f"/pos/orders/{draft_id}/submit",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert empty_sub.status_code == 303
    assert "empty" in empty_sub.headers["location"].lower()

    # Add item and update draft details
    with TestingSession() as db:
        latte = db.scalar(select(Product).where(Product.name == "Iced Latte"))
        assert latte is not None
        latte_id = latte.id

    client.post(
        "/pos/cart/add",
        data={"order_id": str(draft_id), "product_id": str(latte_id), "quantity": "2", "csrf_token": csrf},
        follow_redirects=False,
    )
    client.post(
        f"/pos/orders/{draft_id}/details",
        data={"order_type": "DINE_IN", "customer_name": "Meera", "special_instructions": "Less ice", "csrf_token": csrf},
        follow_redirects=False,
    )

    # Submit to kitchen
    sub_resp = client.post(
        f"/pos/orders/{draft_id}/submit",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert sub_resp.status_code == 303
    assert sub_resp.headers["location"].startswith(f"/pos/orders/{draft_id}")

    # Verify DB state & activity log
    with TestingSession() as db:
        order = db.get(Order, draft_id)
        assert order is not None
        assert order.status == "SUBMITTED"
        assert order.order_type == "DINE_IN"
        assert order.customer_name == "Meera"
        assert order.submitted_at is not None
        logs = db.scalars(select(OrderActivityLog).where(OrderActivityLog.order_id == order.id)).all()
        assert any(l.action == "SUBMITTED" and l.to_status == "SUBMITTED" for l in logs)

        # Change catalog price AFTER submission -> historical snapshot must remain unchanged!
        latte = db.get(Product, latte_id)
        assert latte is not None
        latte.price = Decimal("999.00")
        db.commit()

    # Submitted order cannot be edited
    edit_after = client.post(
        "/pos/cart/add",
        data={"order_id": str(draft_id), "product_id": str(latte_id), "quantity": "1", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert edit_after.status_code == 303
    assert "cannot+be+edited" in edit_after.headers["location"].lower()

    detail = client.get(f"/pos/orders/{draft_id}")
    assert detail.status_code == 200
    assert "180.00" in detail.text
    assert "999.00" not in detail.text


def test_order_history_across_cashiers_and_idor_protection(pos_client) -> None:
    client, TestingSession = pos_client

    # Cashier 1 creates a draft and submits an order
    _login(client, "pos_cashier1", "CashierPass123!")
    csrf1 = _get_pos_csrf(client)
    with TestingSession() as db:
        espresso = db.scalar(select(Product).where(Product.name == "Espresso"))
        assert espresso is not None
        espresso_id = espresso.id

    client.post("/pos/cart/add", data={"product_id": str(espresso_id), "quantity": "1", "csrf_token": csrf1}, follow_redirects=False)
    with TestingSession() as db:
        c1_draft = db.scalar(select(Order).where(Order.status == "DRAFT"))
        assert c1_draft is not None
        c1_draft_id = c1_draft.id
        c1_order_num = c1_draft.order_number

    # Cashier 2 CANNOT edit or view Cashier 1's DRAFT via ?order_id=... (IDOR protection -> 403)
    _login(client, "pos_cashier2", "CashierPass123!")
    csrf2 = _get_pos_csrf(client)
    assert client.get(f"/pos?order_id={c1_draft_id}").status_code == 403
    assert client.post(
        "/pos/cart/add",
        data={"order_id": str(c1_draft_id), "product_id": str(espresso_id), "quantity": "1", "csrf_token": csrf2},
    ).status_code == 403
    assert client.post(f"/pos/orders/{c1_draft_id}/submit", data={"csrf_token": csrf2}).status_code == 403

    # Cashier 2 CAN view all orders in /pos/orders (cross-cashier order history)
    hist = client.get(f"/pos/orders?order_number={c1_order_num}")
    assert hist.status_code == 200
    assert c1_order_num in hist.text
    assert "Cashier One" in hist.text


def test_pos_permissions_and_csrf_enforced(pos_client) -> None:
    client, _ = pos_client

    # Unauthenticated redirected/401
    assert client.get("/pos", follow_redirects=False).status_code == 401

    # Kitchen logging into /pos/login is blocked from POS (403)
    csrf = _extract_csrf(client.get("/pos/login").text)
    client.post(
        "/pos/login",
        data={"username": "pos_kitchen", "password": "KitchenPass123!", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert client.get("/pos").status_code == 403
    assert client.get("/pos/orders").status_code == 403

    # Admin logging into /pos/login is blocked from /pos (403, has no pos.use)
    settings = get_settings()
    client.post(
        "/pos/login",
        data={"username": settings.ADMIN_USERNAME, "password": settings.ADMIN_PASSWORD or "", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert client.get("/pos").status_code == 403

    # Cashier POST without CSRF -> 403
    _login(client, "pos_cashier1", "CashierPass123!")
    assert client.post("/pos/drafts/new", data={"order_type": "DINE_IN"}).status_code == 403
