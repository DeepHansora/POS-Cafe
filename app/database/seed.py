"""Idempotent database seed script for POS-Cafe."""

from decimal import Decimal

import bcrypt
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.database.connection import SessionLocal
from app.models.auth import Employee, Permission, Role
from app.models.catalog import CafeSettings, Category, Product

PERMISSIONS: list[tuple[str, str]] = [
    ("dashboard.view", "View admin dashboard metrics"),
    ("reports.view", "View sales and order reports"),
    ("analytics.view", "View cafe analytics"),
    ("products.manage", "Create, edit, and toggle products"),
    ("categories.manage", "Create, edit, and toggle categories"),
    ("employees.manage", "Create, edit, and toggle employee accounts"),
    ("roles.manage", "Manage roles and role permissions"),
    ("orders.view_all", "View all cafe orders and receipts"),
    ("orders.cancel", "Cancel eligible orders with reason"),
    ("orders.complete", "Mark ready orders as completed"),
    ("orders.create", "Create and edit draft orders"),
    ("pos.use", "Access the Cashier POS portal"),
    ("payments.process", "Process Cash, UPI QR, and Razorpay payments"),
    ("payments.view", "View payment history"),
    ("refunds.manage", "Record manual refunds and initiate Razorpay refunds"),
    ("settings.manage", "Update cafe GST and discount settings"),
    ("kitchen.view", "View kitchen display queue"),
    ("kitchen.update_status", "Start preparing and mark orders ready"),
    ("ai.use", "Use Gemini text-to-cart assistant"),
]

ROLE_DEFINITIONS: dict[str, tuple[str, list[str]]] = {
    "ADMIN": (
        "Cafe administrator with full management and reporting access",
        [
            "dashboard.view",
            "reports.view",
            "analytics.view",
            "products.manage",
            "categories.manage",
            "employees.manage",
            "roles.manage",
            "orders.view_all",
            "orders.cancel",
            "payments.view",
            "refunds.manage",
            "settings.manage",
        ],
    ),
    "CASHIER": (
        "Front-counter cashier for POS orders, payments, and receipts",
        [
            "pos.use",
            "orders.create",
            "orders.view_all",
            "orders.cancel",
            "orders.complete",
            "payments.process",
            "payments.view",
            "ai.use",
        ],
    ),
    "KITCHEN": (
        "Kitchen staff for viewing queue and updating preparation status",
        [
            "kitchen.view",
            "kitchen.update_status",
        ],
    ),
}

DEFAULT_CATEGORIES: list[tuple[str, str, int]] = [
    ("Coffee", "Hot and iced espresso-based beverages", 1),
    ("Tea & Beverages", "Teas, coolers, and specialty drinks", 2),
    ("Pastries & Bakery", "Freshly baked croissants, muffins, and cakes", 3),
    ("Sandwiches & Snacks", "Savory cafe bites and sandwiches", 4),
]

