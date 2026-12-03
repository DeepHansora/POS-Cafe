"""Regression tests for Cashier-to-Kitchen order flow and Kitchen portal."""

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
from app.models import Base, Employee, Order, OrderActivityLog, Product, Role


@pytest.fixture()
def kitchen_client():
    """Isolated TestClient with seeded Cashier and Kitchen users."""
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

        cashier = Employee(
            username="k_cashier",
            email="k_cashier@poscafe.local",
            full_name="Kitchen Test Cashier",
            password_hash=hash_password("CashierPass123!"),
            is_active=True,
        )
        cashier.roles.append(roles["CASHIER"])

        kitchen = Employee(
            username="k_chef",
            email="k_chef@poscafe.local",
            full_name="Kitchen Chef",
            password_hash=hash_password("KitchenPass123!"),
            is_active=True,
        )
        kitchen.roles.append(roles["KITCHEN"])

        db.add_all([cashier, kitchen])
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


def _portal_login(client: TestClient, login_path: str, username: str, password: str) -> None:
    page = client.get(login_path)
    assert page.status_code == 200
    csrf = _extract_csrf(page.text)
    resp = client.post(
        login_path,
        data={"username": username, "password": password, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert resp.status_code == 303


def test_cashier_submitted_order_appears_in_kitchen_to_cook_and_transitions(kitchen_client) -> None:
    """Create draft + submit as Cashier, then verify it appears in Kitchen To Cook and transitions."""
    client, TestingSession = kitchen_client

    # 1. Cashier logs in, creates a draft, adds product, and submits to kitchen
    _portal_login(client, "/pos/login", "k_cashier", "CashierPass123!")
    pos_csrf = _extract_csrf(client.get("/pos").text)

    with TestingSession() as db:
        latte = db.scalar(select(Product).where(Product.name == "Iced Latte"))
        assert latte is not None
        latte_id = latte.id

    client.post(
        "/pos/cart/add",
        data={"product_id": str(latte_id), "quantity": "2", "csrf_token": pos_csrf},
        follow_redirects=False,
    )

    with TestingSession() as db:
        draft = db.scalar(select(Order).where(Order.status == "DRAFT"))
        assert draft is not None
        order_id = draft.id
        order_number = draft.order_number

    client.post(
        f"/pos/orders/{order_id}/details",
        data={"order_type": "TAKEAWAY", "customer_name": "Riya", "special_instructions": "Extra ice", "csrf_token": pos_csrf},
        follow_redirects=False,
    )
    submit_resp = client.post(
        f"/pos/orders/{order_id}/submit",
        data={"csrf_token": pos_csrf},
        follow_redirects=False,
    )
    assert submit_resp.status_code == 303

    # 2. Kitchen logs in (same browser, independent session) and views /kitchen + /kitchen/to-cook
    _portal_login(client, "/kitchen/login", "k_chef", "KitchenPass123!")
    k_resp = client.get("/kitchen")
    assert k_resp.status_code == 200
    assert '<meta http-equiv="refresh" content="8">' in k_resp.text
    assert "<script" not in k_resp.text.lower()
    assert order_number in k_resp.text
    assert "Iced Latte" in k_resp.text
    assert "Extra ice" in k_resp.text

    to_cook_resp = client.get("/kitchen/to-cook")
    assert to_cook_resp.status_code == 200
    assert order_number in to_cook_resp.text

    # 3. Kitchen starts preparing -> PREPARING
    k_csrf = _extract_csrf(k_resp.text)
    start_resp = client.post(
        f"/kitchen/orders/{order_id}/start",
        data={"csrf_token": k_csrf},
        follow_redirects=False,
    )
    assert start_resp.status_code == 303

    with TestingSession() as db:
        order = db.get(Order, order_id)
        assert order is not None
        assert order.status == "PREPARING"
        assert order.preparing_at is not None

    # 4. Kitchen marks ready -> READY
    ready_resp = client.post(
        f"/kitchen/orders/{order_id}/ready",
        data={"csrf_token": k_csrf},
        follow_redirects=False,
    )
    assert ready_resp.status_code == 303

    with TestingSession() as db:
        order = db.get(Order, order_id)
        assert order is not None
        assert order.status == "READY"
        assert order.ready_at is not None
        actions = {
            log.action
            for log in db.scalars(select(OrderActivityLog).where(OrderActivityLog.order_id == order_id)).all()
        }
        assert {"CREATED", "SUBMITTED", "PREPARING_STARTED", "MARKED_READY"}.issubset(actions)


def test_kitchen_csrf_and_rbac_enforced(kitchen_client) -> None:
    client, _ = kitchen_client
    _portal_login(client, "/kitchen/login", "k_chef", "KitchenPass123!")

    # Missing CSRF rejected
    assert client.post("/kitchen/orders/1/start").status_code == 403
    assert client.post("/kitchen/orders/1/ready").status_code == 403
