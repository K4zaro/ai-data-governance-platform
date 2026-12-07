"""``python manage.py requeue_stuck_versions`` - ręczne ponowienie profilowania (IAP-79)."""
from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError

from apps.catalog.recovery import requeue_stuck_versions


class Command(BaseCommand):
    help = (
        "Ponownie zleca profilowanie wersji zbiorów, które utknęły w PENDING albo RUNNING "
        "dłużej niż próg (domyślnie DATASET_PROFILING_STUCK_MINUTES)."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--minutes",
            type=int,
            default=None,
            help="Próg w minutach (nadpisuje DATASET_PROFILING_STUCK_MINUTES).",
        )

    def handle(self, *args, minutes: int | None = None, **options) -> None:
        if minutes is not None and minutes < 1:
            raise CommandError("Próg musi być dodatnią liczbą minut.")
        threshold = timedelta(minutes=minutes) if minutes is not None else None

        result = requeue_stuck_versions(threshold)

        self.stdout.write(
            f"Próg: {result.threshold_minutes:g} min. Znaleziono: {result.found}, "
            f"cofnięto z RUNNING: {len(result.reset_running_ids)}, "
            f"zlecono ponownie: {len(result.requeued_ids)}, "
            f"błędy kolejki: {len(result.failed_ids)}."
        )
        if result.failed_ids:
            ids = ", ".join(str(pk) for pk in result.failed_ids)
            raise CommandError(f"Nie udało się zlecić profilowania wersji: {ids}.")
