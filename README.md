# Inventory Management System

Single-company inventory management built as a Django modular monolith
(Django templates + Bootstrap 5, PostgreSQL). It currently contains the
project foundation (settings, custom user model, Administrator / Sales
Employee roles), the Products & Categories module, the Suppliers &
Customers module, Purchasing & Receiving with a minimal stock
foundation, Sales Management, Inventory Management (stock visibility
and Administrator stock adjustments), and a Dashboard with sales,
purchase and inventory reports.

## Requirements

- Python 3.13
- PostgreSQL (local install) **or** Docker Desktop

## Configuration

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(50))"   # paste as DJANGO_SECRET_KEY
```

Set `DB_PASSWORD` (and anything else) in `.env`. `.env` is git-ignored.

## Run locally (local PostgreSQL on 127.0.0.1)

Create the database role and database once (as a PostgreSQL superuser),
using the same values as `.env`:

```sql
CREATE ROLE inventory WITH LOGIN PASSWORD '<DB_PASSWORD from .env>' CREATEDB;
CREATE DATABASE inventory OWNER inventory;
```

`CREATEDB` lets the test runner create `test_inventory`.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements/development.txt
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver        # http://127.0.0.1:8000/admin/
python manage.py test
```

`manage.py` uses `config.settings.development` by default.

## Migrations and tests

```bash
python manage.py migrate                      # apply migrations
python manage.py makemigrations --check --dry-run   # verify models and migrations agree
python manage.py migrate --check              # fails if any migration is unapplied
python manage.py check                        # Django system checks
python manage.py test                         # whole suite
python manage.py test apps.products           # one app (or apps.parties, apps.purchasing, ...)
```

With Docker Compose, prefix each command with `docker compose exec web`.
Tests create (and destroy) a separate `test_<DB_NAME>` database; your
development data is untouched.

## Run with Docker Compose

```bash
docker compose up -d --build
docker compose exec web python manage.py migrate
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py test
docker compose logs -f web
docker compose down               # add -v to also delete the database volume
```

Compose reads the same `.env` but overrides `DB_HOST` to `db`. The database
port is not published to the host.

## Production

Build the default image target (`gunicorn` + WhiteNoise, static files
collected at build time):

```bash
docker build -t inventory .
```

Required environment: `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DB_*`.
Recommended: `DJANGO_CSRF_TRUSTED_ORIGINS`, `EMAIL_*`, and
`DJANGO_SECURE_PROXY_SSL_HEADER=True` when behind a TLS-terminating proxy.
Run `python manage.py migrate` as a release step before starting new web
processes.

The image runs as the unprivileged `app` user; application code and collected
static files are owned by root and read-only to it. Gunicorn writes access and
error logs to stdout/stderr (`docker logs`). A Docker `HEALTHCHECK`
(`docker/healthcheck.py`, every 30s) requests `/accounts/login/` locally using
the first `DJANGO_ALLOWED_HOSTS` entry as the Host header and passes on any
response below 500 (the HTTPS redirect counts). It is a liveness check only and
does not query the database.

## Continuous integration

`.github/workflows/ci.yml` runs on pushes to `main`, on pull requests and on
demand:

- **test**: Python 3.13 with a PostgreSQL 18 service container; installs
  `requirements/development.txt`, then runs `check`, `makemigrations --check`,
  `migrate`, `migrate --check` and the full test suite.
- **production-image**: builds the Dockerfile, runs `check --deploy` with
  production settings, and asserts the image runs as `app` with a healthcheck.

It uses throwaway placeholder values only; no repository secrets are needed.

## Roles

Roles are Django Groups created by `accounts.0002_create_role_groups`:
`Administrator` and `Sales Employee`. Assign users to them in the admin.
Their model permissions are defined in `apps/accounts/constants.py`. No role
has `delete_*` permissions: records are deactivated, never deleted.

## Security: sign-in throttling and sessions

### Failed sign-in attempts (django-axes)

