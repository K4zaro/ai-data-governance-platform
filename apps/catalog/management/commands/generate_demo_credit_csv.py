"""``python manage.py generate_demo_credit_csv`` - zbiór demo „Wnioski kredytowe” (IAP-91)."""
from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.catalog.demo_credit import (
    DEFAULT_SEED,
    DEFECTS,
    EXPECTED_SCORES,
    write_demo_credit_csv,
)


class Command(BaseCommand):
    help = (
        "Zapisuje zbiór demo „Wnioski kredytowe”: wymyślone dane osobowe ze stałą liczbą wad "
        "(braki w dochodzie, duplikaty, błędne wartości), dzięki czemu wynik oceny znamy z góry."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("output", help="Ścieżka pliku wynikowego, np. wnioski_kredytowe.csv.")
        parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="Ziarno losowania.")
        parser.add_argument("--force", action="store_true", help="Nadpisz plik, jeśli już istnieje.")

    def handle(self, *args, output: str, seed: int, force: bool, **options) -> None:
        path = Path(output)
        if path.exists() and not force:
            raise CommandError(f"Plik {path} już istnieje (użyj --force, żeby go nadpisać).")
        with path.open("wb") as stream:
            rows = write_demo_credit_csv(stream, seed=seed)
        self.stdout.write(self.style.SUCCESS(f"Zapisano {rows} wierszy do {path} (seed {seed})."))
        self.stdout.write(
            f"Wady: {DEFECTS.missing_income} braków dochodu, {DEFECTS.duplicates} duplikatów, "
            f"{DEFECTS.accuracy_rows} wierszy z błędnymi wartościami, "
            f"{DEFECTS.decision_before_application} decyzji przed wnioskiem."
        )
        expected = ", ".join(f"{name} {value}%" for name, value in EXPECTED_SCORES.items())
        self.stdout.write(f"Oczekiwany wynik oceny z regułami demo: {expected}.")
