# POS-Cafe — Software Requirements Specification

## 1. Project Overview

**POS-Cafe** is a server-rendered Cafe Point of Sale (POS) and Management System built with FastAPI, Jinja2, SQLAlchemy 2.0, PostgreSQL, and Bootstrap 5 (HTML and CSS only).

### 1.1 Architectural & Technical Constraints
- **Backend**: Python 3.12+, FastAPI, SQLAlchemy 2.0, Alembic, Pydantic Settings, Uvicorn.
- **Database**: PostgreSQL 18.4.
- **Frontend**: Server-rendered HTML with Jinja2 templates, standard HTML `<form>` submissions (`GET`/`POST`), and Bootstrap 5 CSS.
- **No JavaScript**: No frontend JavaScript, React, Node.js, HTMX, or browser-side scripts anywhere in the application.
- **Simplicity**: Minimal, clean, readable architecture suitable for a single-branch cafe and easy to explain in technical interviews.

---

## 2. User Portals & Roles

The system provides three distinct portals backed by Role-Based Access Control (RBAC):

1. **Admin Portal (`/admin`)** — Management, catalog, staff, roles, reporting, refunds, and system settings.
2. **Cashier Portal (`/pos`)** — Order taking, draft editing, checkout, payments, receipts, order history, cancellation, and Gemini text-to-cart assistance.
3. **Kitchen Portal (`/kitchen`)** — Live kitchen display queue (`To Cook`, `Preparing`, `Ready`) with automatic HTML meta refresh.

---

## 3. Functional Requirements

### 3.1 Authentication & Access Control
- **FR-AUTH-01**: Employees log in with username/email and password via a server-rendered login form.
- **FR-AUTH-02**: Passwords are verified against bcrypt hashes stored in the database.
- **FR-AUTH-03**: Authenticated sessions use an HTTP-only, signed JWT cookie.
- **FR-AUTH-04**: Employees can log out, clearing the authentication cookie and invalidating the session token.
- **FR-AUTH-05**: Every protected route enforces authentication and role/permission checks on the backend. Inactive employee accounts cannot log in or access any portal.

---

### 3.2 Admin Portal

#### Dashboard & Analytics
- **FR-ADM-01 (Dashboard)**: Display key operational metrics: total revenue (for completed/paid non-cancelled orders), total order count, pending kitchen orders (`SUBMITTED` + `PREPARING`), completed orders (`COMPLETED`), and recent payment transactions.
- **FR-ADM-02 (Reports)**: Generate sales and order reports for **Daily**, **Weekly**, **Monthly**, and **Custom Date Range** (`start_date` to `end_date`) filters.
- **FR-ADM-03 (Basic Analytics)**: Display revenue totals, average order value (AOV), best-selling products (by quantity and revenue), payment method breakdown (`CASH`, `UPI_QR`, `RAZORPAY`), and completed vs. cancelled order counts.

#### Catalog Management
- **FR-ADM-04 (Categories)**: Create, view, edit, and activate/deactivate product categories.
- **FR-ADM-05 (Products)**: Create, view, edit, and activate/deactivate menu products (name, category, price, availability status, description).

#### Staff & RBAC Management
- **FR-ADM-06 (Employees)**: Create, view, edit, and activate/deactivate employee accounts; assign one or more roles to an employee; reset employee passwords.
- **FR-ADM-07 (Roles & Permissions)**: View and manage roles (`ADMIN`, `CASHIER`, `KITCHEN`, or custom roles) and assign granular permissions to roles.

#### Orders, Payments, Refunds & Settings
- **FR-ADM-08 (Order & Payment History)**: View all historical orders (including cancelled orders) and all payment records with filtering by date, status, and payment method.
- **FR-ADM-09 (Cancellation & Refund Oversight)**: Review cancelled orders with cancellation reasons and actors; record manual refunds for `CASH` and `UPI_QR` payments; initiate and track `RAZORPAY` refunds via the Razorpay API.
- **FR-ADM-10 (Cafe Settings)**: Configure global `gst_percent` (GST percentage) and `max_discount_percent` (maximum allowed discount percentage).

---

### 3.3 Cashier Portal