Both `/accounts/login/` and `/admin/login/` are throttled by
[django-axes](https://django-axes.readthedocs.io/) 9.1:

- Failures are counted per **username + IP address** pair. Neither a
  username alone (anyone could lock a colleague out) nor an IP alone (a
  whole office shares one address) is ever locked.
- The **5th** failed attempt for a pair is refused with an HTTP **429** page
  ("Too many failed sign-in attempts. Please try again in 15 minutes."), and
  so is every attempt for that pair, **including the correct password**, for
  **15 minutes**. Attempts during the lockout don't extend it. There is no
  permanent lockout.
- A successful sign-in before the limit resets the count. Unknown usernames
  are treated exactly like real ones, so the pages reveal nothing.
- Attempts are stored in **PostgreSQL** (axes' database handler), so every
  worker and container shares the same counts. No cache or Redis is involved.
- CSRF is checked first; a request without a valid token is rejected (403)
  and not counted.

**Client IP and proxies.** The client IP is the connection address
(`REMOTE_ADDR`). `X-Forwarded-For` is **ignored** by default, because clients
can set it to anything and would otherwise get a fresh allowance with every
attempt. Behind reverse proxies you control, set `DJANGO_TRUSTED_PROXY_COUNT`
to their exact number (`apps/accounts/client_ip.py` then takes the address
the outermost trusted proxy recorded). Each proxy must **append to or
overwrite** `X-Forwarded-For`, never pass a client-supplied value through as
the last entry. Don't guess the count: too high lets clients spoof their IP;
too low (or missing) makes every user share the proxy's address.

**Inspecting and clearing a lockout** (superusers only; no business role has
axes permissions):

- Admin: *Axes › Access attempts* (`/admin/axes/accessattempt/`). Delete a
  row to clear that username + IP pair.
- Command line:

  ```bash
  python manage.py axes_list_attempts
  python manage.py axes_reset_ip_username <ip> <username>   # one pair
  python manage.py axes_reset_username <username>           # all IPs for a user
  python manage.py axes_reset                               # everything
  python manage.py axes_reset_logs <age-in-days>            # prune the access log
  ```

  (Prefix with `docker compose exec web` under Compose.) Axes also keeps an
  access log of sign-ins (`AccessLog`); prune it periodically.

### Sessions

- Sessions end **10 hours after sign-in** (`SESSION_COOKIE_AGE = 36000`),
  enforced on the server. Activity doesn't extend them
  (`SESSION_SAVE_EVERY_REQUEST = False`).
- The cookie is a browser-session cookie (`SESSION_EXPIRE_AT_BROWSER_CLOSE`),
  but browsers that restore tabs can keep it after a restart. That's why the
  10-hour server-side expiry is the limit that really counts, which matters
  on shared counter machines: sign out when you leave.
- Session cookies are HttpOnly and SameSite=Lax, and Secure in production.
  The session key changes at sign-in (no session fixation), and changing a
  password signs out the user's other sessions.
- Remove expired sessions periodically: `python manage.py clearsessions`.

## Products & Categories (`apps.products`)

The product catalogue: what is sold and at what price. Stock quantities are
deliberately not stored on products; a later inventory module will track them.

### Models

**Category**

| Field | Notes |
| --- | --- |
| `name` | Required, unique regardless of case. |
| `description` | Optional. |
| `is_active` | Inactive categories can't be chosen for new products. |
| `created_at`, `updated_at` | Set automatically. |

**Product**

| Field | Notes |
| --- | --- |
| `name` | Required. |
| `sku` | Letters, digits, `.`, `_`, `-`. Stored upper case; unique regardless of case. |
| `category` | Required. `PROTECT`: a category with products can't be deleted. |
| `description` | Optional. |
| `cost_price` | `Decimal(12, 2)`, ≥ 0. Visible to Administrators only. |
| `selling_price` | `Decimal(12, 2)`, ≥ 0. |
| `low_stock_threshold` | Non-negative integer, default 10. |
| `is_active` | Inactive products can't be sold but are kept for history. `Product.objects.active()` returns sellable products. |
| `created_at`, `updated_at` | Set automatically. |

Business rules (enforced server-side, in the model and the database):

- An active product must belong to an active category. An inactive category
  can't be chosen for a new product or newly chosen for an existing one, and
  an inactive product can't be reactivated (edit form, admin form or admin
  "Activate selected" action) while its category is inactive. Reactivate the
  category first, or move the product to an active category. The category is
  never reactivated automatically.
- Legacy exception: a product that was already active when its category was
  deactivated (before the rule below existed) stays active and editable; it
  is never silently deactivated.
- A category can't be deactivated while it has active products. Deactivate
  or reassign those products first; products are never deactivated
  automatically. The check runs under a row lock (`SELECT ... FOR UPDATE`)
  on the category, which product saves also take, so a product can't be
  added to the category while it is being deactivated.
- Prices are stored as exact decimals and displayed in Indian rupee format
  with two decimal places (e.g. `₹1,23,456.50`) via the `inr` template
  filter (`{% load money %}`).

### Routes

All routes require login. Anonymous users are redirected to the login page;
users without permission get 403.

| URL | Name | Method | Access |
| --- | --- | --- | --- |
| `/products/` | `products:product_list` | GET | View (search `q`, `category`, `status`, `page`) |
| `/products/new/` | `products:product_create` | GET, POST | Administrator |
| `/products/<id>/` | `products:product_detail` | GET | View |
| `/products/<id>/edit/` | `products:product_edit` | GET, POST | Administrator |
| `/products/<id>/deactivate/` | `products:product_deactivate` | POST | Administrator |
| `/products/categories/` | `products:category_list` | GET | View |
| `/products/categories/new/` | `products:category_create` | GET, POST | Administrator |
| `/products/categories/<id>/edit/` | `products:category_edit` | GET, POST | Administrator |
| `/products/categories/<id>/deactivate/` | `products:category_deactivate` | POST | Administrator |

Products and categories are also managed in the Django admin
(`/admin/products/`) by Administrators, with the same rules.

### Role permissions

| Capability | Administrator | Sales Employee |
| --- | --- | --- |
| Browse active products and categories | ✓ | ✓ |
| See inactive products and categories | ✓ | — (404 / hidden) |
| See selling price | ✓ | ✓ |
| See cost price | ✓ | — |
| Create / edit products and categories | ✓ | — |
| Deactivate / reactivate | ✓ | — |
| Delete | — | — |
| Django admin | ✓ | — |

Access checks use Django model permissions (`view_*`, `add_*`, `change_*`);
seeing inactive records and cost prices requires `change_*`.

## Suppliers & Customers (`apps.parties`)

One app with two independent models. They are deliberately separate (no
shared "party" table): suppliers belong to purchasing, customers to sales.
Neither has foreign keys yet; purchase and sales orders will reference them
in later phases with `on_delete=PROTECT`, so historical orders always keep
their supplier/customer. Records are deactivated, never deleted.

### Models

| Field | Supplier | Customer | Notes |
| --- | --- | --- | --- |
| `name` | ✓ | ✓ | Required, max 200. Not unique: different records may share a name. |
| `contact_person` | ✓ | — | Optional, max 150. |
| `email` | ✓ | ✓ | Optional, validated format. Not unique. |
| `phone` | ✓ | ✓ | Optional, max 30. Not unique. |
| `address`, `notes` | ✓ | ✓ | Optional. |
| `is_active` | ✓ | ✓ | Default `True`. Inactive records are kept for history. |
| `created_at`, `updated_at` | ✓ | ✓ | Set automatically. |

Surrounding whitespace is stripped from all text fields. Both models are
ordered by name. `Supplier.objects.active()` / `Customer.objects.active()`
return the records that may be used for new purchases and sales; future
order forms must offer only those (inactive customers can't be chosen for
new sales). There is no built-in "walk-in" customer record.

### Routes

All routes require login (anonymous users are redirected to the login page).
Users without permission get 403; missing records, and inactive records
for users who can't see them, get 404. Deactivation is POST-only and asks
for confirmation. Lists support `q` (search name, email, phone and, for
suppliers, contact person), `status` (`active` / `inactive`, Administrators
only) and `page` (20 per page; filters are kept across pages).

| URL | Name | Method | Access |
| --- | --- | --- | --- |
| `/parties/suppliers/` | `parties:supplier_list` | GET | Administrator |
| `/parties/suppliers/new/` | `parties:supplier_create` | GET, POST | Administrator |
| `/parties/suppliers/<id>/` | `parties:supplier_detail` | GET | Administrator |
| `/parties/suppliers/<id>/edit/` | `parties:supplier_edit` | GET, POST | Administrator |
| `/parties/suppliers/<id>/deactivate/` | `parties:supplier_deactivate` | POST | Administrator |
| `/parties/customers/` | `parties:customer_list` | GET | Administrator, Sales Employee |
| `/parties/customers/new/` | `parties:customer_create` | GET, POST | Administrator, Sales Employee |
| `/parties/customers/<id>/` | `parties:customer_detail` | GET | Administrator, Sales Employee |
| `/parties/customers/<id>/edit/` | `parties:customer_edit` | GET, POST | Administrator |
| `/parties/customers/<id>/deactivate/` | `parties:customer_deactivate` | POST | Administrator |

Administrators can reactivate a record by ticking *Active* on its edit form.
Both models are also managed in the Django admin (`/admin/parties/`) by
Administrators, with search, an active filter and activate/deactivate bulk
actions (which require the change permission). There is no delete action.

### Role permissions

| Capability | Administrator | Sales Employee |
| --- | --- | --- |
| View / add / edit / deactivate suppliers | ✓ | — (no supplier access at all) |
| View active customers | ✓ | ✓ |
| View inactive customers | ✓ | — (hidden / 404) |
| Add customers | ✓ | ✓ (always created active) |
| Edit / deactivate / reactivate customers | ✓ | — |
| Delete suppliers or customers | — | — |
| Django admin | ✓ | — |

Permissions (`parties.view_*`, `add_*`, `change_*`) are granted to the role
groups from `apps/accounts/constants.py` by the `post_migrate` handler in
`apps/accounts/signals.py`, so run `python manage.py migrate` after
deploying this module.

## Purchasing & Receiving (`apps.purchasing`, `apps.inventory`)

`apps.purchasing` manages purchase orders and receiving goods.
`apps.inventory` holds the minimum stock foundation receiving needs (a
balance per product and a movement ledger); the full inventory module
(adjustments, reports, low-stock alerts) comes in a later phase. There is
one inventory location, so there is no warehouse model. The stock screens
and adjustments are described under *Inventory Management* below.

### Models and relationships

- A **Supplier** has many **PurchaseOrders**; each order is created by a **User**.
- A **PurchaseOrder** has many **PurchaseOrderItems**; each item is for one **Product**.
- Each **Product** has at most one **StockBalance**.
- Each **StockMovement** is for one **Product** and, for a purchase receipt,
  points at the **PurchaseOrderItem** it received against.
- Every reference to a supplier, product, user or order line uses
  `PROTECT`, so history can't be deleted out from under an order.

**PurchaseOrder**: `supplier` (PROTECT), `created_by` (User, PROTECT),
`status` (Draft / Submitted / Partially received / Received),
`order_date` (defaults to today), `expected_date` (optional, not before the
order date), `notes`, `created_at`, `updated_at`. Shown as `PO-00001`.
The total is the sum of line totals, computed with `Decimal`.

**PurchaseOrderItem**: `purchase_order` (CASCADE: lines go with their
order), `product` (PROTECT), `quantity_ordered` (> 0), `quantity_received`
(0 … `quantity_ordered`), `unit_cost` (`Decimal(12, 2)`, ≥ 0). A product
appears at most once per order. `quantity_remaining` and `line_total`
(`unit_cost × quantity_ordered`) are calculated properties.
`unit_cost` is a historical snapshot: it is copied from the product's
`cost_price` when the line is added with the price left blank (or entered
as a negotiated price) and is never recalculated from the product later.

**StockBalance**: `product` (OneToOne, PROTECT), `quantity` (≥ 0),
`created_at`, `updated_at`. Created on a product's first receipt.

**StockMovement**: `product` (PROTECT), `movement_type`
(`purchase_receipt` only, for now), `quantity` (> 0),
`purchase_order_item` (PROTECT; required for purchase receipts),
`created_by` (PROTECT), `notes`, `created_at`. An append-only ledger:
quantities are always positive and the type gives the direction. Each
receipt records the quantity received in that operation, not a running
total.

All of these rules are enforced by database constraints as well as in the
application.

### Purchase order lifecycle

```
Draft ──submit──> Submitted ──receive──> Partially received ──receive──> Received
                       └──────────────receive (everything)──────────────────┘
```

- **Draft**: Administrators create and edit the order and add, change or
  remove lines. Only active suppliers and products can be chosen. Drafts
  don't affect stock.
- **Submit** (POST): needs at least one line, an active supplier and only
  active products. The supplier, lines, quantities and prices are then
  locked; the order can't be edited or deleted. Stock doesn't change.
- **Submitted / Partially received**: goods can be received. Received
  quantities can only grow, through receiving.
- **Received**: final. No further receiving or editing.

There is no cancellation or supplier return yet. Deactivating a supplier or
product later doesn't affect orders already submitted: they can still be
received.

### Receiving

The receiving screen lists each line's ordered, previously received and
remaining quantity, with an input for the quantity arriving now. Rules:
every quantity is a whole number ≥ 0, at least one is positive, and none
exceeds its line's remaining quantity (fully received lines take no
input).

