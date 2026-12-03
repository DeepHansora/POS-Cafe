"""Comprehensive tests for the Admin Portal (Phase 3)."""

from datetime import datetime, timedelta, timezone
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
from app.models import (
    Base,
    CafeSettings,
    Category,
    Employee,
    Order,
    OrderActivityLog,
    OrderItem,
    Payment,
    Permission,
    Product,
    Refund,
    Role,
)


@pytest.fixture()
def admin_client():
    """Provide a TestClient with an isolated in-memory SQLite database seeded for Admin tests."""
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
            username="cashier_test",
            email="cashier_test@poscafe.local",
            full_name="Cashier Test",
            password_hash=hash_password("CashierPass123!"),
            is_active=True,
        )
        cashier.roles.append(roles["CASHIER"])

        kitchen = Employee(
            username="kitchen_test",
            email="kitchen_test@poscafe.local",
            full_name="Kitchen Test",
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
    assert match is not None, "csrf_token hidden input not found"
    return match.group(1)


def _login(client: TestClient, username: str, password: str) -> None:
    login_page = client.get("/login")
    csrf = _extract_csrf(login_page.text)
    resp = client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert resp.status_code == 303


def _get_csrf(client: TestClient, path: str = "/admin/dashboard") -> str:
    resp = client.get(path)
    assert resp.status_code == 200
    return _extract_csrf(resp.text)


def test_admin_dashboard_metrics_and_revenue_filtering(admin_client) -> None:
    client, TestingSession = admin_client
    settings = get_settings()

    with TestingSession() as db:
        admin = db.scalar(select(Employee).where(Employee.username == settings.ADMIN_USERNAME))
        product = db.scalar(select(Product))
        assert admin and product

        # 1. Eligible completed + paid order -> counted in revenue
        o1 = Order(
            order_number="ORD-DASH-1",
            order_type="DINE_IN",
            status="COMPLETED",
            subtotal=Decimal("200.00"),
            final_total=Decimal("210.00"),
            created_by=admin.id,
        )
        # 2. Cancelled + paid order -> NOT counted in revenue
        o2 = Order(
            order_number="ORD-DASH-2",
            order_type="TAKEAWAY",
            status="CANCELLED",
            cancellation_reason="Customer cancelled",
            subtotal=Decimal("500.00"),
            final_total=Decimal("525.00"),
            created_by=admin.id,
        )
        # 3. Pending kitchen order
        o3 = Order(
            order_number="ORD-DASH-3",
            order_type="DINE_IN",
            status="SUBMITTED",
            subtotal=Decimal("100.00"),
            final_total=Decimal("105.00"),
            created_by=admin.id,
        )
        db.add_all([o1, o2, o3])
        db.flush()

        db.add(
            Payment(
                order_id=o1.id,
                method="CASH",
                status="PAID",
                amount=Decimal("210.00"),
                cash_received=Decimal("250.00"),
                change_amount=Decimal("40.00"),
                idempotency_key="dash-pay-1",
                processed_by=admin.id,
            )
        )
        db.add(
            Payment(
                order_id=o2.id,
                method="UPI_QR",
                status="PAID",
                amount=Decimal("525.00"),
                idempotency_key="dash-pay-2",
                processed_by=admin.id,
            )
        )
        db.commit()

    _login(client, settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 200
    assert "210.00" in resp.text
    assert "525.00" in resp.text  # shown in recent payments table, not in revenue card
    assert "ORD-DASH-1" in resp.text


def test_product_crud_filtering_and_validation(admin_client) -> None:
    client, TestingSession = admin_client
    settings = get_settings()
    _login(client, settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")

    with TestingSession() as db:
        cat = db.scalar(select(Category).where(Category.name == "Coffee"))
        assert cat is not None
        cat_id = cat.id

    csrf = _get_csrf(client, "/admin/products/new")
    # Invalid negative price
    bad = client.post(
        "/admin/products/new",
        data={"name": "Bad Drink", "category_id": str(cat_id), "price": "-10.00", "csrf_token": csrf},
    )
    assert bad.status_code == 422

    # Valid creation
    ok = client.post(
        "/admin/products/new",
        data={"name": "Mocha", "category_id": str(cat_id), "price": "195.50", "description": "Rich mocha", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert ok.status_code == 303

    # Search & filter
    search = client.get("/admin/products?q=Mocha")
    assert search.status_code == 200
    assert "Mocha" in search.text

    with TestingSession() as db:
        mocha = db.scalar(select(Product).where(Product.name == "Mocha"))
        assert mocha is not None
        assert mocha.price == Decimal("195.50")
        mocha_id = mocha.id

    # Edit
    edit_resp = client.post(
        f"/admin/products/{mocha_id}/edit",
        data={"name": "Iced Mocha", "category_id": str(cat_id), "price": "205.00", "description": "Cold", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert edit_resp.status_code == 303

    # Toggle active status
    toggle_resp = client.post(f"/admin/products/{mocha_id}/toggle", data={"csrf_token": csrf}, follow_redirects=False)
    assert toggle_resp.status_code == 303

    with TestingSession() as db:
        mocha = db.get(Product, mocha_id)
        assert mocha is not None
        assert mocha.name == "Iced Mocha"
        assert mocha.is_active is False


def test_category_crud_and_duplicate_prevention(admin_client) -> None:
    client, TestingSession = admin_client
    settings = get_settings()
    _login(client, settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")

    csrf = _get_csrf(client, "/admin/categories/new")
    # Duplicate name
    dup = client.post(
        "/admin/categories/new",
        data={"name": "Coffee", "display_order": "1", "csrf_token": csrf},
    )
    assert dup.status_code == 422

    # Create
    ok = client.post(
        "/admin/categories/new",
        data={"name": "Desserts", "display_order": "5", "description": "Sweet treats", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert ok.status_code == 303

    with TestingSession() as db:
        cat = db.scalar(select(Category).where(Category.name == "Desserts"))
        assert cat is not None
        cat_id = cat.id

    # Edit & toggle
    assert client.post(
        f"/admin/categories/{cat_id}/edit",
        data={"name": "Artisan Desserts", "display_order": "6", "csrf_token": csrf},
        follow_redirects=False,
    ).status_code == 303
    assert client.post(
        f"/admin/categories/{cat_id}/toggle",
        data={"csrf_token": csrf},
        follow_redirects=False,
    ).status_code == 303

    with TestingSession() as db:
        cat = db.get(Category, cat_id)
        assert cat is not None
        assert cat.name == "Artisan Desserts"
        assert cat.is_active is False


def test_employee_crud_password_reset_and_last_admin_protection(admin_client) -> None:
    client, TestingSession = admin_client
    settings = get_settings()
    _login(client, settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")

    with TestingSession() as db:
        admin = db.scalar(select(Employee).where(Employee.username == settings.ADMIN_USERNAME))
        cashier_role = db.scalar(select(Role).where(Role.name == "CASHIER"))
        kitchen_role = db.scalar(select(Role).where(Role.name == "KITCHEN"))
        assert admin and cashier_role and kitchen_role
        admin_id = admin.id
        cashier_role_id = cashier_role.id
        kitchen_role_id = kitchen_role.id

    csrf = _get_csrf(client, "/admin/employees/new")

    # Cannot deactivate own account (also last active admin)
    self_toggle = client.post(
        f"/admin/employees/{admin_id}/toggle",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert self_toggle.status_code == 303
    assert "cannot+deactivate+your+own+account" in self_toggle.headers["location"].lower()

    # Cannot strip ADMIN role from last active admin via edit
    strip_admin = client.post(
        f"/admin/employees/{admin_id}/edit",
        data={
            "username": settings.ADMIN_USERNAME,
            "email": settings.ADMIN_EMAIL,
            "full_name": settings.ADMIN_FULL_NAME,
            "is_active": "on",
            "role_ids": [str(cashier_role_id)],
            "csrf_token": csrf,
        },
    )
    assert strip_admin.status_code == 422

    # Create employee with multiple roles
    create_resp = client.post(
        "/admin/employees/new",
        data={
            "username": "staff_multi",
            "email": "staff_multi@poscafe.local",
            "full_name": "Multi Staff",
            "password": "StrongPassword123!",
            "role_ids": [str(cashier_role_id), str(kitchen_role_id)],
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert create_resp.status_code == 303

    with TestingSession() as db:
        emp = db.scalar(select(Employee).where(Employee.username == "staff_multi"))
        assert emp is not None
        assert len(emp.roles) == 2
        emp_id = emp.id
        old_ver = emp.token_version

    # Reset password -> increments token_version
    edit_resp = client.post(
        f"/admin/employees/{emp_id}/edit",
        data={
            "username": "staff_multi",
            "email": "staff_multi@poscafe.local",
            "full_name": "Multi Staff Updated",
            "new_password": "NewPassword456!",
            "is_active": "on",
            "role_ids": [str(cashier_role_id)],
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert edit_resp.status_code == 303

    with TestingSession() as db:
        emp = db.get(Employee, emp_id)
        assert emp is not None
        assert emp.token_version == old_ver + 1
        assert emp.full_name == "Multi Staff Updated"


def test_role_and_permission_management_protects_last_admin(admin_client) -> None:
    client, TestingSession = admin_client
    settings = get_settings()
    _login(client, settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")

    csrf = _get_csrf(client, "/admin/roles")

    # Create custom role
    create_role = client.post(
        "/admin/roles/new",
        data={"name": "Shift Lead", "description": "Floor supervisor", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert create_role.status_code == 303

    with TestingSession() as db:
        admin_role = db.scalar(select(Role).where(Role.name == "ADMIN"))
        custom_role = db.scalar(select(Role).where(Role.name == "SHIFT_LEAD"))
        pos_perm = db.scalar(select(Permission).where(Permission.code == "pos.use"))
        assert admin_role and custom_role and pos_perm
        admin_role_id = admin_role.id
        custom_role_id = custom_role.id
        pos_perm_id = pos_perm.id

    # Assign permission to custom role
    assign_ok = client.post(
        f"/admin/roles/{custom_role_id}/permissions",
        data={"permission_ids": [str(pos_perm_id)], "csrf_token": csrf},
        follow_redirects=False,
    )
    assert assign_ok.status_code == 303

    # Removing admin permissions from ADMIN role when no other admin exists must fail (422)
    remove_admin_perms = client.post(
        f"/admin/roles/{admin_role_id}/permissions",
        data={"permission_ids": [str(pos_perm_id)], "csrf_token": csrf},
    )
    assert remove_admin_perms.status_code == 422


def test_orders_payments_and_refund_validation(admin_client) -> None:
    client, TestingSession = admin_client
    settings = get_settings()

    with TestingSession() as db:
        admin = db.scalar(select(Employee).where(Employee.username == settings.ADMIN_USERNAME))
        product = db.scalar(select(Product))
        assert admin and product

        order = Order(
            order_number="ORD-REF-1",
            order_type="TAKEAWAY",
            status="COMPLETED",
            subtotal=Decimal("200.00"),
            final_total=Decimal("210.00"),
            created_by=admin.id,
        )
        db.add(order)
        db.flush()
        db.add(
            OrderItem(
                order_id=order.id,
                product_id=product.id,
                product_name_snapshot=product.name,
                unit_price_snapshot=Decimal("200.00"),
                quantity=1,
                line_subtotal=Decimal("200.00"),
                line_total=Decimal("210.00"),
            )
        )
        cash_pay = Payment(
            order_id=order.id,
            method="CASH",
            status="PAID",
            amount=Decimal("210.00"),
            cash_received=Decimal("210.00"),
            change_amount=Decimal("0.00"),
            idempotency_key="ref-cash-1",
            processed_by=admin.id,
        )
        rzp_pay = Payment(
            order_id=order.id,
            method="RAZORPAY",
            status="PAID",
            amount=Decimal("100.00"),
            razorpay_payment_link_id="plink_test_1",
            idempotency_key="ref-rzp-1",
            processed_by=admin.id,
        )
        db.add_all([cash_pay, rzp_pay])
        db.add(OrderActivityLog(order_id=order.id, actor_id=admin.id, action="COMPLETED"))
        db.commit()
        order_id = order.id
        cash_pay_id = cash_pay.id
        rzp_pay_id = rzp_pay.id

    _login(client, settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")

    assert client.get("/admin/orders?status_filter=COMPLETED&order_type=TAKEAWAY").status_code == 200
    detail = client.get(f"/admin/orders/{order_id}")
    assert detail.status_code == 200
    assert "ORD-REF-1" in detail.text
    assert client.get("/admin/payments?method=CASH").status_code == 200

    csrf = _get_csrf(client, "/admin/refunds")

    # Over-refund rejected
    over = client.post(
        "/admin/refunds/new",
        data={"payment_id": str(cash_pay_id), "amount": "300.00", "reason": "Too much", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert over.status_code == 303
    assert "exceeds" in over.headers["location"].lower()

    # Partial refund -> PARTIALLY_REFUNDED
    partial = client.post(
        "/admin/refunds/new",
        data={"payment_id": str(cash_pay_id), "amount": "100.00", "reason": "Item missing", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert partial.status_code == 303

    with TestingSession() as db:
        p = db.get(Payment, cash_pay_id)
        assert p is not None and p.status == "PARTIALLY_REFUNDED"

    # Remaining refund -> REFUNDED
    full = client.post(
        "/admin/refunds/new",
        data={"payment_id": str(cash_pay_id), "amount": "110.00", "reason": "Remaining", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert full.status_code == 303

    with TestingSession() as db:
        p = db.get(Payment, cash_pay_id)
        assert p is not None and p.status == "REFUNDED"

    # Razorpay refund boundary: never fakes external success
    rzp_resp = client.post(
        "/admin/refunds/new",
        data={"payment_id": str(rzp_pay_id), "amount": "50.00", "reason": "Test RZP", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert rzp_resp.status_code == 303
    assert "not+yet+enabled" in rzp_resp.headers["location"].lower()
    with TestingSession() as db:
        rzp_p = db.get(Payment, rzp_pay_id)
        assert rzp_p is not None and rzp_p.status == "PAID"


def test_cafe_settings_updates(admin_client) -> None:
    client, TestingSession = admin_client
    settings = get_settings()
    _login(client, settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")

    csrf = _get_csrf(client, "/admin/settings")
    bad = client.post(
        "/admin/settings",
        data={"gst_percent": "120.00", "max_discount_percent": "20.00", "csrf_token": csrf},
    )
    assert bad.status_code == 422

    ok = client.post(
        "/admin/settings",
        data={"gst_percent": "12.00", "max_discount_percent": "15.00", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert ok.status_code == 303

    with TestingSession() as db:
        cs = db.get(CafeSettings, 1)
        assert cs is not None
        assert cs.gst_percent == Decimal("12.00")
        assert cs.max_discount_percent == Decimal("15.00")
        assert cs.updated_by is not None


def test_reports_daily_weekly_monthly_custom(admin_client) -> None:
    client, TestingSession = admin_client
    settings = get_settings()

    with TestingSession() as db:
        admin = db.scalar(select(Employee).where(Employee.username == settings.ADMIN_USERNAME))
        product = db.scalar(select(Product))
        assert admin and product

        o = Order(
            order_number="ORD-RPT-1",
            order_type="DINE_IN",
            status="COMPLETED",
            subtotal=Decimal("300.00"),
            final_total=Decimal("315.00"),
            created_by=admin.id,
        )
        db.add(o)
        db.flush()
        db.add(
            OrderItem(
                order_id=o.id,
                product_id=product.id,
                product_name_snapshot=product.name,
                unit_price_snapshot=Decimal("150.00"),
                quantity=2,
                line_subtotal=Decimal("300.00"),
                line_total=Decimal("315.00"),
            )
        )
        db.add(
            Payment(
                order_id=o.id,
                method="CASH",
                status="PAID",
                amount=Decimal("315.00"),
                cash_received=Decimal("350.00"),
                change_amount=Decimal("35.00"),
                idempotency_key="rpt-pay-1",
                processed_by=admin.id,
            )
        )
        db.commit()

    _login(client, settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")
    today = datetime.now(timezone.utc).date()
    yesterday = today - timedelta(days=1)

    for period in ("daily", "weekly", "monthly"):
        resp = client.get(f"/admin/reports?period={period}")
        assert resp.status_code == 200
        assert "315.00" in resp.text

    custom_ok = client.get(f"/admin/reports?period=custom&start_date={yesterday}&end_date={today}")
    assert custom_ok.status_code == 200
    assert "315.00" in custom_ok.text

    custom_bad = client.get(f"/admin/reports?period=custom&start_date={today}&end_date={yesterday}")
    assert custom_bad.status_code == 422


def test_admin_permissions_and_csrf_enforced(admin_client) -> None:
    client, _ = admin_client

    # Cashier logging into /admin/login is blocked from all admin routes (403)
    login_page = client.get("/admin/login")
    csrf = _extract_csrf(login_page.text)
    client.post(
        "/admin/login",
        data={"username": "cashier_test", "password": "CashierPass123!", "csrf_token": csrf},
        follow_redirects=False,
    )
    for path in ("/admin/dashboard", "/admin/reports", "/admin/products", "/admin/categories", "/admin/employees", "/admin/roles", "/admin/payments", "/admin/refunds", "/admin/settings"):
        assert client.get(path).status_code == 403

    # Kitchen logging into /admin/login is blocked from all admin routes (403)
    client.post(
        "/admin/login",
        data={"username": "kitchen_test", "password": "KitchenPass123!", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert client.get("/admin/dashboard").status_code == 403
    assert client.get("/admin/orders").status_code == 403

    # Admin POST without CSRF rejected with 403
    settings = get_settings()
    _login(client, settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")
    assert client.post("/admin/settings", data={"gst_percent": "5.00", "max_discount_percent": "20.00"}).status_code == 403
