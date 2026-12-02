"""
Create the two application roles as Django Groups.

Permissions are attached to these groups later, by the migrations of the
modules that define them (products, sales, ...). This migration only makes
sure the groups exist in every environment.
"""

from django.db import migrations

ROLE_GROUPS = ["Administrator", "Sales Employee"]


def create_groups(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    for name in ROLE_GROUPS:
        Group.objects.get_or_create(name=name)


def delete_groups(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Group.objects.filter(name__in=ROLE_GROUPS).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0001_initial"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.RunPython(create_groups, delete_groups),
    ]