A successful receipt, in one database transaction
(`apps.purchasing.services.receive_purchase_order`):

1. adds the quantity to the product's `StockBalance` (creating it if needed),
2. adds it to the line's `quantity_received`,
3. records a `StockMovement` (`purchase_receipt`) linked to the line,
4. recalculates the order status.

If anything fails, nothing is saved. The order row, its lines and the
affected product rows are locked (`SELECT ... FOR UPDATE`) and every
quantity is re-validated under those locks, so two simultaneous receipts
for the same order apply one after the other and can't over-receive or
double-count. Locking the product row before the balance is read or
created makes simultaneous *first* receipts of a product safe; the
one-balance-per-product constraint backs this up. Stock only ever changes
through `apps.inventory.services.stock_in()`.

### Routes

All routes are Administrator-only. Anonymous users are redirected to the
login page; other users get 403; missing orders get 404. State changes are
POST-only and CSRF-protected.

| URL | Name | Method | Purpose |
| --- | --- | --- | --- |
| `/purchasing/` | `purchasing:purchase_order_list` | GET | List (`q`: supplier or PO number, `status`, `page`; 20 per page) |
| `/purchasing/new/` | `purchasing:purchase_order_create` | GET, POST | Create a draft with lines |
| `/purchasing/<id>/` | `purchasing:purchase_order_detail` | GET | Lines, totals, receiving history |
| `/purchasing/<id>/edit/` | `purchasing:purchase_order_edit` | GET, POST | Edit a draft (redirects with an error otherwise) |
| `/purchasing/<id>/submit/` | `purchasing:purchase_order_submit` | POST | Draft → Submitted |
| `/purchasing/<id>/receive/` | `purchasing:purchase_order_receive` | GET, POST | Receive goods |

