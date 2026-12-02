"""
Keep the role groups and their permissions in place after every `migrate`.

Why post_migrate and not a data migration: Django creates model permissions
in its own post_migrate handler, *after* all migrations have run. A data
migration therefore cannot reliably reference permissions on a fresh
database. This receiver runs after migrate (and after test-database setup
and `flush`), ensures the permissions exist, and attaches them.
"""

from django.apps import apps as global_apps
from django.contrib.auth.management import create_permissions
from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, router

from .constants import (
    ADMINISTRATOR,
    ADMINISTRATOR_PERMISSIONS,
    SALES_EMPLOYEE,
    SALES_EMPLOYEE_PERMISSIONS,
)

ROLE_PERMISSIONS = {
    ADMINISTRATOR: ADMINISTRATOR_PERMISSIONS,
    SALES_EMPLOYEE: SALES_EMPLOYEE_PERMISSIONS,
}


def _app_has_migrated_models(apps, app_label):
    try:
        return any(True for _ in apps.get_app_config(app_label).get_models())
    except LookupError:
        return False


def setup_role_groups(using=DEFAULT_DB_ALIAS, apps=global_apps, **kwargs):
    """
    Idempotently create the role groups and grant their permissions.

    Permissions are only ever *added*. Running this again never removes
    a permission, so a permission a superuser grants by hand is kept.
    """
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    if not router.allow_migrate_model(using, Group):
        return

    # Permissions for these apps are normally created by Django's own
    # post_migrate handler, but don't depend on handler ordering.
    app_labels = {app_label for perms in ROLE_PERMISSIONS.values() for app_label, _ in perms}
    for app_label in app_labels:
        if not _app_has_migrated_models(apps, app_label):
            continue
        create_permissions(
            global_apps.get_app_config(app_label), verbosity=0, using=using, apps=apps
        )

    for group_name, perm_keys in ROLE_PERMISSIONS.items():
        group, _ = Group.objects.using(using).get_or_create(name=group_name)
        perms = []
        for app_label, codename in perm_keys:
            try:
                perms.append(
                    Permission.objects.using(using).get(
                        content_type__app_label=app_label, codename=codename
                    )
                )
            except Permission.DoesNotExist:
                if not _app_has_migrated_models(apps, app_label):
                    # e.g. `migrate accounts` on a fresh database, or an app
                    # migrated back to zero: its permissions can't exist yet.
                    # They are granted on the next full `migrate`.
                    continue
                raise ImproperlyConfigured(
                    f"Permission {app_label}.{codename} for role {group_name!r} "
                    "does not exist."
                ) from None
        group.permissions.add(*perms)
