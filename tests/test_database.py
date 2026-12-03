"""Isolated database schema, constraint, relationship, and seed tests."""

from datetime import datetime, timezone
from decimal import Decimal

import bcrypt
import pytest
from sqlalchemy import Numeric, create_engine, event, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.database.seed import ROLE_DEFINITIONS, seed_database
from app.models import (
    Base,
    CafeSettings,
    Category,
    Employee,
    Order,
    OrderActivityLog,
    OrderItem,
    Payment,
    PaymentWebhookEvent,
    Permission,
    Product,
    Refund,
    Role,
)

EXPECTED_TABLES = {
    "employees",
    "roles",
    "permissions",
    "employee_roles",
    "role_permissions",
    "categories",
    "products",
    "cafe_settings",
    "orders",
    "order_items",
    "payments",
    "refunds",
    "order_activity_logs",
    "payment_webhook_events",
}


@pytest.fixture()
def db_session() -> Session:
    """Create an isolated in-memory SQLite database with foreign keys enabled."""
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _test_settings() -> Settings:
    return Settings(
        APP_NAME="POS-Cafe-Test",
        APP_ENV="test",
        DEBUG=False,
        SECRET_KEY="test-secret-key",
        DATABASE_URL="sqlite:///:memory:",
        ADMIN_USERNAME="testadmin",
        ADMIN_EMAIL="testadmin@poscafe.local",
        ADMIN_FULL_NAME="Test Admin",
        ADMIN_PASSWORD="TestAdminPassword123!",
    )


def test_all_14_tables_registered_and_created(db_session: Session) -> None:
    assert set(Base.metadata.tables.keys()) == EXPECTED_TABLES
    inspector = inspect(db_session.get_bind())
    assert set(inspector.get_table_names()) == EXPECTED_TABLES


def test_numeric_column_types_and_precision(db_session: Session) -> None:
    assert isinstance(Product.__table__.c.price.type, Numeric)
    assert Product.__table__.c.price.type.precision == 10
    assert Product.__table__.c.price.type.scale == 2

    assert isinstance(CafeSettings.__table__.c.gst_percent.type, Numeric)
    assert CafeSettings.__table__.c.gst_percent.type.precision == 5
    assert CafeSettings.__table__.c.gst_percent.type.scale == 2

    cat = Category(name="Coffee")
    db_session.add(cat)
    db_session.flush()

    prod = Product(category_id=cat.id, name="Flat White", price=Decimal("175.55"))
    db_session.add(prod)
    db_session.commit()

    fetched = db_session.get(Product, prod.id)
    assert fetched is not None
    assert fetched.price == Decimal("175.55")
    assert isinstance(fetched.price, Decimal)


def test_seed_data_and_idempotency(db_session: Session) -> None:
    cfg = _test_settings()
    first = seed_database(db_session, settings=cfg)
    second = seed_database(db_session, settings=cfg)

    assert first == second
    assert first["roles"] == 3
    assert first["permissions"] == 19
    assert first["categories"] == 4
    assert first["products"] == 9

    roles = {r.name: r for r in db_session.scalars(select(Role)).all()}
    assert set(roles.keys()) == {"ADMIN", "CASHIER", "KITCHEN"}
    for role_name, (_, expected_perms) in ROLE_DEFINITIONS.items():
        assert {p.code for p in roles[role_name].permissions} == set(expected_perms)

    cafe_settings = db_session.get(CafeSettings, 1)
    assert cafe_settings is not None
    assert cafe_settings.gst_percent == Decimal("5.00")
    assert cafe_settings.max_discount_percent == Decimal("20.00")

    admin = db_session.scalar(select(Employee).where(Employee.username == "testadmin"))
    assert admin is not None
    assert admin.password_hash != "TestAdminPassword123!"
    assert bcrypt.checkpw(b"TestAdminPassword123!", admin.password_hash.encode("utf-8"))
    assert [r.name for r in admin.roles] == ["ADMIN"]


def test_employee_role_and_role_permission_relationships(db_session: Session) -> None:
    emp = Employee(
        username="cashier1",
        email="cashier1@poscafe.local",
        full_name="Cashier One",
        password_hash="hashed",
    )
    role = Role(name="CUSTOM_CASHIER", description="Custom")
    perm = Permission(code="custom.perm", description="Custom perm")
    role.permissions.append(perm)
    emp.roles.append(role)
    db_session.add(emp)
    db_session.commit()

    fetched = db_session.get(Employee, emp.id)
    assert fetched is not None
    assert [r.name for r in fetched.roles] == ["CUSTOM_CASHIER"]
    assert [p.code for p in fetched.roles[0].permissions] == ["custom.perm"]