### Role permissions

| Capability | Administrator | Sales Employee |
| --- | --- | --- |
| View purchase orders and receiving history | ✓ | — (403) |
| Create / edit drafts, submit | ✓ | — |
| Receive goods (`purchasing.receive_purchaseorder`, also checked by the service) | ✓ | — |
| View stock balances and movements (Django admin) | ✓ | — (stock levels only, on product and sales pages) |
| Edit or delete stock, movements or submitted orders | — | — |

In the Django admin, purchase orders (with their lines), stock balances and
stock movements are **read-only**: no adding, editing, deleting or bulk
actions. Every change goes through the purchasing screens above. Cost
prices and order values never reach Sales Employees.

### Migrations

This module adds `inventory.0001_initial`, `inventory.0002_initial` and
`purchasing.0001_initial`. Run `python manage.py migrate`; the role
permissions are granted automatically afterwards.

## Sales Management (`apps.sales`)

Sales orders sell products from stock, to a customer or a walk-in. Stock
moves only through the existing inventory services: confirming a sale calls
`stock_out()`, cancelling a confirmed sale calls `stock_in()`.

### Models

**SalesOrder**: `customer` (optional, PROTECT; empty = walk-in customer),
`created_by` (User, PROTECT), `status` (Draft / Confirmed / Cancelled),
`order_date` (defaults to today), `notes`, `confirmed_at` / `confirmed_by`,
`cancelled_at` / `cancelled_by` (set by the services; database constraints
keep them consistent with the status), `created_at`, `updated_at`. Shown as
`SO-00001`.

