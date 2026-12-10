"""Skonfiguruj konto aplikacji i jego uprawnienia po migracjach."""

import os

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from psycopg import sql

from apps.audit.db_privileges import apply_app_privileges


class Command(BaseCommand):
    help = "Tworzy konto aplikacji i nadaje mu uprawnienia po migracjach"

    def handle(self, *args, **options):
        app_user = os.environ.get("POSTGRES_APP_USER", "")
        app_password = os.environ.get("POSTGRES_APP_PASSWORD", "")
        if not app_user or not app_password:
            raise CommandError("Ustaw POSTGRES_APP_USER i POSTGRES_APP_PASSWORD")

        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_user")
                if cursor.fetchone()[0] == app_user:
                    raise CommandError("Polecenie wymaga konta migracyjnego")
                cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [app_user])
                if cursor.fetchone() is None:
                    cursor.execute(
                        sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(app_user))
                    )
                cursor.execute(
                    sql.SQL("ALTER ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB "
                            "NOCREATEROLE NOREPLICATION NOINHERIT PASSWORD {}").format(
                        sql.Identifier(app_user), sql.Literal(app_password)
                    )
                )
            apply_app_privileges(connection, app_user)

        self.stdout.write(self.style.SUCCESS("Uprawnienia konta aplikacji ustawione"))