#### Product Catalog & Cart
- **FR-CSH-01 (Catalog Browsing)**: Browse active products, search by product name, and filter by category using standard `GET` query parameters.
- **FR-CSH-02 (Cart & Draft Order)**: Add products to a draft order (`DRAFT`), update item quantities, remove items, add item-level or order-level special instructions, select order type (`DINE_IN` or `TAKEAWAY`, with no table assignment), and optionally enter a `customer_name` (no customer profile/CRM module).
- **FR-CSH-03 (Draft Editing)**: Cashiers can freely edit `DRAFT` orders before submission to the kitchen.

#### Checkout & Pricing
- **FR-CSH-04 (Discount, GST & Rounding Calculation)**: Apply an optional discount percentage between `0%` and the configured `max_discount_percent`. All monetary arithmetic uses Python `Decimal` rounded to two decimal places (`Decimal("0.01")`, `ROUND_HALF_UP`) and is stored in PostgreSQL `NUMERIC(10, 2)` columns:
  1. **Item & Order Subtotal**: For each item, `line_subtotal = round_2dp(unit_price_snapshot * quantity)`. Order `subtotal = sum(item.line_subtotal)`.
  2. **Order-Level Discount**: `discount_amount = round_2dp(subtotal * (discount_percent / 100))`, and `taxable_amount = subtotal - discount_amount`.
  3. **GST After Discount**: `gst_amount = round_2dp(taxable_amount * (gst_percent / 100))`, and `final_total = taxable_amount + gst_amount`.
  4. **Proportional Item Allocation & Rounding Reconciliation**: Each item receives a proportional share of the order discount and GST: `item_discount = round_2dp(line_subtotal * (discount_percent / 100))`, `item_taxable = line_subtotal - item_discount`, `item_gst = round_2dp(item_taxable * (gst_percent / 100))`, and `line_total = item_taxable + item_gst`. Order-level `final_total` is authoritative for payment and receipts; any ±0.01 (or small) rounding difference between `orders.final_total` and `sum(order_items.line_total)` is reconciled by adjusting the last item's `line_total` so that `sum(order_items.line_total) == orders.final_total`.
- **FR-CSH-05 (Snapshot Preservation)**: Store product name, unit price, discount percentage, and GST rate snapshots on `order_items` and totals on `orders` so historical receipts remain accurate even if catalog prices or tax settings change later.

#### Payments
- **FR-CSH-06 (Cash Payment)**: Record `cash_received` (must be `>= final_total`), calculate `change_amount = cash_received - final_total`, mark payment `PAID`, and transition the order from `DRAFT` to `SUBMITTED`.
- **FR-CSH-07 (UPI QR Payment)**: Generate a UPI QR code (rendered server-side as an SVG/PNG image using `UPI_VPA` and `UPI_MERCHANT_NAME` from environment configuration—never hardcoded—and the exact `final_total`) and create a `PENDING` payment record. Require **manual cashier confirmation** ("Confirm UPI Payment Received") before marking the payment `PAID` and submitting the order to the kitchen. The system must never claim automatic UPI payment verification.
- **FR-CSH-08 (Razorpay Payment Links)**: Create a Razorpay Payment Link on the backend via the Razorpay Payment Links API, store `razorpay_payment_link_id` on a `PENDING` payment record, and redirect the browser (`303 See Other`) to Razorpay's hosted payment page. Use the server-side callback (`GET /pos/orders/{order_id}/pay/razorpay/callback`) and webhook (`POST /webhooks/razorpay`) for signature verification and status updates. **No Razorpay Checkout.js, frontend JavaScript, or browser-side scripts are used.** Callbacks and webhooks must be idempotent and never mark an order paid twice.

#### Order History, Receipts & Cancellation
- **FR-CSH-09 (Order History & Details)**: View all historical orders across the cafe (including orders created by other cashiers), view full order details, and reprint receipts (printer-friendly HTML/CSS view).
- **FR-CSH-10 (Order Completion)**: Mark `READY` orders as `COMPLETED` (Served/Completed).
- **FR-CSH-11 (Order Cancellation)**: Cancel non-terminal orders (`DRAFT`, `SUBMITTED`, `PREPARING`, `READY`) with a **mandatory cancellation reason**. Submitted orders cannot be edited; corrections after submission require cancelling the order and creating a replacement order. Cancelled orders are preserved in history.

