# POS-Cafe — Application Route Map

All UI routes return server-rendered **Jinja2 HTML** responses. Because the application uses **zero JavaScript**, all state-changing operations use standard HTML `<form method="post">` submissions following the **Post/Redirect/Get (PRG)** pattern (`303 See Other`).

---

## 1. System & Public Routes

| Method | URL | Purpose | Required Role / Access |
|---|---|---|---|
| `GET` | `/` | Redirects authenticated user to their portal (`/admin/dashboard`, `/pos`, or `/kitchen`); redirects unauthenticated user to `/login`. | Public |
| `GET` | `/health` | Returns JSON `{"status": "ok", "database": "connected" \| "disconnected"}` for health checks. | Public |

---

## 2. Authentication Routes

| Method | URL | Purpose | Required Role / Access |
|---|---|---|---|
| `GET` | `/login` | Render the employee login page. | Public (redirects if already logged in) |
| `POST` | `/login` | Verify username/email + bcrypt password, set HTTP-only JWT cookie, redirect to role portal. | Public |
| `POST` | `/logout` | Increment `token_version` (invalidate token), clear JWT cookie, redirect to `/login`. | Authenticated (Any role) |

---

## 3. Admin Portal (`/admin`)

All `/admin/*` routes require an authenticated user with the `ADMIN` role (and corresponding granular permission).

| Method | URL | Purpose | Required Role / Permission |
|---|---|---|---|
| `GET` | `/admin/dashboard` | Admin dashboard: revenue, order count, pending kitchen orders, completed orders, recent transactions. | `ADMIN` (`dashboard.view`) |
| `GET` | `/admin/reports` | Sales reports & analytics: daily, weekly, monthly, custom date-range (`start_date`, `end_date`), AOV, best-selling products, payment breakdown, completed vs. cancelled orders. | `ADMIN` (`reports.view`, `analytics.view`) |
| `GET` | `/admin/products` | List all products with category and status filters. | `ADMIN` (`products.manage`) |
| `GET` | `/admin/products/new` | Render create product form. | `ADMIN` (`products.manage`) |
| `POST` | `/admin/products/new` | Create a new product and redirect to `/admin/products`. | `ADMIN` (`products.manage`) |
| `GET` | `/admin/products/{product_id}/edit` | Render edit product form. | `ADMIN` (`products.manage`) |
| `POST` | `/admin/products/{product_id}/edit` | Update product details/price/status and redirect to `/admin/products`. | `ADMIN` (`products.manage`) |
| `POST` | `/admin/products/{product_id}/toggle` | Activate/deactivate product (`is_active`) and redirect to `/admin/products`. | `ADMIN` (`products.manage`) |
| `GET` | `/admin/categories` | List all categories. | `ADMIN` (`categories.manage`) |
| `GET` | `/admin/categories/new` | Render create category form. | `ADMIN` (`categories.manage`) |
| `POST` | `/admin/categories/new` | Create a new category and redirect to `/admin/categories`. | `ADMIN` (`categories.manage`) |
| `GET` | `/admin/categories/{category_id}/edit` | Render edit category form. | `ADMIN` (`categories.manage`) |
| `POST` | `/admin/categories/{category_id}/edit` | Update category and redirect to `/admin/categories`. | `ADMIN` (`categories.manage`) |
| `POST` | `/admin/categories/{category_id}/toggle` | Activate/deactivate category (`is_active`) and redirect to `/admin/categories`. | `ADMIN` (`categories.manage`) |
| `GET` | `/admin/employees` | List all employees and their assigned roles. | `ADMIN` (`employees.manage`) |
| `GET` | `/admin/employees/new` | Render create employee form. | `ADMIN` (`employees.manage`) |
| `POST` | `/admin/employees/new` | Create employee with bcrypt-hashed password and role assignments. | `ADMIN` (`employees.manage`) |
| `GET` | `/admin/employees/{employee_id}/edit` | Render edit employee form (profile, active status, roles, optional password reset). | `ADMIN` (`employees.manage`) |
| `POST` | `/admin/employees/{employee_id}/edit` | Update employee details/roles and redirect to `/admin/employees`. | `ADMIN` (`employees.manage`) |
| `POST` | `/admin/employees/{employee_id}/toggle` | Activate/deactivate employee account (`is_active`). | `ADMIN` (`employees.manage`) |
| `GET` | `/admin/roles` | List roles and their assigned permissions. | `ADMIN` (`roles.manage`) |
| `POST` | `/admin/roles/new` | Create a new custom role. | `ADMIN` (`roles.manage`) |
| `GET` | `/admin/roles/{role_id}/permissions` | Render role permission assignment checkboxes. | `ADMIN` (`roles.manage`) |
| `POST` | `/admin/roles/{role_id}/permissions` | Update permissions assigned to a role. | `ADMIN` (`roles.manage`) |
| `GET` | `/admin/orders` | View all historical orders (filter by status, date, order type). | `ADMIN` (`orders.view_all`) |
| `GET` | `/admin/orders/{order_id}` | View full order details, snapshots, payments, refunds, and `order_activity_logs`. | `ADMIN` (`orders.view_all`) |
| `POST` | `/admin/orders/{order_id}/cancel` | Cancel an eligible order with mandatory reason. | `ADMIN` (`orders.cancel`) |
| `GET` | `/admin/payments` | View all payment records with method/status/date filters. | `ADMIN` (`payments.view`) |
| `GET` | `/admin/refunds` | View refund history and eligible paid/cancelled orders for refunding. | `ADMIN` (`refunds.manage`) |
| `POST` | `/admin/refunds/new` | Record manual refund (`CASH`/`UPI_QR`) or initiate Razorpay refund via API. | `ADMIN` (`refunds.manage`) |
| `GET` | `/admin/settings` | Render cafe settings form (`gst_percent`, `max_discount_percent`). | `ADMIN` (`settings.manage`) |
| `POST` | `/admin/settings` | Validate and save cafe settings (`gst_percent`, `max_discount_percent`). | `ADMIN` (`settings.manage`) |