**SalesOrderItem**: `sales_order` (CASCADE), `product` (PROTECT),
`quantity` (> 0), `unit_price` (`Decimal(12, 2)`, ≥ 0). A product appears at
most once per order. `line_total` is `unit_price × quantity` (`Decimal`).
`unit_price` is a snapshot of the product's selling price, taken whenever a
draft line is added or changed. It is not editable, and later price changes
never alter it.

**StockMovement (extended)**: new types `sale` (removes stock) and
`sale_cancellation` (restores it), and a `sales_order_item` link (PROTECT).
Database constraints require sales movements to name their sales line,
allow a movement only one source (purchase line *or* sales line), and allow
**at most one `sale` and one `sale_cancellation` per sales line**, so a
line can never be deducted or restored twice. Existing purchase receipts are
unchanged.

### Lifecycle

```
Draft ──confirm──> Confirmed ──cancel (Administrator)──> Cancelled
  └────────────────cancel (discard draft)────────────────────┘
```

- **Order date**: Sales Employees can't choose it; it is the day the order
  is created (any submitted value is ignored). Administrators may record an
  earlier date but not a future one.
- **Draft**: editable by its creator and by Administrators. Lines use only
  active products, and a product deactivated after it was added must be
  removed before the draft can be saved or confirmed. Drafts don't touch or
  reserve stock; detail pages show current stock and flag shortfalls.
