"""
Server-side role and permission checks.

Roles are Django Groups. Prefer Django's own permission tools for
action-level checks in future views:

    from django.contrib.auth.decorators import permission_required
    @permission_required("sales.add_sale", raise_exception=True)

    from django.contrib.auth.mixins import PermissionRequiredMixin

Use the role helpers below only where access is genuinely about *who the
user is* (e.g. an Administrator-only screen) rather than a specific action.

Superusers are deliberately NOT treated as members of any role here: they
are system-level accounts, not business roles. (Django's has_perm() does
still grant superusers every permission, as usual.)
"""

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied

from .constants import ADMINISTRATOR, ROLE_GROUP_NAMES, SALES_EMPLOYEE


def has_role(user, *role_names):
    """True if the user is an active, authenticated member of any given role."""
    if not (user.is_authenticated and user.is_active):
        return False
    return user.groups.filter(name__in=role_names).exists()


def is_administrator(user):
    return has_role(user, ADMINISTRATOR)


def is_sales_employee(user):
    return has_role(user, SALES_EMPLOYEE)


def get_role_names(user):
    """Role names the user holds, in a stable order (for display)."""
    if not user.is_authenticated:
        return []
    held = set(user.groups.filter(name__in=ROLE_GROUP_NAMES).values_list("name", flat=True))
    return [name for name in ROLE_GROUP_NAMES if name in held]


def role_required(*role_names):
    """
    View decorator: anonymous users are redirected to the login page;
    authenticated users without one of the roles get 403 Forbidden.
    """
    if not role_names:
        raise ValueError("role_required() needs at least one role name.")

    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not has_role(request.user, *role_names):
                raise PermissionDenied
            return view_func(request, *args, **kwargs)

        return login_required(_wrapped)

    return decorator


administrator_required = role_required(ADMINISTRATOR)
sales_employee_required = role_required(SALES_EMPLOYEE)


class RoleRequiredMixin(LoginRequiredMixin):
    """
    Class-based-view equivalent of role_required.

        class StockAdjustView(RoleRequiredMixin, View):
            required_roles = (ADMINISTRATOR,)
    """

    required_roles = ()

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()  # redirect to login
        if not self.required_roles:
            raise ValueError(f"{type(self).__name__}.required_roles is empty.")
        if not has_role(request.user, *self.required_roles):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)
