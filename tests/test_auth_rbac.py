"""Authentication, JWT, CSRF, rate limiting, and RBAC tests."""

import re

from fastapi import Depends
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings
from app.core.deps import require_any_permission, require_permission
from app.core.security import (
    ACCESS_TOKEN_COOKIE,
    create_access_token,
    decode_access_token,
    hash_password,
    login_rate_limiter,
)
from app.database.connection import get_db
from app.database.seed import ROLE_DEFINITIONS, seed_database
from app.main import app
from app.models import Base, Employee, Role


@pytest.fixture()
def auth_client():
    """Provide a TestClient backed by an isolated in-memory SQLite database."""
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

    # Seed roles, permissions, and initial admin
    with TestingSession() as db:
        seed_database(db, settings=get_settings())
        roles = {r.name: r for r in db.query(Role).all()}

        cashier = Employee(
            username="cashier1",
            email="cashier1@poscafe.local",
            full_name="Cashier One",
            password_hash=hash_password("CashierPass123!"),
            is_active=True,
        )
        cashier.roles.append(roles["CASHIER"])

        kitchen = Employee(
            username="chef1",
            email="chef1@poscafe.local",
            full_name="Chef One",
            password_hash=hash_password("KitchenPass123!"),
            is_active=True,
        )
        kitchen.roles.append(roles["KITCHEN"])

        multi = Employee(
            username="multi1",
            email="multi1@poscafe.local",
            full_name="Multi Role Staff",
            password_hash=hash_password("MultiPass123!"),
            is_active=True,
        )
        multi.roles.extend([roles["CASHIER"], roles["KITCHEN"]])

        inactive = Employee(
            username="inactive1",
            email="inactive1@poscafe.local",
            full_name="Inactive User",
            password_hash=hash_password("InactivePass123!"),
            is_active=False,
        )
        inactive.roles.append(roles["CASHIER"])

        db.add_all([cashier, kitchen, multi, inactive])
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
    assert match is not None, "csrf_token hidden input not found in HTML"
    return match.group(1)


def _login(client: TestClient, username: str, password: str, follow_redirects: bool = False):
    get_resp = client.get("/login")
    assert get_resp.status_code == 200
    csrf = _extract_csrf(get_resp.text)
    return client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": csrf},
        follow_redirects=follow_redirects,
    )


def test_login_page_renders_without_javascript(auth_client) -> None:
    client, _ = auth_client
    resp = client.get("/login")
    assert resp.status_code == 200
    assert "Employee Login" in resp.text
    assert 'name="csrf_token"' in resp.text
    assert "<script" not in resp.text.lower()


def test_successful_login_and_jwt_cookie_payload(auth_client) -> None:
    client, _ = auth_client
    settings = get_settings()
    resp = _login(client, settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/dashboard"

    cookie = client.cookies.get(ACCESS_TOKEN_COOKIE)
    assert cookie is not None
    payload = decode_access_token(cookie)
    assert payload is not None
    assert "sub" in payload and "ver" in payload and "exp" in payload and "iat" in payload
    assert payload["exp"] - payload["iat"] == settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60


def test_secure_cookie_flag_outside_development(auth_client, monkeypatch) -> None:
    _, _ = auth_client
    monkeypatch.setenv("APP_ENV", "production")
    get_settings.cache_clear()
    try:
        with TestClient(app, base_url="https://testserver") as https_client:
            resp = _login(https_client, "cashier1", "CashierPass123!")
            assert resp.status_code == 303
            set_cookie = resp.headers.get("set-cookie", "").lower()
            assert "httponly" in set_cookie
            assert "samesite=lax" in set_cookie
            assert "secure" in set_cookie
    finally:
        monkeypatch.delenv("APP_ENV", raising=False)
        get_settings.cache_clear()


def test_incorrect_password_and_unknown_username(auth_client) -> None:
    client, _ = auth_client

    bad_pw = _login(client, "cashier1", "WrongPassword!")
    assert bad_pw.status_code == 401
    assert "Invalid username or password" in bad_pw.text
    assert ACCESS_TOKEN_COOKIE not in bad_pw.cookies

    unknown = _login(client, "nobody_here", "SomePass123!")
    assert unknown.status_code == 401
    assert "Invalid username or password" in unknown.text
    assert ACCESS_TOKEN_COOKIE not in unknown.cookies


def test_inactive_employee_login_rejected(auth_client) -> None:
    client, _ = auth_client
    resp = _login(client, "inactive1", "InactivePass123!")
    assert resp.status_code == 401
    assert "Invalid username or password" in resp.text
    assert ACCESS_TOKEN_COOKIE not in resp.cookies


def test_expired_jwt_rejected(auth_client) -> None:
    client, _ = auth_client
    expired_token = create_access_token(employee_id=1, token_version=1, expires_minutes=-5)
    client.cookies.set(ACCESS_TOKEN_COOKIE, expired_token)

    resp = client.get("/admin/dashboard", follow_redirects=False)
    assert resp.status_code == 401


def test_token_version_invalidation_and_logout(auth_client) -> None:
    client, TestingSession = auth_client
    resp = _login(client, "cashier1", "CashierPass123!")
    assert resp.status_code == 303
    old_token = client.cookies.get(ACCESS_TOKEN_COOKIE)
    assert old_token is not None

    # Fetch CSRF token from /pos and logout
    pos_resp = client.get("/pos")
    assert pos_resp.status_code == 200
    csrf = _extract_csrf(pos_resp.text)

    logout_resp = client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)
    assert logout_resp.status_code == 303
    assert logout_resp.headers["location"] == "/login"

    # Verify token_version incremented in DB
    with TestingSession() as db:
        emp = db.query(Employee).filter(Employee.username == "cashier1").one()
        assert emp.token_version == 2

    # Replaying old token must be rejected
    client.cookies.set(ACCESS_TOKEN_COOKIE, old_token)
    assert client.get("/pos", follow_redirects=False).status_code == 401


