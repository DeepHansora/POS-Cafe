# POS-Cafe — PostgreSQL Database Design

## 1. Design Principles

- **Database**: PostgreSQL 18.4 accessed via **SQLAlchemy 2.0** (`DeclarativeBase`, `Mapped`, `mapped_column`) and `psycopg` (v3).
- **Migrations**: Managed via **Alembic**.
- **Monetary Precision**: All currency amounts use `NUMERIC(10, 2)` and percentages use `NUMERIC(5, 2)`. Floating-point types (`FLOAT`, `REAL`, `DOUBLE PRECISION`) are never used.
- **Snapshots for Historical Integrity**: `order_items` and `orders` store price, discount, and GST snapshots at order time so historical receipts and reports remain accurate if catalog prices or tax rates change later.
- **Auditability**: `created_at` and `updated_at` (`TIMESTAMPTZ`) are included where appropriate, and `order_activity_logs` records all key lifecycle actions with actor and timestamp.
- **Right-Sized Normalization**: 14 focused tables without unnecessary over-normalization or excluded-scope tables (no inventory, tables/floors, customers/loyalty, or payroll).

---

## 2. Entity-Relationship Overview

```text
employees ──< employee_roles >── roles ──< role_permissions >── permissions
    │
    ├──< orders (created_by, cancelled_by)
    │       ├──< order_items >── products >── categories
    │       ├──< payments (processed_by, upi_confirmed_by)
    │       │       ├──< payment_webhook_events
    │       │       └──< refunds (processed_by)
    │       └──< order_activity_logs (actor_id)
    │
cafe_settings (single-row configuration table)
```

---

## 3. Table Specifications

### 3.1 `employees`
Stores staff accounts for Admin, Cashier, and Kitchen users.

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `id` | `INTEGER` | Yes | — | No | Yes | `IDENTITY` | Primary key |
| `username` | `VARCHAR(50)` | No | — | No | Yes | — | Unique index (`ix_employees_username`) |
| `email` | `VARCHAR(255)` | No | — | No | Yes | — | Unique index (`ix_employees_email`) |
| `full_name` | `VARCHAR(120)` | No | — | No | No | — | Display name |
| `password_hash` | `VARCHAR(255)` | No | — | No | No | — | Bcrypt hash |
| `is_active` | `BOOLEAN` | No | — | No | No | `true` | Index (`ix_employees_is_active`) |
| `token_version` | `INTEGER` | No | — | No | No | `1` | Incremented on logout/password reset to invalidate JWTs |
| `created_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |
| `updated_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | Updated on modification |

---

### 3.2 `roles`
Stores named RBAC roles (default seeded roles: `ADMIN`, `CASHIER`, `KITCHEN`).

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `id` | `INTEGER` | Yes | — | No | Yes | `IDENTITY` | Primary key |
| `name` | `VARCHAR(50)` | No | — | No | Yes | — | e.g., `ADMIN`, `CASHIER`, `KITCHEN` |
| `description` | `VARCHAR(255)` | No | — | Yes | No | `NULL` | Human-readable role summary |
| `is_system` | `BOOLEAN` | No | — | No | No | `false` | Protects core roles from accidental deletion |
| `created_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |
| `updated_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |

---

### 3.3 `permissions`
Stores granular backend permission codes enforced on routes.

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `id` | `INTEGER` | Yes | — | No | Yes | `IDENTITY` | Primary key |
| `code` | `VARCHAR(80)` | No | — | No | Yes | — | e.g., `pos.use`, `orders.cancel`, `kitchen.update_status` |
| `description` | `VARCHAR(255)` | No | — | Yes | No | `NULL` | Human-readable explanation |
| `created_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |

---

### 3.4 `employee_roles`
Many-to-many join table between `employees` and `roles`.

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `employee_id` | `INTEGER` | Yes (composite) | `employees.id` (`ON DELETE CASCADE`) | No | No | — | Composite PK (`employee_id`, `role_id`) |
| `role_id` | `INTEGER` | Yes (composite) | `roles.id` (`ON DELETE CASCADE`) | No | No | — | Index (`ix_employee_roles_role_id`) |
| `assigned_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |

