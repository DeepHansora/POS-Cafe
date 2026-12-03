# POS-Cafe — Security Plan

## 1. Authentication

- **Password Hashing**: Employee passwords are hashed using **bcrypt** (`passlib` / `bcrypt`) with per-password random salts. Plaintext passwords are never stored or logged.
- **JWT Session Cookie**:
  - Upon successful login (`POST /login`), the backend issues a signed JWT (HS256 using `SECRET_KEY`) containing `sub` (employee `id`), `ver` (`token_version`), `exp` (expiration timestamp), and `iat`.
  - The JWT is stored in an HTTP-only cookie (`access_token`), not in `localStorage` or browser JS (the app uses zero JavaScript).
- **Token Expiry & Invalidation**:
  - Tokens have a bounded lifetime (e.g., `ACCESS_TOKEN_EXPIRE_MINUTES = 480` for an 8-hour shift).
  - `employees.token_version` is checked on every authenticated request.
  - Logging out (`POST /logout`), deactivating an employee (`is_active = false`), or resetting a password increments `token_version` and clears the cookie, immediately invalidating existing tokens.

---

## 2. Authorization (RBAC)

- **Backend Enforcement**: Authorization is enforced on every route using FastAPI `Depends(...)` guards (`require_permission("...")`), never by merely hiding links in Jinja2 templates.
- **Role & Permission Matrix**:

| Role | Default Permissions | Explicitly Restricted |
|---|---|---|
| `ADMIN` | `dashboard.view`, `reports.view`, `analytics.view`, `products.manage`, `categories.manage`, `employees.manage`, `roles.manage`, `orders.view_all`, `orders.cancel`, `payments.view`, `refunds.manage`, `settings.manage` | — |
| `CASHIER` | `pos.use`, `orders.create`, `orders.view_all`, `orders.cancel`, `orders.complete`, `payments.process`, `payments.view`, `ai.use` | Cannot access `/admin/*`, cannot manage catalog/employees/settings, cannot issue refunds, cannot use `/kitchen/*` status transitions. |
| `KITCHEN` | `kitchen.view`, `kitchen.update_status` | Cannot cancel orders (`orders.cancel` denied), cannot edit orders, cannot access `/pos/*` or `/admin/*`, cannot view/process payments. |

---

## 3. Application Security

- **Pydantic Request Validation**: All form inputs, query parameters, and settings are validated with Pydantic schemas (type checks, positive quantities, `0 <= discount_percent <= max_discount_percent`, `cash_received >= final_total`).
- **SQL Injection Prevention**: All database access uses SQLAlchemy 2.0 ORM and bound/parameterized queries. Raw string-interpolated SQL is prohibited.
- **CSRF Protection (Zero-JS Form Flow)**:
  - Every state-changing `<form method="post">` includes a hidden `csrf_token` field tied to the user's session/cookie (double-submit or HMAC-signed token verified on the backend before processing any `POST`).
  - External webhook `POST /webhooks/razorpay` is exempt from CSRF and instead authenticated via `X-Razorpay-Signature`.
- **Secure Cookie Settings**:
  - `httponly=True` (prevents client-side script access)
  - `samesite="lax"` (mitigates CSRF on cross-site requests while allowing normal top-level navigation)
  - `secure=True` when `APP_ENV != "development"` (HTTPS-only in production)
- **Input Sanitization & Output Escaping**:
  - Jinja2 autoescaping is enabled by default for `.html` templates, preventing stored/reflected XSS from fields like `customer_name`, `special_instructions`, or `cancellation_reason`.
- **Login Rate Limiting**:
  - Track failed login attempts per IP and username/email in memory (or lightweight server-side store) and temporarily throttle repeated failures (e.g., max 5 failed attempts per minute) to mitigate brute-force attacks.
- **Security-Conscious Error Handling**:
  - Login failures always return a generic message (*"Invalid username or password"*) without revealing whether the username exists or whether the account is inactive.
  - Production error pages (`403.html`, `404.html`, `500.html`) never expose stack traces, SQL queries, or internal paths.