DEFAULT_PRODUCTS: list[tuple[str, str, str, Decimal]] = [
    ("Espresso", "Coffee", "Single shot rich espresso", Decimal("110.00")),
    ("Cappuccino", "Coffee", "Espresso with steamed milk foam", Decimal("160.00")),
    ("Iced Latte", "Coffee", "Chilled espresso over milk and ice", Decimal("180.00")),
    ("Masala Chai", "Tea & Beverages", "Spiced Indian milk tea", Decimal("90.00")),
    ("Iced Peach Tea", "Tea & Beverages", "Chilled black tea with peach", Decimal("140.00")),
    ("Butter Croissant", "Pastries & Bakery", "Flaky baked butter croissant", Decimal("120.00")),
    ("Blueberry Muffin", "Pastries & Bakery", "Soft muffin with blueberries", Decimal("135.00")),
    ("Grilled Cheese Sandwich", "Sandwiches & Snacks", "Toasted sourdough with cheddar", Decimal("190.00")),
    ("Paneer Tikka Panini", "Sandwiches & Snacks", "Spiced paneer pressed sandwich", Decimal("220.00")),
]


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    return bcrypt.hashpw(plain_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def seed_database(db: Session, settings: Settings | None = None) -> dict[str, int]:
    """Insert default RBAC roles/permissions, settings, catalog items, and initial admin idempotently."""
    cfg = settings or get_settings()

    if not cfg.ADMIN_PASSWORD:
        raise ValueError("ADMIN_PASSWORD must be configured in environment variables before seeding.")

    # 1. Permissions
    permissions_by_code: dict[str, Permission] = {
        p.code: p for p in db.scalars(select(Permission)).all()
    }
    for code, description in PERMISSIONS:
        if code not in permissions_by_code:
            perm = Permission(code=code, description=description)
            db.add(perm)
            db.flush()
            permissions_by_code[code] = perm

    # 2. Roles & Role-Permission mappings
    roles_by_name: dict[str, Role] = {
        r.name: r for r in db.scalars(select(Role)).all()
    }
    for role_name, (description, perm_codes) in ROLE_DEFINITIONS.items():
        role = roles_by_name.get(role_name)
        if role is None:
            role = Role(name=role_name, description=description, is_system=True)
            db.add(role)
            db.flush()
            roles_by_name[role_name] = role

        existing_codes = {p.code for p in role.permissions}
        for code in perm_codes:
            if code not in existing_codes:
                role.permissions.append(permissions_by_code[code])

    # 3. Default Cafe Settings (single row id=1)
    cafe_settings = db.get(CafeSettings, 1)
    if cafe_settings is None:
        cafe_settings = CafeSettings(
            id=1,
            gst_percent=Decimal("5.00"),
            max_discount_percent=Decimal("20.00"),
        )
        db.add(cafe_settings)

    # 4. Categories
    categories_by_name: dict[str, Category] = {
        c.name: c for c in db.scalars(select(Category)).all()
    }
    for name, description, display_order in DEFAULT_CATEGORIES:
        if name not in categories_by_name:
            category = Category(
                name=name,
                description=description,
                display_order=display_order,
                is_active=True,
            )
            db.add(category)
            db.flush()
            categories_by_name[name] = category

    # 5. Products
    existing_products = {p.name for p in db.scalars(select(Product)).all()}
    for name, category_name, description, price in DEFAULT_PRODUCTS:
        if name not in existing_products:
            db.add(
                Product(
                    category_id=categories_by_name[category_name].id,
                    name=name,
                    description=description,
                    price=price,
                    is_active=True,
                )
            )

    # 6. Initial Admin Employee
    admin_employee = db.scalar(
        select(Employee).where(Employee.username == cfg.ADMIN_USERNAME)
    )
    if admin_employee is None:
        admin_employee = Employee(
            username=cfg.ADMIN_USERNAME,
            email=cfg.ADMIN_EMAIL,
            full_name=cfg.ADMIN_FULL_NAME,
            password_hash=hash_password(cfg.ADMIN_PASSWORD),
            is_active=True,
        )
        db.add(admin_employee)
        db.flush()

    admin_role = roles_by_name["ADMIN"]
    if admin_role not in admin_employee.roles:
        admin_employee.roles.append(admin_role)

    db.commit()

    return {
        "roles": len(roles_by_name),
        "permissions": len(permissions_by_code),
        "categories": len(categories_by_name),
        "products": len(db.scalars(select(Product)).all()),
    }


def main() -> None:
    """CLI entrypoint for running the idempotent database seed."""
    with SessionLocal() as db:
        summary = seed_database(db)
        print(
            "Seed completed: "
            f"roles={summary['roles']}, "
            f"permissions={summary['permissions']}, "
            f"categories={summary['categories']}, "
            f"products={summary['products']}"
        )


if __name__ == "__main__":
    main()