---

## 4. Cashier Portal (`/pos`)

All `/pos/*` routes require `CASHIER` (or `ADMIN` if granted `pos.use` / order permissions).

| Method | URL | Purpose | Required Role / Permission |
|---|---|---|---|
| `GET` | `/pos` | Main POS page: product catalog, search (`?q=`), category filter (`?category_id=`), active `DRAFT` cart, and Gemini text-to-cart box. | `CASHIER` (`pos.use`) |
| `GET` | `/pos/drafts` | List open `DRAFT` orders for resuming/editing. | `CASHIER` (`orders.create`) |
| `POST` | `/pos/drafts/new` | Create a new `DRAFT` order (select `DINE_IN` or `TAKEAWAY`, optional `customer_name`) and redirect to `/pos?order_id=...`. | `CASHIER` (`orders.create`) |
| `POST` | `/pos/cart/add` | Add a product (with quantity and optional item instructions) to the active `DRAFT` order. | `CASHIER` (`orders.create`) |
| `POST` | `/pos/cart/update` | Update item quantity or special instructions on a `DRAFT` order. | `CASHIER` (`orders.create`) |
| `POST` | `/pos/cart/remove` | Remove an item from a `DRAFT` order. | `CASHIER` (`orders.create`) |
| `POST` | `/pos/orders/{order_id}/details` | Update `DRAFT` order metadata (`order_type`, `customer_name`, `special_instructions`). | `CASHIER` (`orders.create`) |
| `POST` | `/pos/ai/parse` | Send natural-language text to Gemini API, validate matched products against DB, add valid items to active `DRAFT` order, and report unknown/ambiguous items. | `CASHIER` (`ai.use`) |
| `GET` | `/pos/orders/{order_id}/checkout` | Render checkout summary (subtotal, discount input up to `max_discount_percent`, GST calculation, final total, payment method selection). | `CASHIER` (`payments.process`) |
| `POST` | `/pos/orders/{order_id}/checkout` | Apply discount percentage, recalculate and snapshot totals on `orders` and `order_items`, and proceed to selected payment flow. | `CASHIER` (`payments.process`) |
| `POST` | `/pos/orders/{order_id}/pay/cash` | Record `cash_received`, compute `change_amount`, mark `CASH` payment `PAID`, and submit order (`DRAFT` -> `SUBMITTED`). | `CASHIER` (`payments.process`) |
| `GET` | `/pos/orders/{order_id}/pay/upi` | Create/fetch `PENDING` `UPI_QR` payment and render server-generated UPI QR code + manual confirmation form. | `CASHIER` (`payments.process`) |
| `POST` | `/pos/orders/{order_id}/pay/upi/confirm` | Manually confirm UPI payment receipt (`PAID`), record `upi_confirmed_by`/`upi_confirmed_at`, and submit order (`DRAFT` -> `SUBMITTED`). | `CASHIER` (`payments.process`) |
| `POST` | `/pos/orders/{order_id}/pay/razorpay` | Create a Razorpay Payment Link via the Payment Links API, store `PENDING` payment with `razorpay_payment_link_id`, and redirect (`303 See Other`) to Razorpay's hosted payment page (no Checkout.js). | `CASHIER` (`payments.process`) |
| `GET` | `/pos/orders/{order_id}/pay/razorpay/callback` | Handle Razorpay Payment Link redirect callback, verify payment signature on backend, mark payment `PAID` atomically (never double-paying), and submit order (`DRAFT` -> `SUBMITTED`). | `CASHIER` (`payments.process`) |
| `GET` | `/pos/orders` | View all historical cafe orders (including orders created by other cashiers) with search/status filters. | `CASHIER` (`orders.view_all`) |
| `GET` | `/pos/orders/{order_id}` | View full order details, payment status, and action buttons (complete/cancel/reprint). | `CASHIER` (`orders.view_all`) |
| `GET` | `/pos/orders/{order_id}/receipt` | Render printer-friendly HTML/CSS receipt (supports reprinting). | `CASHIER` (`orders.view_all`) |
| `POST` | `/pos/orders/{order_id}/complete` | Transition `READY` order to `COMPLETED` (Served/Completed). | `CASHIER` (`orders.complete`) |
| `POST` | `/pos/orders/{order_id}/cancel` | Cancel non-terminal order with mandatory `cancellation_reason`. | `CASHIER` (`orders.cancel`) |