def test_foreign_key_restrict_prevents_category_deletion(db_session: Session) -> None:
    cat = Category(name="Bakery")
    db_session.add(cat)
    db_session.flush()
    db_session.add(Product(category_id=cat.id, name="Croissant", price=Decimal("120.00")))
    db_session.commit()

    db_session.delete(cat)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_unique_constraints(db_session: Session) -> None:
    db_session.add(
        Employee(username="u1", email="u1@poscafe.local", full_name="U1", password_hash="h")
    )
    db_session.commit()

    db_session.add(
        Employee(username="u1", email="u2@poscafe.local", full_name="U2", password_hash="h")
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_cafe_settings_single_row_and_range_constraints(db_session: Session) -> None:
    db_session.add(CafeSettings(id=2, gst_percent=Decimal("5.00"), max_discount_percent=Decimal("20.00")))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    db_session.add(CafeSettings(id=1, gst_percent=Decimal("150.00"), max_discount_percent=Decimal("20.00")))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_cancellation_reason_required_constraint(db_session: Session) -> None:
    emp = Employee(username="c1", email="c1@poscafe.local", full_name="C1", password_hash="h")
    db_session.add(emp)
    db_session.commit()

    # Empty reason on CANCELLED order must fail
    db_session.add(
        Order(
            order_number="ORD-001",
            status="CANCELLED",
            cancellation_reason="   ",
            created_by=emp.id,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Non-empty reason on CANCELLED order succeeds
    order = Order(
        order_number="ORD-002",
        status="CANCELLED",
        cancellation_reason="Customer changed mind",
        created_by=emp.id,
        cancelled_by=emp.id,
        cancelled_at=datetime.now(timezone.utc),
    )
    db_session.add(order)
    db_session.commit()
    assert order.id is not None


def test_cash_payment_validation_constraints(db_session: Session) -> None:
    emp = Employee(username="c2", email="c2@poscafe.local", full_name="C2", password_hash="h")
    db_session.add(emp)
    db_session.flush()

    order = Order(order_number="ORD-003", status="DRAFT", created_by=emp.id, final_total=Decimal("200.00"))
    db_session.add(order)
    db_session.commit()

    # Cash received < amount must fail
    db_session.add(
        Payment(
            order_id=order.id,
            method="CASH",
            status="PAID",
            amount=Decimal("200.00"),
            cash_received=Decimal("150.00"),
            change_amount=Decimal("0.00"),
            idempotency_key="idem-fail-1",
            processed_by=emp.id,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Valid cash payment succeeds
    payment = Payment(
        order_id=order.id,
        method="CASH",
        status="PAID",
        amount=Decimal("200.00"),
        cash_received=Decimal("500.00"),
        change_amount=Decimal("300.00"),
        idempotency_key="idem-ok-1",
        processed_by=emp.id,
        paid_at=datetime.now(timezone.utc),
    )
    db_session.add(payment)
    db_session.commit()
    assert payment.id is not None


def test_order_items_refunds_logs_and_webhook_events(db_session: Session) -> None:
    cfg = _test_settings()
    seed_database(db_session, settings=cfg)

    admin = db_session.scalar(select(Employee).where(Employee.username == "testadmin"))
    product = db_session.scalar(select(Product))
    assert admin is not None and product is not None

    order = Order(
        order_number="ORD-004",
        order_type="TAKEAWAY",
        status="SUBMITTED",
        subtotal=product.price,
        final_total=product.price,
        created_by=admin.id,
    )
    db_session.add(order)
    db_session.flush()

    db_session.add(
        OrderItem(
            order_id=order.id,
            product_id=product.id,
            product_name_snapshot=product.name,
            unit_price_snapshot=product.price,
            quantity=1,
            line_subtotal=product.price,
            line_total=product.price,
        )
    )
    payment = Payment(
        order_id=order.id,
        method="RAZORPAY",
        status="PAID",
        amount=product.price,
        razorpay_payment_link_id="plink_123",
        razorpay_payment_id="pay_123",
        idempotency_key="idem-rzp-1",
        processed_by=admin.id,
    )
    db_session.add(payment)
    db_session.flush()

    db_session.add(
        PaymentWebhookEvent(
            payment_id=payment.id,
            event_id="evt_123",
            event_type="payment_link.paid",
            processing_status="PROCESSED",
        )
    )
    db_session.add(
        Refund(
            payment_id=payment.id,
            order_id=order.id,
            amount=Decimal("50.00"),
            method="RAZORPAY",
            status="PROCESSED",
            reason="Partial refund",
            razorpay_refund_id="rfnd_123",
            processed_by=admin.id,
        )
    )
    db_session.add(
        OrderActivityLog(
            order_id=order.id,
            actor_id=admin.id,
            action="SUBMITTED",
            from_status="DRAFT",
            to_status="SUBMITTED",
        )
    )
    db_session.commit()

    # Duplicate webhook event_id must fail
    db_session.add(
        PaymentWebhookEvent(
            payment_id=payment.id,
            event_id="evt_123",
            event_type="payment_link.paid",
            processing_status="PROCESSED",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