- **Confirm** (POST): needs at least one line, an active customer (or a
  walk-in), only active products and enough stock for **every** line. Stock
  is deducted with one `sale` movement per line. All or nothing: if any line
  fails, nothing changes. A confirmed order can't be edited or confirmed
  again.
- **Cancel a confirmed sale** (POST, Administrators only): restores each
  line's stock with one `sale_cancellation` movement; the original `sale`
  movements are kept. A cancelled order can't be cancelled again.
- **Cancel a draft** (POST, its creator or an Administrator): discards it.
  Stock isn't affected.

### Transaction safety

`apps.sales.services.confirm_sales_order()` and `cancel_sales_order()` run
in one `transaction.atomic()` and lock, in the project-wide order, the sales
order, its lines, the products (ascending id) and their stock balances
(`SELECT ... FOR UPDATE`). Stock, product status and customer status are
re-checked while the locks are held. So two orders competing for the last
units are confirmed one after the other and the second is refused rather
than driving stock negative, and a double-clicked confirm or cancel applies
once. `stock_out()` itself also refuses to go below zero, and the
`StockBalance` check constraint is the final backstop.

The services also check the acting user's permission and ownership
themselves, so the rules hold for any caller, not just the views.

### Routes

All routes require login (anonymous → login page) and `sales.view_salesorder`
or the action's permission (otherwise 403). Orders a user isn't allowed to
see return 404. State changes are POST-only and CSRF-protected.

| URL | Name | Method | Purpose |
| --- | --- | --- | --- |
| `/sales/` | `sales:sales_order_list` | GET | List (`q`: customer, "walk-in" or SO number; `status`; `mine` for Administrators; `page`; 20 per page) |
| `/sales/new/` | `sales:sales_order_create` | GET, POST | New draft sale |
| `/sales/<id>/` | `sales:sales_order_detail` | GET | Lines, totals, stock, movements |
| `/sales/<id>/edit/` | `sales:sales_order_edit` | GET, POST | Edit a draft |
| `/sales/<id>/confirm/` | `sales:sales_order_confirm` | POST | Confirm and deduct stock |
| `/sales/<id>/cancel/` | `sales:sales_order_cancel` | POST | Cancel (optional `reason`) |

The order form shows each product's selling price and stock and estimates
line and order totals as you type (`static/js/sales-order-form.js`, vanilla
JS, display only). The server recalculates everything on save.

### Role permissions

