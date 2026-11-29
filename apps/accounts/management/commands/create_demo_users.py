import os

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.roles import ROLE_NAMES, Role


class Command(BaseCommand):
    help = (
        "Tworzy po jednym koncie demo na rolę. "
        "Wymaga zmiennej środowiskowej DEMO_USER_PASSWORD."
    )

    def handle(self, *args, **options):
        if not settings.DEMO_MODE:
            raise CommandError("Tryb demo jest wyłączony. Ustaw DEMO_MODE=true.")

        password = os.environ.get("DEMO_USER_PASSWORD", "")
        if not password:
            raise CommandError("Ustaw DEMO_USER_PASSWORD przed utworzeniem kont demo.")

        User = get_user_model()
        for role in Role:
            username = f"demo_{role.value.lower()}"
            try:
                validate_password(password, user=User(username=username))
            except ValidationError as exc:
                raise CommandError("Hasło kont demo nie spełnia wymagań: " + "; ".join(exc.messages)) from exc

        groups = {group.name: group for group in Group.objects.filter(name__in=ROLE_NAMES)}
        missing_roles = set(ROLE_NAMES) - groups.keys()
        if missing_roles:
            raise CommandError(
                "Brakuje grup ról: " + ", ".join(sorted(missing_roles)) + ". Uruchom migrate."
            )

        results = []
        with transaction.atomic():
            for role in Role:
                username = f"demo_{role.value.lower()}"
                try:
                    user = User.objects.get(username=username)
                except User.DoesNotExist:
                    user = User.objects.create_user(
                        username=username,
                        password=password,
                        is_staff=role is Role.ADMIN,
                    )
                    user.groups.add(groups[role.value])
                    results.append(f"Utworzono konto {username} ({role.value}).")
                else:
                    assigned_roles = set(user.groups.values_list("name", flat=True))
                    if assigned_roles != {role.value}:
                        raise CommandError(
                            f"Konto {username} już istnieje z innymi grupami; nie zmieniono jego uprawnień."
                        )
                    if role is Role.ADMIN and not user.is_staff:
                        user.is_staff = True
                        user.save(update_fields=["is_staff"])
                        results.append(f"Konto {username} otrzymało dostęp do panelu admina.")
                    else:
                        results.append(f"Konto {username} już istnieje; pozostawiono je bez zmian.")

        for result in results:
            self.stdout.write(result)
