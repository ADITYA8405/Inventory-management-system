from django.contrib.auth.models import Group

from apps.accounts.admin import sync_staff_status
from apps.accounts.models import User

# Test-only credential; never a real employee password.
PASSWORD = "Test-only-pass-9472!"


def make_user(username, role=None, **extra):
    """Create a temporary user, optionally in a role, with staff synced to role."""
    user = User.objects.create_user(username=username, password=PASSWORD, **extra)
    if role:
        user.groups.add(Group.objects.get(name=role))
    sync_staff_status(user)
    user.refresh_from_db()
    return user
