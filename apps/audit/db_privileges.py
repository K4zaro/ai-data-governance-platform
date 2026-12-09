"""Uprawnienia konta aplikacji, uruchamiane przez konto migracyjne."""

from psycopg import sql


def apply_app_privileges(connection, app_user):
    """Wyzeruj prawa do tabel i sekwencji, potem nadaj właściwe uprawnienia."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user, current_database()")
        owner, database = cursor.fetchone()
        if owner == app_user:
            raise ValueError("Uprawnienia musi nadawać konto migracyjne")

        role = sql.Identifier(app_user)
        cursor.execute(sql.SQL("REVOKE ALL ON SCHEMA public FROM {}").format(role))
        cursor.execute(
            sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(role)
        )
        cursor.execute(
            sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {}").format(role)
        )
        cursor.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(database), role
            )
        )
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))

        cursor.execute(
            "SELECT tablename FROM pg_tables "
            "WHERE schemaname = 'public' AND tablename <> 'audit_log'"
        )
        for (table,) in cursor.fetchall():
            cursor.execute(
                sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON {} TO {}").format(
                    sql.Identifier("public", table), role
                )
            )

        cursor.execute("SELECT to_regclass('public.audit_log')")
        if cursor.fetchone()[0] is None:
            raise ValueError("Brak tabeli audit_log; najpierw uruchom migracje")
        cursor.execute(
            "SELECT pg_get_userbyid(relowner) FROM pg_class "
            "WHERE oid = 'public.audit_log'::regclass"
        )
        if cursor.fetchone()[0] == app_user:
            raise ValueError("Konto aplikacji nie może być właścicielem audit_log")
        cursor.execute("REVOKE ALL ON TABLE public.audit_log FROM PUBLIC")
        cursor.execute(
            sql.SQL("GRANT SELECT, INSERT ON TABLE public.audit_log TO {}").format(role)
        )
        cursor.execute(
            sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(role)
        )