| Capability | Administrator | Sales Employee |
| --- | --- | --- |
| See sales orders | All employees' (`view_all_salesorders`) | Only their own |
| Create sales orders | ✓ | ✓ |
| Edit / discard drafts | Any | Their own |
| Confirm sales (`confirm_salesorder`) | Any draft | Their own drafts |
| Cancel confirmed sales (`cancel_salesorder`) | ✓ | — (403) |
| See available stock | ✓ | ✓ (product and sales pages) |
| See cost prices | ✓ | — |
| Change stock directly | — | — |

In the Django admin, sales orders (with their lines) are **read-only**, like
purchase orders and stock: no adding, editing, deleting or bulk actions.

### Migrations

This module adds `sales.0001_initial` and `inventory.0003_stockmovement_sales_movements`
(new movement types, the `sales_order_item` column and the constraints
above; additive, existing rows already satisfy it). Run
`python manage.py migrate`; role permissions are granted automatically
afterwards.

## Inventory Management (`apps.inventory`)

Current stock for every active product, a per-product stock ledger, and
controlled stock adjustments by Administrators. It builds on the existing
`StockBalance` / `StockMovement` foundation and services; there is no
separate low-stock table and no stored status.

### Stock status

Derived in SQL from the balance and `Product.low_stock_threshold`
(`apps.inventory.services.with_stock_status()`), so it can be filtered on
without a query per product:

| Status | Rule |
| --- | --- |
| Out of stock | quantity = 0 |
| Low stock | 0 < quantity ≤ threshold |
| In stock | quantity > threshold |

A product that has never been received has no `StockBalance` row and
counts as 0 (out of stock).

### Stock adjustments

**StockMovement (extended)**: new types `adjustment_in` (adds stock) and
`adjustment_out` (removes it). Quantities stay positive; the type gives the
direction. A database constraint requires every adjustment to have a
non-empty reason (stored in `notes`) and no purchase or sales order line.

`apps.inventory.services.adjust_stock(product, direction, quantity, reason,
user, expected_quantity=None)`:

1. checks the user has `inventory.adjust_stockbalance` (Administrators),
   the quantity is a whole number > 0 and the reason isn't blank;
2. in one `transaction.atomic()`, locks the product row and its balance
   (`SELECT ... FOR UPDATE`, the project-wide lock order) and re-reads the
   quantity under the lock;
3. refuses if the stock no longer matches `expected_quantity` (the figure
   the Administrator reviewed on the form), so nobody adjusts from a stale
   number;
4. adds or removes stock through the existing `stock_in()` / `stock_out()`
   and records the movement with the acting user and the reason. A
   decrease below zero raises `InsufficientStock`.

All or nothing: if anything fails, neither the balance nor the movement is
saved. The result reports the stock before and after, which the screen
shows after a successful adjustment.

### Routes

All routes require login (anonymous → login page); otherwise 403. Missing
products, and inactive products for users who can't see them, are 404.

| URL | Name | Method | Access |
| --- | --- | --- | --- |
| `/inventory/` | `inventory:stock_list` | GET | Administrator, Sales Employee (`q`: name or SKU; `category`; `status`: `in_stock` / `low_stock` / `out_of_stock`; `page`; 20 per page) |
| `/inventory/<product id>/` | `inventory:stock_detail` | GET | Both; movement history (newest first, 20 per page) Administrators only |
| `/inventory/<product id>/adjust/` | `inventory:stock_adjust` | GET, POST | Administrator |

### Role permissions

| Capability | Administrator | Sales Employee |
| --- | --- | --- |
| View current stock, threshold and status (active products) | ✓ | ✓ (via `products.view_product`) |
| View stock of inactive products | ✓ | — (404) |
| View movement history / stock ledger (`inventory.view_stockmovement`) | ✓ | — (not queried or rendered) |
| Adjust stock (`inventory.adjust_stockbalance`) | ✓ | — (403; also refused by the service) |
| Edit stock in the Django admin | — | — |
| See cost prices | Not shown on inventory screens | — |

Sales Employees are granted no `inventory.*` permission. The Django admin
stays read-only for balances and movements (including adjustments).

