from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """
    Project user model.

    Intentionally identical to Django's default user for now. Defining it up
    front (before the first migration) means fields can be added later with
    an ordinary migration instead of a risky swap of AUTH_USER_MODEL.

    Roles (Administrator, Sales Employee) are Django Groups, not fields here;
    see migrations/0002_create_role_groups.py.
    """
