"""``python manage.py generate_synthetic_csv`` - syntetyczny CSV do pomiarów i demo (IAP-81)."""
from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.catalog.synthetic_data import DEFAULT_SEED, write_synthetic_csv

MIB = 1024 * 1024


class Command(BaseCommand):
    help = (
        "Zapisuje syntetyczny plik CSV (wymyślone dane osobowe, które nie mogą należeć do "
        "prawdziwych osób) o zadanej liczbie wierszy albo maksymalnym rozmiarze."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("output", help="Ścieżka pliku wynikowego.")
        limit = parser.add_mutually_exclusive_group(required=True)
        limit.add_argument("--rows", type=int, help="Liczba wierszy danych (bez nagłówka).")
        limit.add_argument(
            "--size-mb",
            type=float,
            help="Maksymalny rozmiar pliku w MiB (jak DATASET_MAX_UPLOAD_MB), np. 50.",
        )
        parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="Ziarno losowania.")
        parser.add_argument(
            "--column-copies", type=int, default=1,
            help="Liczba kopii 16 kolumn (np. 2 daje 32 kolumny).",
        )
        parser.add_argument(
            "--force", action="store_true", help="Nadpisz plik, jeśli już istnieje."
        )

    def handle(
        self, *args, output: str, rows, size_mb, seed: int,
        column_copies: int, force: bool, **options
    ) -> None:
        if rows is not None and rows < 1:
            raise CommandError("Liczba wierszy musi być dodatnia.")
        if size_mb is not None and size_mb <= 0:
            raise CommandError("Rozmiar musi być dodatni.")
        if column_copies < 1:
            raise CommandError("Liczba kopii kolumn musi być dodatnia.")
        path = Path(output)
        if path.exists() and not force:
            raise CommandError(f"Plik {path} już istnieje (użyj --force, żeby go nadpisać).")

        max_bytes = int(size_mb * MIB) if size_mb is not None else None
        with open(path, "wb") as stream:
            stats = write_synthetic_csv(
                stream, rows=rows, max_bytes=max_bytes, seed=seed,
                column_copies=column_copies,
            )

        self.stdout.write(
            f"Zapisano {path}: {stats.rows} wierszy, {stats.bytes_written} B "
            f"({stats.bytes_written / MIB:.2f} MiB)."
        )