---

## 5. Kitchen Portal (`/kitchen`)

All `/kitchen/*` routes require `KITCHEN` (or `ADMIN` if granted `kitchen.view` / `kitchen.update_status`). Kitchen users **do not** have `orders.cancel`.

| Method | URL | Purpose | Required Role / Permission |
|---|---|---|---|
| `GET` | `/kitchen` | Render 3-column Kitchen Display (`To Cook`, `Preparing`, `Ready`) with `<meta http-equiv="refresh" content="8">` auto-refresh. | `KITCHEN` (`kitchen.view`) |
| `GET` | `/kitchen/to-cook` | Render focused view of `SUBMITTED` (To Cook) queue. | `KITCHEN` (`kitchen.view`) |
| `POST` | `/kitchen/orders/{order_id}/start` | Transition order `SUBMITTED` -> `PREPARING`, set `preparing_at`, log activity, redirect to `/kitchen`. | `KITCHEN` (`kitchen.update_status`) |
| `POST` | `/kitchen/orders/{order_id}/ready` | Transition order `PREPARING` -> `READY`, set `ready_at`, log activity, redirect to `/kitchen`. | `KITCHEN` (`kitchen.update_status`) |

---

## 6. External Payment Webhook

| Method | URL | Purpose | Authentication / Verification |
|---|---|---|---|
| `POST` | `/webhooks/razorpay` | Receive asynchronous Razorpay Payment Link / payment / refund events (`payment_link.paid`, `payment.captured`, `payment.failed`, `refund.processed`). | Verified via `X-Razorpay-Signature` HMAC-SHA256 using `RAZORPAY_WEBHOOK_SECRET`; tracked and deduplicated in `payment_webhook_events` (`event_id`). |

---

## 7. Error Handling, Redirects & Access Restrictions

1. **Unauthenticated Requests (`401`)**:
   - Browser requests to protected routes redirect (`303 See Other`) to `/login?next=<requested_path>`.
2. **Unauthorized Requests (`403 Forbidden`)**:
   - Authenticated users lacking the required role/permission receive a rendered `403.html` error page (e.g., Kitchen user attempting `POST /pos/orders/{id}/cancel` or Cashier accessing `/admin/settings`).
3. **Not Found (`404`) & Validation Errors (`422`)**:
   - Missing resources render `404.html`.
   - Form validation failures (e.g., discount > `max_discount_percent`, `cash_received < final_total`, missing `cancellation_reason`, invalid state transition) re-render the form or redirect with a clear server-side flash/error message.
4. **Post/Redirect/Get (PRG)**:
   - All `POST` routes return `303 See Other` on success so browser refresh or Kitchen `<meta http-equiv="refresh">` never resubmits a form.
