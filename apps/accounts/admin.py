"""
Employee account management in the Django admin.

Built on Django's UserAdmin (standard password hashing, password-change
view, etc.) with guards so a non-superuser Administrator cannot escalate
their own privileges:

- is_superuser and user_permissions are not shown to non-superusers.
- Superuser accounts are invisible to non-superusers, so they cannot reset
  a superuser's password or deactivate one.
- Only the role groups can be assigned by non-superusers.
- is_staff is derived from the role (see sync_staff_status), never typed in.
- Accounts are deactivated (is_active=False), not deleted.
"""

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import Group

from .constants import ADMINISTRATOR, ROLE_GROUP_NAMES
from .forms import EmployeeChangeForm, EmployeeCreationForm
from .models import User

SUPERUSER_ONLY_FIELDS = ("is_superuser", "user_permissions")


def sync_staff_status(user):
    """
    Admin-site access follows the role: Administrators (and superusers)
    are staff; everyone else, including Sales Employees, is not.
    """
    should_be_staff = user.is_superuser or user.groups.filter(name=ADMINISTRATOR).exists()
    if user.is_staff != should_be_staff:
        user.is_staff = should_be_staff
        user.save(update_fields=["is_staff"])


@admin.register(User)
class EmployeeAdmin(UserAdmin):
    form = EmployeeChangeForm
    add_form = EmployeeCreationForm

    fieldsets = (
        (None, {"fields": ("username", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name", "email")}),
        (
            "Role and access",
            {
                "fields": ("groups", "is_active", "is_staff", "is_superuser", "user_permissions"),
                "description": (
                    "Choose one role. Admin-site access (staff status) is set "
                    "automatically from the role. To remove an employee's access, "
                    "untick Active instead of deleting the account."
                ),
            },
        ),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "username",
                    "first_name",
                    "last_name",
                    "email",
                    "groups",
                    "usable_password",
                    "password1",
                    "password2",
                ),
            },
        ),
    )
    readonly_fields = ("is_staff", "last_login", "date_joined")
    list_display = ("username", "first_name", "last_name", "email", "role", "is_active", "is_staff")
    list_filter = ("is_active", "groups", "is_staff", "is_superuser")

    @admin.display(description="Role")
    def role(self, obj):
        held = {group.name for group in obj.groups.all()}  # uses the prefetch
        return ", ".join(name for name in ROLE_GROUP_NAMES if name in held) or "—"

    def get_queryset(self, request):
        qs = super().get_queryset(request).prefetch_related("groups")
        if not request.user.is_superuser:
            qs = qs.filter(is_superuser=False)
        return qs

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if request.user.is_superuser:
            return fieldsets
        return tuple(
            (name, {**opts, "fields": tuple(f for f in opts["fields"] if f not in SUPERUSER_ONLY_FIELDS)})
            for name, opts in fieldsets
        )

    def get_list_filter(self, request):
        if request.user.is_superuser:
            return self.list_filter
        return tuple(f for f in self.list_filter if f != "is_superuser")

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "groups" and not request.user.is_superuser:
            kwargs["queryset"] = Group.objects.filter(name__in=ROLE_GROUP_NAMES)
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        sync_staff_status(form.instance)

    def has_delete_permission(self, request, obj=None):
        # Deactivate, don't delete. Superusers keep the ability for
        # exceptional cleanup (e.g. an account created by mistake).
        return request.user.is_superuser and super().has_delete_permission(request, obj)