### Migrations

This module adds `inventory.0004_stock_adjustments` (the two movement
types, the adjustment constraint and the `adjust_stockbalance`
permission; additive, existing rows already satisfy it). Run
`python manage.py migrate`; the Administrator role receives the new
permission automatically afterwards.

## Dashboard & Reports (`apps.dashboard`)

The authenticated landing page (`/`) is a dashboard, and `/reports/` holds
three read-only reports. The app has no models: every figure is calculated
on request from the existing tables (`apps/dashboard/services.py`) with
aggregate queries. Nothing is cached, stored or denormalised.

### Calculation rules

| Figure | Source |
| --- | --- |
| Sales count / value | **Confirmed** `SalesOrder`s only (drafts and cancelled sales never count; walk-in sales do). Value = Σ `SalesOrderItem.quantity × unit_price`, the price snapshot on each line, never the current selling price. |
| Sales date | `SalesOrder.confirmed_at`: when the sale was confirmed, set by the server, so it can't be backdated. A day runs from local midnight to the next local midnight in `TIME_ZONE` (**Asia/Kolkata** by default, override with `DJANGO_TIME_ZONE`). This month runs from the 1st to the last day of the calendar month. `order_date` stays the business date shown on the order. |
| Ordered value | Σ `PurchaseOrderItem.quantity_ordered × unit_cost` (cost snapshot). |
| Received value | Σ `PurchaseOrderItem.quantity_received × unit_cost`. Never counted for draft orders. |
| Stock, low / out of stock | `StockBalance` via `inventory.services.with_stock_status()`. Products without a balance count as 0. Active products only. |

Sales figures are always scoped with `SalesOrder.objects.visible_to(user)`:
Administrators (`sales.view_all_salesorders`) get every employee's sales,
and everyone else only their own. The scoping is in the query, so a Sales
Employee's request never computes company-wide totals.

### Dashboard

| Section | Administrator | Sales Employee |
| --- | --- | --- |
| Confirmed sales today / this month (count, value in ₹) | All employees | Own only |
| Recent sales (5, any status) | All employees | Own only |
| Stock: active products, units in stock, low-stock, out-of-stock counts | ✓ | ✓ |
| Needs restocking (out-of-stock then low-stock, 10 lowest) | ✓ | ✓ |
| Recent purchase orders (5) with ordered value and status | ✓ | — |

Each section depends on the matching view permission. A user without a
role sees only their name and "No role assigned".

### Reports

All reports are GET-only, paginated (20 per page, filters kept across
pages), require login, and return 403 without permission.

| URL | Name | Access | Filters |
| --- | --- | --- | --- |
| `/reports/sales/` | `dashboard:sales_report` | `sales.view_salesorder` (Administrators: all sales; Sales Employees: own sales) | `start`, `end` |
| `/reports/purchases/` | `dashboard:purchase_report` | `purchasing.view_purchaseorder` (Administrator) | `start`, `end`, `status` (default: all except drafts) |
| `/reports/inventory/` | `dashboard:inventory_report` | `inventory.view_stockbalance` (Administrator) | `q` (name/SKU), `category`, `status` |

- **Sales report:** confirmed sales with number, date, customer (or
  walk-in), created by, status and total. The summary gives the count and
  total value for the whole period, not just the current page.
- **Purchase report:** number, supplier, order date, status, ordered value
  and received value. The summary gives the order count, ordered value,
  received value and the value not yet received.
- **Inventory report:** active products, out-of-stock and low-stock first
  (highlighted), with counts per status and total units for the current
  filters. No cost prices.

**Date filter:** the sales report filters by **confirmation date**; the purchase report by order date. `start` and `end` are inclusive dates (`YYYY-MM-DD`). With
neither parameter the report shows the current month. A parameter sent
empty leaves that side open ("All dates" sends both empty). Dates must lie
between 2000-01-01 and 2100-12-31, and `start` can't be after `end`.
Invalid input is never queried: the report shows the error and falls back
to the current month. Quick ranges: today, this month, last month, this
year. *Reset* returns to the default. Other filters ignore invalid values.

No new permissions or migrations: run `python manage.py migrate` as usual.