---

### 3.5 `role_permissions`
Many-to-many join table between `roles` and `permissions`.

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `role_id` | `INTEGER` | Yes (composite) | `roles.id` (`ON DELETE CASCADE`) | No | No | — | Composite PK (`role_id`, `permission_id`) |
| `permission_id` | `INTEGER` | Yes (composite) | `permissions.id` (`ON DELETE CASCADE`) | No | No | — | Index (`ix_role_permissions_permission_id`) |
| `assigned_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |

---

### 3.6 `categories`
Menu product categories (e.g., Coffee, Tea, Pastries, Sandwiches).

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `id` | `INTEGER` | Yes | — | No | Yes | `IDENTITY` | Primary key |
| `name` | `VARCHAR(80)` | No | — | No | Yes | — | Unique category name |
| `description` | `VARCHAR(255)` | No | — | Yes | No | `NULL` | |
| `display_order` | `INTEGER` | No | — | No | No | `0` | Sorting order on POS menu |
| `is_active` | `BOOLEAN` | No | — | No | No | `true` | Index (`ix_categories_is_active`) |
| `created_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |
| `updated_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |

---

### 3.7 `products`
Sellable cafe menu items.

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `id` | `INTEGER` | Yes | — | No | Yes | `IDENTITY` | Primary key |
| `category_id` | `INTEGER` | No | `categories.id` (`ON DELETE RESTRICT`) | No | No | — | Index (`ix_products_category_id`) |
| `name` | `VARCHAR(120)` | No | — | No | Yes | — | Unique product name; indexed for search |
| `description` | `TEXT` | No | — | Yes | No | `NULL` | |
| `price` | `NUMERIC(10, 2)` | No | — | No | No | — | `CHECK (price >= 0)` |
| `is_active` | `BOOLEAN` | No | — | No | No | `true` | Index (`ix_products_is_active`) |
| `created_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |
| `updated_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |

---

### 3.8 `cafe_settings`
Single-row configuration table for tax and discount guardrails.

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `id` | `INTEGER` | Yes | — | No | Yes | `1` | Constrained to single row (`CHECK (id = 1)`) |
| `gst_percent` | `NUMERIC(5, 2)` | No | — | No | No | `5.00` | `CHECK (gst_percent >= 0 AND gst_percent <= 100)` |
| `max_discount_percent` | `NUMERIC(5, 2)` | No | — | No | No | `20.00` | `CHECK (max_discount_percent >= 0 AND max_discount_percent <= 100)` |
| `updated_by` | `INTEGER` | No | `employees.id` (`ON DELETE SET NULL`) | Yes | No | `NULL` | Last admin who updated settings |
| `updated_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |

---