---

## 4. Payment Security

- **Razorpay Payment Links (No Checkout.js)**:
  - The backend creates a Razorpay Payment Link via the Payment Links API and redirects (`303 See Other`) the browser to Razorpay's hosted payment page. No Razorpay Checkout.js or browser-side scripts are used.
- **Backend Razorpay Signature Verification**:
  - On `GET /pos/orders/{order_id}/pay/razorpay/callback`, the backend verifies the Payment Link callback signature (`razorpay_payment_link_id`, `razorpay_payment_link_reference_id`, `razorpay_payment_link_status`, `razorpay_payment_id`, `razorpay_signature`) using HMAC-SHA256 with `RAZORPAY_KEY_SECRET`.
  - Redirect query parameters alone are never trusted as proof of payment.
- **Webhook Signature Verification**:
  - `POST /webhooks/razorpay` verifies the `X-Razorpay-Signature` header against the raw request body using `RAZORPAY_WEBHOOK_SECRET` with constant-time comparison (`hmac.compare_digest`).
- **Idempotency & Duplicate Payment Prevention**:
  - Every incoming webhook is recorded in `payment_webhook_events` with a `UNIQUE` constraint on `event_id` (`processing_status`: `RECEIVED` -> `PROCESSED` / `IGNORED` / `FAILED`). Duplicate `event_id` deliveries are ignored immediately.
  - `payments.idempotency_key`, `payments.razorpay_payment_link_id`, `payments.razorpay_order_id`, and `payments.razorpay_payment_id` have `UNIQUE` database constraints.
  - Both the callback and webhook handlers perform an atomic `PENDING` -> `PAID` transition (`WHERE status = 'PENDING'`) inside a database transaction so a callback and webhook racing or replaying can never mark an order paid twice.
- **No Card Data Storage**:
  - POS-Cafe never collects, processes, or stores card numbers, CVVs, or expiry dates; all card/online payments are handled on Razorpay's hosted payment page.
- **Manual UPI Confirmation Clarity**:
  - `UPI_QR` payments remain `PENDING` until a Cashier explicitly submits `POST /pos/orders/{order_id}/pay/upi/confirm`.
  - The UI and database (`upi_confirmed_by`, `upi_confirmed_at`) clearly record this as a **manual cashier confirmation**, distinct from automated Razorpay gateway verification.

---

## 5. Gemini AI Security

- **Database as Source of Truth for Prices**:
  - Gemini is used strictly to extract candidate product names and quantities from cashier text input (`POST /pos/ai/parse`).
  - Product existence, active status (`is_active = true`), and `price` are always queried from PostgreSQL `products`. AI-suggested prices are never used or trusted.
- **Strict Action Boundaries**:
  - Gemini output can only stage items into a `DRAFT` order. It can never confirm payments, apply unauthorized discounts, submit orders to the kitchen, or cancel orders.
  - Unmatched, inactive, or ambiguous product names are surfaced to the cashier for manual selection rather than guessing silently.
- **API Key Protection**:
  - `GEMINI_API_KEY` is stored only in `.env`, loaded via `app/core/config.py`, and never exposed to templates, URLs, or logs.

---

## 6. Configuration & Secrets Management

- **Environment Variables**: All secrets and merchant payment configuration (`SECRET_KEY`, `DATABASE_URL`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`, `GEMINI_API_KEY`, `UPI_VPA`, `UPI_MERCHANT_NAME`) are stored in `.env` and loaded via `pydantic_settings.BaseSettings` in `app/core/config.py`. They must never be hardcoded in application code or templates.
- **Git Exclusion**: `.env` is listed in `.gitignore` and must never be committed. `.env.example` contains only placeholder values.
- **Log Redaction**: Secret fields use `Field(..., repr=False)` in `Settings` so printing configuration never leaks credentials. Application logs must never record passwords, JWT cookies, API keys, or Razorpay signatures.
