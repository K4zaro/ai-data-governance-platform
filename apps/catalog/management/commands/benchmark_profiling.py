"""``python manage.py benchmark_profiling`` - czas i szczytowa pamięć profilowania pliku (IAP-81).

Mierzy ``profile_csv`` w bieżącym procesie, czyli tak, jak liczy je proces potomny workera
Celery. Pamięć to szczytowy RSS procesu (``getrusage``, tylko Linux, np. w kontenerze
``worker``); osobno podajemy szczyt RSS sprzed profilowania (sam Django), bo szczyt
końcowy obejmuje oba.
Opcjonalny raport JSON zawiera również klasyfikację kolumn, ale nigdy wartości komórek (NFR-1).
"""
from __future__ import annotations

import hashlib
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.catalog.profiling import ProfilingError, profile_csv

MIB = 1024 * 1024
# NFR-3: ocena zbioru do 100 000 wierszy w mniej niż 15 s.
NFR3_MAX_ROWS = 100_000
NFR3_MAX_SECONDS = 15.0
# IAP-81: proponowany próg pamięci, powyżej którego czytamy plik kawałkami (chunksize).
DEFAULT_MEMORY_LIMIT_MB = 1024


def peak_rss_bytes() -> int | None:
    """Szczytowy RSS bieżącego procesu w bajtach albo ``None``, gdy system go nie podaje."""
    try:
        import resource
    except ImportError:  # Windows: mierz w kontenerze albo przez docker stats
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Linux podaje KiB, macOS bajty.
    return peak if sys.platform == "darwin" else peak * 1024


class Command(BaseCommand):
    help = "Mierzy czas i szczytową pamięć profilowania pliku CSV (porównanie z NFR-3)."

    def add_arguments(self, parser) -> None:
        parser.add_argument("path", help="Plik CSV do profilowania.")
        parser.add_argument(
            "--repeat", type=int, default=3, help="Liczba przebiegów (czas: min i mediana)."
        )
        parser.add_argument(
            "--memory-limit-mb",
            type=int,
            default=DEFAULT_MEMORY_LIMIT_MB,
            help="Próg szczytowej pamięci procesu w MiB (domyślnie 1024).",
        )
        parser.add_argument(
            "--report-json",
            type=Path,
            help="Zapisz czas i klasyfikację kolumn w raporcie JSON; nie nadpisuj istniejącego pliku.",
        )

    def handle(
        self, *args, path: str, repeat: int, memory_limit_mb: int,
        report_json: Path | None, **options
    ) -> None:
        if repeat < 1:
            raise CommandError("Liczba przebiegów musi być dodatnia.")
        file_path = Path(path)
        if not file_path.is_file():
            raise CommandError(f"Plik {file_path} nie istnieje.")
        if report_json is not None and report_json.exists():
            raise CommandError(f"Raport {report_json} już istnieje.")

        baseline = peak_rss_bytes()
        timings = []
        profile = None
        for _ in range(repeat):
            with open(file_path, "rb") as stream:
                started = time.perf_counter()
                try:
                    profile = profile_csv(stream)
                except ProfilingError as exc:
                    raise CommandError(f"Profilowanie nie powiodło się: {exc}") from None
                timings.append(time.perf_counter() - started)
        peak = peak_rss_bytes()

        size = file_path.stat().st_size
        best, median = min(timings), statistics.median(timings)
        lines = [
            f"Plik: {file_path.name}, {size / MIB:.2f} MiB, {profile.row_count} wierszy, "
            f"{len(profile.columns)} kolumn.",
            f"Czas profile_csv (przebiegów: {repeat}): min {best:.2f} s, mediana {median:.2f} s, "
            f"max {max(timings):.2f} s.",
            f"Przepustowość: {profile.row_count / median:,.0f} wierszy/s, "
            f"{size / MIB / median:.1f} MiB/s.",
        ]
        if peak is None:
            lines.append("Pamięć: system nie podaje szczytowego RSS (uruchom w kontenerze).")
        else:
            verdict = "OK" if peak <= memory_limit_mb * MIB else "PRZEKROCZONY"
            lines.append(
                f"Pamięć: szczytowy RSS procesu {peak / MIB:.0f} MiB (szczyt przed profilowaniem "
                f"{baseline / MIB:.0f} MiB, przyrost {(peak - baseline) / MIB:.0f} MiB); "
                f"próg {memory_limit_mb} MiB: {verdict}."
            )
        if profile.row_count <= NFR3_MAX_ROWS:
            verdict = "OK" if median < NFR3_MAX_SECONDS else "PRZEKROCZONY"
            lines.append(f"NFR-3 (< {NFR3_MAX_SECONDS:g} s dla <= {NFR3_MAX_ROWS} wierszy): {verdict}.")
        else:
            lines.append(
                f"NFR-3 dotyczy plików do {NFR3_MAX_ROWS} wierszy; ten ma więcej "
                f"(mediana {median:.2f} s, dla porównania)."
            )
        self.stdout.write("\n".join(lines))
        if report_json is not None:
            with file_path.open("rb") as stream:
                checksum = hashlib.file_digest(stream, "sha256").hexdigest()
            head_path = Path(".git/HEAD")
            revision = None
            if head_path.is_file():
                head = head_path.read_text(encoding="utf-8").strip()
                if head.startswith("ref: "):
                    ref_path = Path(".git", head.removeprefix("ref: "))
                    if ref_path.is_file():
                        revision = ref_path.read_text(encoding="utf-8").strip()
                else:
                    revision = head
            report = {
                "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
                "git_revision": revision,
                "file_name": file_path.name,
                "sha256": checksum,
                "size_bytes": size,
                "rows": profile.row_count,
                "columns": [
                    {
                        "name": column.name,
                        "classification": column.classification,
                        "detected_type": column.detected_type,
                    }
                    for column in profile.columns
                ],
                "seconds": {
                    "runs": timings,
                    "min": best,
                    "median": median,
                    "max": max(timings),
                },
            }
            report_json.parent.mkdir(parents=True, exist_ok=True)
            report_json.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            self.stdout.write(f"Zapisano raport: {report_json}.")