### 3.9 `orders`
Core order header storing lifecycle state, order type, customer name (optional), pricing snapshots, and timestamps.

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `id` | `INTEGER` | Yes | — | No | Yes | `IDENTITY` | Primary key |
| `order_number` | `VARCHAR(30)` | No | — | No | Yes | — | Human-readable ID (e.g., `ORD-20261203-0001`), unique index |
| `order_type` | `VARCHAR(20)` | No | — | No | No | `'DINE_IN'` | `CHECK (order_type IN ('DINE_IN', 'TAKEAWAY'))` |
| `status` | `VARCHAR(20)` | No | — | No | No | `'DRAFT'` | `CHECK (status IN ('DRAFT', 'SUBMITTED', 'PREPARING', 'READY', 'COMPLETED', 'CANCELLED'))`; index (`ix_orders_status`) |
| `customer_name` | `VARCHAR(100)` | No | — | Yes | No | `NULL` | Optional walk-in label; no customer table |
| `special_instructions` | `TEXT` | No | — | Yes | No | `NULL` | Order-level notes for kitchen |
| `subtotal` | `NUMERIC(10, 2)` | No | — | No | No | `0.00` | Sum of item line subtotals |
| `discount_percent` | `NUMERIC(5, 2)` | No | — | No | No | `0.00` | `CHECK (discount_percent >= 0 AND discount_percent <= 100)` |
| `discount_amount` | `NUMERIC(10, 2)` | No | — | No | No | `0.00` | Calculated discount amount |
| `taxable_amount` | `NUMERIC(10, 2)` | No | — | No | No | `0.00` | `subtotal - discount_amount` |
| `gst_percent` | `NUMERIC(5, 2)` | No | — | No | No | `0.00` | Snapshot of `cafe_settings.gst_percent` at checkout |
| `gst_amount` | `NUMERIC(10, 2)` | No | — | No | No | `0.00` | Calculated GST on `taxable_amount` |
| `final_total` | `NUMERIC(10, 2)` | No | — | No | No | `0.00` | `taxable_amount + gst_amount` |
| `cancellation_reason` | `TEXT` | No | — | Yes | No | `NULL` | Mandatory when `status = 'CANCELLED'` |
| `created_by` | `INTEGER` | No | `employees.id` (`ON DELETE RESTRICT`) | No | No | — | Cashier who created the order; index (`ix_orders_created_by`) |
| `cancelled_by` | `INTEGER` | No | `employees.id` (`ON DELETE SET NULL`) | Yes | No | `NULL` | Cashier/Admin who cancelled the order |
| `submitted_at` | `TIMESTAMPTZ` | No | — | Yes | No | `NULL` | Set when transitioning to `SUBMITTED` |
| `preparing_at` | `TIMESTAMPTZ` | No | — | Yes | No | `NULL` | Set by Kitchen when transitioning to `PREPARING` |
| `ready_at` | `TIMESTAMPTZ` | No | — | Yes | No | `NULL` | Set by Kitchen when transitioning to `READY` |
| `completed_at` | `TIMESTAMPTZ` | No | — | Yes | No | `NULL` | Set when transitioning to `COMPLETED` |
| `cancelled_at` | `TIMESTAMPTZ` | No | — | Yes | No | `NULL` | Set when transitioning to `CANCELLED` |
| `created_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | Index (`ix_orders_created_at`) |
| `updated_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |

---

### 3.10 `order_items`
Line items belonging to an order, with immutable product, price, discount, and tax snapshots.

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `id` | `INTEGER` | Yes | — | No | Yes | `IDENTITY` | Primary key |
| `order_id` | `INTEGER` | No | `orders.id` (`ON DELETE CASCADE`) | No | No | — | Index (`ix_order_items_order_id`) |
| `product_id` | `INTEGER` | No | `products.id` (`ON DELETE RESTRICT`) | No | No | — | Index (`ix_order_items_product_id`) |
| `product_name_snapshot` | `VARCHAR(120)` | No | — | No | No | — | Preserves name at order time |
| `unit_price_snapshot` | `NUMERIC(10, 2)` | No | — | No | No | — | Preserves catalog price at order time |
| `discount_percent_snapshot` | `NUMERIC(5, 2)` | No | — | No | No | `0.00` | Order discount % snapshot |
| `gst_percent_snapshot` | `NUMERIC(5, 2)` | No | — | No | No | `0.00` | Order GST % snapshot |
| `quantity` | `INTEGER` | No | — | No | No | `1` | `CHECK (quantity > 0)` |
| `line_subtotal` | `NUMERIC(10, 2)` | No | — | No | No | — | `round_2dp(unit_price_snapshot * quantity)` |
| `line_total` | `NUMERIC(10, 2)` | No | — | No | No | — | Proportional discounted + GST total; last item absorbs any ±0.01 rounding remainder so `SUM(line_total) = orders.final_total` |
| `special_instructions` | `VARCHAR(255)` | No | — | Yes | No | `NULL` | Item-level prep note (e.g., "less sugar") |
| `created_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |
| `updated_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |

---