#### Gemini AI Text-to-Cart Assistant
- **FR-CSH-12 (Text-to-Cart)**: Provide a text input form for Cashiers to type natural-language order requests (e.g., *"2 iced lattes and 1 blueberry muffin"*).
- **FR-CSH-13 (Catalog Validation)**: Send the request to Gemini API, parse structured product names and quantities, and validate every matched product against active `products` in PostgreSQL.
- **FR-CSH-14 (Strict Boundaries)**:
  - Prices must always come from the database, never from Gemini.
  - Unknown, inactive, or ambiguous products must be reported clearly to the cashier without adding unverified items.
  - Gemini AI cannot confirm payments, submit orders, or bypass checkout.
  - Text input only; no voice input.

---

### 3.4 Kitchen Portal
- **FR-KIT-01 (3-Column Queue)**: Display active kitchen orders in three columns:
  1. **To Cook** (`SUBMITTED`)
  2. **Preparing** (`PREPARING`)
  3. **Ready** (`READY`)
- **FR-KIT-02 (Order Details)**: Show order number, order type (`DINE_IN` / `TAKEAWAY`), item names, quantities, and special instructions.
- **FR-KIT-03 (Status Transitions & Timestamps)**:
  - Chef clicks **Start Preparing** (`SUBMITTED` -> `PREPARING`), recording `preparing_at` and an activity log entry.
  - Chef clicks **Mark Ready** (`PREPARING` -> `READY`), recording `ready_at` and an activity log entry.
- **FR-KIT-04 (Restricted Permissions)**: Kitchen staff cannot edit orders, process payments, or cancel orders.
- **FR-KIT-05 (Auto-Refresh Without JS)**: Automatically refresh the kitchen queue page every 5–10 seconds using `<meta http-equiv="refresh" content="8">` in HTML.

---

## 4. Order & Payment Lifecycles

### 4.1 Order Status State Machine
```text
DRAFT ──(checkout/payment paid)──► SUBMITTED (To Cook) ──► PREPARING ──► READY ──► COMPLETED
  │                                     │                    │            │
  └──────────────(cancel)───────────────┴─────────(cancel)───┴──(cancel)──┘
                                                                          ▼
                                                                      CANCELLED
```
- **Editable**: Only `DRAFT`.
- **Non-Editable**: `SUBMITTED`, `PREPARING`, `READY`, `COMPLETED`, `CANCELLED`.
- **Terminal States**: `COMPLETED` and `CANCELLED`.
- **Auditability**: Every creation, submission, status change, payment confirmation, cancellation, and refund is recorded in `order_activity_logs` with `actor_id` and timestamp.

### 4.2 Payment & Refund Rules
- One order has one primary active payment flow (no split payments).
- Payment statuses: `PENDING`, `PAID`, `FAILED`, `REFUNDED`, `PARTIALLY_REFUNDED`.
- Original payment records are preserved (never deleted or overwritten to hide history).
- Refunds create records in `refunds` linked to the original `payment_id` and `order_id`:
  - `CASH` and `UPI_QR`: recorded manually by Admin with reason and actor.
  - `RAZORPAY`: initiated via Razorpay Refunds API and updated with `razorpay_refund_id`.

---

## 5. Non-Functional Requirements

- **NFR-01 (Zero JavaScript)**: All UI interactions must work with HTML5, CSS3, Bootstrap 5 CSS, and server-side FastAPI/Jinja2 rendering.
- **NFR-02 (Monetary Precision)**: All currency calculations and database columns use fixed-point `Decimal` / `NUMERIC(10, 2)`, never floating-point types.
- **NFR-03 (Concurrency & Idempotency)**: Order status transitions and payment confirmations are validated atomically on the server; Razorpay Payment Links callbacks and webhooks are deduplicated via `payment_webhook_events.event_id` and atomic `PENDING` -> `PAID` transitions so an order can never be marked paid twice.
- **NFR-04 (Security)**: Bcrypt password hashing, HTTP-only JWT cookies, CSRF protection on all state-changing forms, parameterized SQLAlchemy queries, and environment-based secrets in `.env`.
- **NFR-05 (Maintainability)**: Clean separation of concerns across `core/`, `database/`, `models/`, `routes/`, and `templates/`.

---

## 6. Explicitly Excluded Scope

The following features are **out of scope** and must not be implemented:
- Inventory or ingredient/stock management
- Suppliers and purchasing
- Table or floor plan management
- Reservations
- Customer profiles, accounts, or loyalty points
- Employee attendance or payroll
- Multi-branch management
- Advanced sales forecasting
- Split payments (multiple payment methods for one order)
- Subscription billing