def test_unauthenticated_access_401_and_browser_redirect(auth_client) -> None:
    client, _ = auth_client

    api_resp = client.get("/admin/dashboard", follow_redirects=False)
    assert api_resp.status_code == 401

    browser_resp = client.get(
        "/admin/dashboard",
        headers={"Accept": "text/html"},
        follow_redirects=False,
    )
    assert browser_resp.status_code == 303
    assert browser_resp.headers["location"].startswith("/login?next=/admin/dashboard")


def test_rbac_permissions_for_admin_cashier_kitchen(auth_client) -> None:
    client, _ = auth_client
    settings = get_settings()

    # Add temporary test routes for granular permission checks
    if not any(getattr(r, "path", None) == "/_test/cancel" for r in app.routes):
        @app.get("/_test/cancel")
        def _test_cancel(_=Depends(require_permission("orders.cancel"))):
            return {"ok": True}

        @app.get("/_test/pay")
        def _test_pay(_=Depends(require_permission("payments.process"))):
            return {"ok": True}

        @app.get("/_test/any")
        def _test_any(_=Depends(require_any_permission("pos.use", "kitchen.view"))):
            return {"ok": True}

    # 1. ADMIN
    _login(client, settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD or "")
    assert client.get("/admin/dashboard").status_code == 200
    assert client.get("/_test/cancel").status_code == 200
    assert client.get("/pos").status_code == 403
    assert client.get("/kitchen").status_code == 403

    # 2. CASHIER
    _login(client, "cashier1", "CashierPass123!")
    assert client.get("/pos").status_code == 200
    assert client.get("/_test/cancel").status_code == 200
    assert client.get("/_test/pay").status_code == 200
    assert client.get("/_test/any").status_code == 200
    assert client.get("/admin/dashboard").status_code == 403
    assert client.get("/kitchen").status_code == 403

    # 3. KITCHEN
    _login(client, "chef1", "KitchenPass123!")
    assert client.get("/kitchen").status_code == 200
    assert client.get("/_test/any").status_code == 200
    assert client.get("/pos").status_code == 403
    assert client.get("/_test/pay").status_code == 403
    assert client.get("/_test/cancel").status_code == 403
    assert client.get("/admin/dashboard").status_code == 403


def test_employee_with_multiple_roles(auth_client) -> None:
    client, _ = auth_client
    resp = _login(client, "multi1", "MultiPass123!")
    assert resp.status_code == 303
    assert client.get("/pos").status_code == 200
    assert client.get("/kitchen").status_code == 200
    assert client.get("/admin/dashboard").status_code == 403


def test_csrf_protection_rejects_missing_and_invalid_tokens(auth_client) -> None:
    client, _ = auth_client
    client.get("/login")  # Sets csrf_token cookie

    missing = client.post(
        "/login",
        data={"username": "cashier1", "password": "CashierPass123!"},
        follow_redirects=False,
    )
    assert missing.status_code == 403

    invalid = client.post(
        "/login",
        data={"username": "cashier1", "password": "CashierPass123!", "csrf_token": "tampered.token"},
        follow_redirects=False,
    )
    assert invalid.status_code == 403


def test_login_rate_limiting(auth_client) -> None:
    client, _ = auth_client
    max_attempts = get_settings().LOGIN_RATE_LIMIT_MAX_ATTEMPTS

    for _ in range(max_attempts):
        resp = _login(client, "cashier1", "WrongPassword!")
        assert resp.status_code == 401

    # Next attempt must be rate-limited even with the correct password
    blocked = _login(client, "cashier1", "CashierPass123!")
    assert blocked.status_code == 429
    assert "Invalid username or password" in blocked.text
    assert ACCESS_TOKEN_COOKIE not in blocked.cookies