### 3.11 `payments`
Records payment attempts and settlements for orders (`CASH`, `UPI_QR`, `RAZORPAY`).

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `id` | `INTEGER` | Yes | — | No | Yes | `IDENTITY` | Primary key |
| `order_id` | `INTEGER` | No | `orders.id` (`ON DELETE RESTRICT`) | No | No | — | Index (`ix_payments_order_id`) |
| `method` | `VARCHAR(20)` | No | — | No | No | — | `CHECK (method IN ('CASH', 'UPI_QR', 'RAZORPAY'))` |
| `status` | `VARCHAR(25)` | No | — | No | No | `'PENDING'` | `CHECK (status IN ('PENDING', 'PAID', 'FAILED', 'REFUNDED', 'PARTIALLY_REFUNDED'))`; index (`ix_payments_status`) |
| `amount` | `NUMERIC(10, 2)` | No | — | No | No | — | Expected/paid amount (`CHECK (amount >= 0)`) |
| `cash_received` | `NUMERIC(10, 2)` | No | — | Yes | No | `NULL` | Cash tendered (`CASH` only) |
| `change_amount` | `NUMERIC(10, 2)` | No | — | Yes | No | `NULL` | `cash_received - amount` (`CASH` only) |
| `upi_reference` | `VARCHAR(100)` | No | — | Yes | No | `NULL` | Optional UTR/note entered by cashier |
| `upi_confirmed_by` | `INTEGER` | No | `employees.id` (`ON DELETE SET NULL`) | Yes | No | `NULL` | Cashier who manually confirmed UPI receipt |
| `upi_confirmed_at` | `TIMESTAMPTZ` | No | — | Yes | No | `NULL` | Timestamp of manual UPI confirmation |
| `razorpay_payment_link_id` | `VARCHAR(100)` | No | — | Yes | Yes | `NULL` | Unique index (`ix_payments_razorpay_payment_link_id`); Razorpay Payment Links API ID |
| `razorpay_order_id` | `VARCHAR(100)` | No | — | Yes | Yes | `NULL` | Unique index (`ix_payments_razorpay_order_id`); optional Razorpay order ref |
| `razorpay_payment_id` | `VARCHAR(100)` | No | — | Yes | Yes | `NULL` | Unique index (`ix_payments_razorpay_payment_id`) |
| `razorpay_signature` | `VARCHAR(255)` | No | — | Yes | No | `NULL` | Verified HMAC signature |
| `idempotency_key` | `VARCHAR(100)` | No | — | No | Yes | — | Unique key preventing duplicate payment creation |
| `processed_by` | `INTEGER` | No | `employees.id` (`ON DELETE RESTRICT`) | No | No | — | Cashier who initiated/processed payment |
| `paid_at` | `TIMESTAMPTZ` | No | — | Yes | No | `NULL` | Index (`ix_payments_paid_at`) |
| `created_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |
| `updated_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |

---

### 3.12 `refunds`
Preserves refund records linked to original payments and orders.

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `id` | `INTEGER` | Yes | — | No | Yes | `IDENTITY` | Primary key |
| `payment_id` | `INTEGER` | No | `payments.id` (`ON DELETE RESTRICT`) | No | No | — | Index (`ix_refunds_payment_id`) |
| `order_id` | `INTEGER` | No | `orders.id` (`ON DELETE RESTRICT`) | No | No | — | Index (`ix_refunds_order_id`) |
| `amount` | `NUMERIC(10, 2)` | No | — | No | No | — | `CHECK (amount > 0)` |
| `method` | `VARCHAR(20)` | No | — | No | No | — | `CHECK (method IN ('CASH', 'UPI_QR', 'RAZORPAY'))` |
| `status` | `VARCHAR(20)` | No | — | No | No | `'PENDING'` | `CHECK (status IN ('PENDING', 'PROCESSED', 'FAILED'))` |
| `reason` | `TEXT` | No | — | No | No | — | Mandatory refund reason |
| `razorpay_refund_id` | `VARCHAR(100)` | No | — | Yes | Yes | `NULL` | Populated for Razorpay API refunds |
| `processed_by` | `INTEGER` | No | `employees.id` (`ON DELETE RESTRICT`) | No | No | — | Admin who recorded/initiated refund |
| `processed_at` | `TIMESTAMPTZ` | No | — | Yes | No | `NULL` | |
| `created_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |
| `updated_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |

---

