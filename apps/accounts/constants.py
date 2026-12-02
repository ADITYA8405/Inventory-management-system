"""
Role names and role permissions shared by application code.

Historical migrations (e.g. 0002_create_role_groups) keep their own copies of
these names on purpose: a migration must keep doing exactly what it did when
it was written, even if these constants change later.
"""

ADMINISTRATOR = "Administrator"
SALES_EMPLOYEE = "Sales Employee"

ROLE_GROUP_NAMES = (ADMINISTRATOR, SALES_EMPLOYEE)

# Django model permissions per role, as (app_label, codename).
# Never grant delete_*: records are deactivated (is_active=False), not deleted.
#
# Administrator:
#   - view/add/change users: create accounts, reset passwords, assign roles,
#     deactivate employees.
#   - view groups only: editing a group's permissions would let an
#     Administrator grant themselves anything.
#   - view/add/change categories and products (deactivating is a change).
#   - view/add/change suppliers and customers (deactivating is a change).
#   - purchase orders: view, add (draft), change (edit draft, submit) and the
#     custom receive_purchaseorder; view order lines (admin inline).
#   - stock: view balances and movements (the stock ledger), plus the custom
#     adjust_stockbalance for controlled stock adjustments with a reason.
#     Stock changes only through receiving, sales and adjustments
#     (apps.inventory.services), never by editing these records.
#   - sales orders: view, add, change (drafts), the custom confirm/cancel
#     permissions and view_all_salesorders (every employee's orders); view
#     order lines (admin inline).
ADMINISTRATOR_PERMISSIONS = (
    ("accounts", "view_user"),
    ("accounts", "add_user"),
    ("accounts", "change_user"),
    ("auth", "view_group"),
    ("products", "view_category"),
    ("products", "add_category"),
    ("products", "change_category"),
    ("products", "view_product"),
    ("products", "add_product"),
    ("products", "change_product"),
    ("parties", "view_supplier"),
    ("parties", "add_supplier"),
    ("parties", "change_supplier"),
    ("parties", "view_customer"),
    ("parties", "add_customer"),
    ("parties", "change_customer"),
    ("purchasing", "view_purchaseorder"),
    ("purchasing", "add_purchaseorder"),
    ("purchasing", "change_purchaseorder"),
    ("purchasing", "receive_purchaseorder"),
    ("purchasing", "view_purchaseorderitem"),
    ("inventory", "view_stockbalance"),
    ("inventory", "view_stockmovement"),
    ("inventory", "adjust_stockbalance"),
    ("sales", "view_salesorder"),
    ("sales", "add_salesorder"),
    ("sales", "change_salesorder"),
    ("sales", "confirm_salesorder"),
    ("sales", "cancel_salesorder"),
    ("sales", "view_all_salesorders"),
    ("sales", "view_salesorderitem"),
)

# Sales Employee: browse the catalogue (with available stock), browse and
# register customers (but not edit or deactivate them), and create, edit and
# confirm their *own* sales orders (without view_all_salesorders they only
# ever see orders they created). No cancelling confirmed sales, and no
# supplier, purchasing or stock-ledger access, and no stock adjustments.
# They see current stock levels (product, sales and inventory screens)
# through products.view_product, not through any inventory permission. Views additionally restrict
# them to active records (seeing inactive ones requires change_*).
SALES_EMPLOYEE_PERMISSIONS = (
    ("products", "view_category"),
    ("products", "view_product"),
    ("parties", "view_customer"),
    ("parties", "add_customer"),
    ("sales", "view_salesorder"),
    ("sales", "add_salesorder"),
    ("sales", "change_salesorder"),
    ("sales", "confirm_salesorder"),
)
