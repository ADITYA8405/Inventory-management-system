from django import forms
from django.contrib.auth.forms import (
    AdminUserCreationForm,
    AuthenticationForm,
    UserChangeForm,
)

from .constants import ROLE_GROUP_NAMES
from .models import User


class LoginForm(AuthenticationForm):
    """Django's AuthenticationForm with Bootstrap classes; logic unchanged."""

    def __init__(self, request=None, *args, **kwargs):
        super().__init__(request, *args, **kwargs)
        self.fields["username"].widget.attrs.update(
            {"class": "form-control", "autocomplete": "username"}
        )
        self.fields["password"].widget.attrs.update(
            {"class": "form-control", "autocomplete": "current-password"}
        )


class SingleRoleMixin:
    """A user holds at most one business role."""

    def clean_groups(self):
        groups = self.cleaned_data.get("groups")
        if groups is None:
            return groups
        roles = [g.name for g in groups if g.name in ROLE_GROUP_NAMES]
        if len(roles) > 1:
            raise forms.ValidationError(
                "Assign only one role: %(roles)s.",
                params={"roles": " or ".join(ROLE_GROUP_NAMES)},
                code="multiple_roles",
            )
        return groups


class EmployeeCreationForm(SingleRoleMixin, AdminUserCreationForm):
    class Meta(AdminUserCreationForm.Meta):
        model = User


class EmployeeChangeForm(SingleRoleMixin, UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User