### 3.13 `order_activity_logs`
Append-only audit trail for order creation, edits, status transitions, payments, cancellations, and refunds.

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `id` | `INTEGER` | Yes | — | No | Yes | `IDENTITY` | Primary key |
| `order_id` | `INTEGER` | No | `orders.id` (`ON DELETE CASCADE`) | No | No | — | Index (`ix_order_activity_logs_order_id`) |
| `actor_id` | `INTEGER` | No | `employees.id` (`ON DELETE SET NULL`) | Yes | No | `NULL` | Employee who performed action (`NULL` for system webhook) |
| `action` | `VARCHAR(50)` | No | — | No | No | — | e.g., `CREATED`, `SUBMITTED`, `PREPARING_STARTED`, `MARKED_READY`, `COMPLETED`, `CANCELLED`, `PAYMENT_PAID`, `REFUND_PROCESSED` |
| `from_status` | `VARCHAR(20)` | No | — | Yes | No | `NULL` | Previous order status |
| `to_status` | `VARCHAR(20)` | No | — | Yes | No | `NULL` | New order status |
| `notes` | `TEXT` | No | — | Yes | No | `NULL` | Additional context (e.g., cancellation reason) |
| `created_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | Index (`ix_order_activity_logs_created_at`) |

---

### 3.14 `payment_webhook_events`
Tracks individual Razorpay webhook deliveries for auditability and strict idempotency.

| Column | Data Type | PK | FK | Nullable | Unique | Default | Notes / Indexes |
|---|---|---|---|---|---|---|---|
| `id` | `INTEGER` | Yes | — | No | Yes | `IDENTITY` | Primary key |
| `payment_id` | `INTEGER` | No | `payments.id` (`ON DELETE SET NULL`) | Yes | No | `NULL` | Nullable if the event cannot yet be matched; index (`ix_payment_webhook_events_payment_id`) |
| `event_id` | `VARCHAR(100)` | No | — | No | Yes | — | Unique Razorpay event ID (`X-Razorpay-Event-Id`); unique index (`ix_payment_webhook_events_event_id`) |
| `event_type` | `VARCHAR(80)` | No | — | No | No | — | e.g., `payment_link.paid`, `payment.captured`, `payment.failed`, `refund.processed` |
| `processing_status` | `VARCHAR(20)` | No | — | No | No | `'RECEIVED'` | `CHECK (processing_status IN ('RECEIVED', 'PROCESSED', 'IGNORED', 'FAILED'))`; index (`ix_payment_webhook_events_status`) |
| `received_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | Timestamp webhook was received |
| `processed_at` | `TIMESTAMPTZ` | No | — | Yes | No | `NULL` | Timestamp processing completed |
| `created_at` | `TIMESTAMPTZ` | No | — | No | No | `now()` | |

---

## 4. Key Relationship & Indexing Decisions

1. **Foreign Key Delete Behavior**:
   - `ON DELETE RESTRICT` is used on `products.category_id`, `order_items.product_id`, `orders.created_by`, `payments.order_id`, and `refunds.payment_id` so historical financial and order records can never be orphaned by accidental deletion. Products, categories, and employees are deactivated (`is_active = false`) instead of deleted.
   - `ON DELETE CASCADE` is used on join tables (`employee_roles`, `role_permissions`) and child `order_items` / `order_activity_logs` when a parent order is removed (if ever cleaned up in dev).
   - `ON DELETE SET NULL` is used on `payment_webhook_events.payment_id` so webhook audit logs are preserved even if a payment reference is unlinked.
2. **Kitchen Queue Performance**:
   - `ix_orders_status` combined with `ix_orders_created_at` makes the 3-column Kitchen query (`WHERE status IN ('SUBMITTED', 'PREPARING', 'READY') ORDER BY submitted_at ASC`) fast even under 8-second meta-refresh polling.
3. **Reporting & Analytics Performance**:
   - `ix_orders_created_at`, `ix_payments_paid_at`, and `ix_order_items_product_id` support daily, weekly, monthly, and custom date-range aggregations, best-selling product queries, and payment method breakdowns without full-table scans.
4. **Payment & Webhook Idempotency**:
   - Unique constraints on `payments.idempotency_key`, `payments.razorpay_payment_link_id`, `payments.razorpay_order_id`, `payments.razorpay_payment_id`, and `payment_webhook_events.event_id` guarantee at the database level that duplicate callbacks or retried Razorpay webhooks cannot mark an order paid twice.
