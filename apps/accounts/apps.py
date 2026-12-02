from django.apps import AppConfig
from django.db.models.signals import post_migrate


class AccountsConfig(AppConfig):
    name = "apps.accounts"
    # Keeps the app label "accounts" so AUTH_USER_MODEL = "accounts.User".
    label = "accounts"
    verbose_name = "Accounts"

    def ready(self):
        from .signals import setup_role_groups

        # sender=self: run once per migrate, after this app's turn.
        post_migrate.connect(
            setup_role_groups,
            sender=self,
            dispatch_uid="accounts.setup_role_groups",
        )
