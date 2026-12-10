"""Testy: schemat tworzy właściciel, testy wykonuje konto aplikacji."""

import os

from django.db import connection
from django.test.runner import DiscoverRunner

from apps.audit.db_privileges import apply_app_privileges


class AppRoleTestRunner(DiscoverRunner):
    def setup_databases(self, **kwargs):
        old_config = super().setup_databases(**kwargs)
        app_user = os.environ["POSTGRES_APP_USER"]
        app_password = os.environ["POSTGRES_APP_PASSWORD"]
        apply_app_privileges(connection, app_user)
        self.owner_credentials = {
            key: connection.settings_dict[key] for key in ("USER", "PASSWORD")
        }
        connection.close()
        connection.settings_dict.update(USER=app_user, PASSWORD=app_password)
        return old_config

    def teardown_databases(self, old_config, **kwargs):
        connection.close()
        connection.settings_dict.update(self.owner_credentials)
        return super().teardown_databases(old_config, **kwargs)
