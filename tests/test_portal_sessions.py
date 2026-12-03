"""Tests for independent multi-portal sessions (Admin, Cashier, Kitchen) in one browser."""

import re

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password, login_rate_limiter
from app.database.connection import get_db
from app.database.seed import seed_database
from app.main import app
from app.models import Base, Employee, Role


@pytest.fixture()
def browser_client():
    """Single TestClient simulating one Chrome browser with multiple tabs."""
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
            username="tab_cashier",
            email="tab_cashier@poscafe.local",
            full_name="Tab Cashier",
            password_hash=hash_password("CashierPass123!"),
            is_active=True,
        )
        cashier.roles.append(roles["CASHIER"])

        kitchen = Employee(
            username="tab_kitchen",
            email="tab_kitchen@poscafe.local",
            full_name="Tab Kitchen",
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


def test_admin_and_cashier_sessions_coexist(browser_client) -> None:
    client, _ = browser_client
    settings = get_settings()

    _portal_login(client, "/admin/login", settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")
    _portal_login(client, "/pos/login", "tab_cashier", "CashierPass123!")

    admin_resp = client.get("/admin/dashboard")
    pos_resp = client.get("/pos")
    assert admin_resp.status_code == 200
    assert settings.ADMIN_FULL_NAME in admin_resp.text
    assert pos_resp.status_code == 200
    assert "Tab Cashier" in pos_resp.text


def test_admin_and_kitchen_sessions_coexist(browser_client) -> None:
    client, _ = browser_client
    settings = get_settings()

    _portal_login(client, "/admin/login", settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")
    _portal_login(client, "/kitchen/login", "tab_kitchen", "KitchenPass123!")

    assert client.get("/admin/dashboard").status_code == 200
    assert "Tab Kitchen" in client.get("/kitchen").text


def test_cashier_and_kitchen_sessions_coexist(browser_client) -> None:
    client, _ = browser_client

    _portal_login(client, "/pos/login", "tab_cashier", "CashierPass123!")
    _portal_login(client, "/kitchen/login", "tab_kitchen", "KitchenPass123!")

    assert "Tab Cashier" in client.get("/pos").text
    assert "Tab Kitchen" in client.get("/kitchen").text


def test_all_three_sessions_coexist_and_independent_logout(browser_client) -> None:
    client, _ = browser_client
    settings = get_settings()

    _portal_login(client, "/admin/login", settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")
    _portal_login(client, "/pos/login", "tab_cashier", "CashierPass123!")
    _portal_login(client, "/kitchen/login", "tab_kitchen", "KitchenPass123!")

    # All 3 active simultaneously
    assert settings.ADMIN_FULL_NAME in client.get("/admin/dashboard").text
    assert "Tab Cashier" in client.get("/pos").text
    assert "Tab Kitchen" in client.get("/kitchen").text

    # Logout Admin -> Cashier & Kitchen remain authenticated
    admin_csrf = _extract_csrf(client.get("/admin/dashboard").text)
    assert client.post("/admin/logout", data={"csrf_token": admin_csrf}, follow_redirects=False).status_code == 303
    assert client.get("/admin/dashboard", follow_redirects=False).status_code == 401
    assert client.get("/pos").status_code == 200
    assert client.get("/kitchen").status_code == 200

    # Re-login Admin, then logout Cashier -> Admin & Kitchen remain authenticated
    _portal_login(client, "/admin/login", settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")
    pos_csrf = _extract_csrf(client.get("/pos").text)
    assert client.post("/pos/logout", data={"csrf_token": pos_csrf}, follow_redirects=False).status_code == 303
    assert client.get("/pos", follow_redirects=False).status_code == 401
    assert client.get("/admin/dashboard").status_code == 200
    assert client.get("/kitchen").status_code == 200

    # Re-login Cashier, then logout Kitchen -> Admin & Cashier remain authenticated
    _portal_login(client, "/pos/login", "tab_cashier", "CashierPass123!")
    kitchen_csrf = _extract_csrf(client.get("/kitchen").text)
    assert client.post("/kitchen/logout", data={"csrf_token": kitchen_csrf}, follow_redirects=False).status_code == 303
    assert client.get("/kitchen", follow_redirects=False).status_code == 401
    assert client.get("/admin/dashboard").status_code == 200
    assert client.get("/pos").status_code == 200


def test_expired_and_invalid_tokens_rejected_independently(browser_client) -> None:
    client, _ = browser_client
    settings = get_settings()

    _portal_login(client, "/pos/login", "tab_cashier", "CashierPass123!")
    _portal_login(client, "/kitchen/login", "tab_kitchen", "KitchenPass123!")

    # Set expired token on Admin only -> Admin 401, Cashier & Kitchen still 200
    expired_admin = create_access_token(employee_id=1, token_version=1, expires_minutes=-10)
    client.cookies.set("admin_access_token", expired_admin, path="/admin")
    assert client.get("/admin/dashboard", follow_redirects=False).status_code == 401
    assert client.get("/pos").status_code == 200
    assert client.get("/kitchen").status_code == 200

    # Set invalid token on Kitchen -> Kitchen 401, Cashier still 200
    client.cookies.set("kitchen_access_token", "invalid.jwt.token", path="/kitchen")
    assert client.get("/kitchen", follow_redirects=False).status_code == 401
    assert client.get("/pos").status_code == 200


def test_cross_portal_access_denied_without_permissions(browser_client) -> None:
    client, _ = browser_client

    # Cashier logs into /admin/login -> gets admin_access_token for cashier user -> 403 on /admin/dashboard
    _portal_login(client, "/admin/login", "tab_cashier", "CashierPass123!")
    assert client.get("/admin/dashboard").status_code == 403

    # Kitchen logs into /pos/login -> 403 on /pos
    _portal_login(client, "/pos/login", "tab_kitchen", "KitchenPass123!")
    assert client.get("/pos").status_code == 403


def test_csrf_works_independently_across_portals(browser_client) -> None:
    client, _ = browser_client
    settings = get_settings()

    _portal_login(client, "/admin/login", settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")
    _portal_login(client, "/pos/login", "tab_cashier", "CashierPass123!")
    _portal_login(client, "/kitchen/login", "tab_kitchen", "KitchenPass123!")

    # Missing CSRF on each portal's POST route is rejected with 403
    assert client.post("/admin/settings", data={"gst_percent": "5.00", "max_discount_percent": "20.00"}).status_code == 403
    assert client.post("/pos/drafts/new", data={"order_type": "DINE_IN"}).status_code == 403
    assert client.post("/kitchen/logout").status_code == 403

    # Valid CSRF on Admin & POS works simultaneously
    admin_csrf = _extract_csrf(client.get("/admin/settings").text)
    pos_csrf = _extract_csrf(client.get("/pos").text)
    assert client.post(
        "/admin/settings",
        data={"gst_percent": "6.00", "max_discount_percent": "15.00", "csrf_token": admin_csrf},
        follow_redirects=False,
    ).status_code == 303
    assert client.post(
        "/pos/drafts/new",
        data={"order_type": "TAKEAWAY", "csrf_token": pos_csrf},
        follow_redirects=False,
    ).status_code == 303


def test_admin_login_redirect_loop_regression(browser_client) -> None:
    """Verify GET /login?next=/admin/dashboard never loops even with a stale access_token cookie."""
    client, _ = browser_client
    settings = get_settings()

    # Simulate stale legacy access_token cookie from earlier single-cookie sessions
    stale_token = create_access_token(employee_id=1, token_version=1)
    client.cookies.set("access_token", stale_token, path="/")

    # 1. Browser hits /admin/dashboard -> 303 to /login?next=/admin/dashboard
    r1 = client.get("/admin/dashboard", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r1.status_code == 303
    assert r1.headers["location"] == "/login?next=/admin/dashboard"

    # 2. Browser follows to /login?next=/admin/dashboard -> must render 200 OK (NOT 303 loop)
    r2 = client.get("/login?next=/admin/dashboard", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r2.status_code == 200
    assert any("access_token=" in c and "max-age=0" in c.lower() for c in r2.headers.get_list("set-cookie"))

    # 3. Submit login -> sets admin_access_token (path=/admin) -> redirects to /admin/dashboard -> 200 OK
    csrf = _extract_csrf(r2.text)
    r3 = client.post(
        "/login",
        data={
            "username": settings.ADMIN_USERNAME,
            "password": settings.ADMIN_PASSWORD or "",
            "next": "/admin/dashboard",
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert r3.status_code == 303
    assert r3.headers["location"] == "/admin/dashboard"
    set_cookie = r3.headers.get("set-cookie", "").lower()
    assert "admin_access_token=" in set_cookie
    assert "path=/admin" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    r4 = client.get("/admin/dashboard", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r4.status_code == 200
    assert settings.ADMIN_FULL_NAME in r4.text

