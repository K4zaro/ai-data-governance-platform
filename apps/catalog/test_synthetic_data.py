from __future__ import annotations

import io
import json
import random
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

from apps.catalog.classification import _account_matches, _nip_matches, _pesel_matches
from apps.catalog.profiling import profile_csv
from apps.catalog.synthetic_data import (
    COLUMNS,
    fake_bank_account,
    fake_nip,
    fake_pesel,
    write_synthetic_csv,
)


def _generate(**kwargs) -> bytes:
    stream = io.BytesIO()
    write_synthetic_csv(stream, **kwargs)
    return stream.getvalue()


class WriteSyntheticCsvTests(SimpleTestCase):
    """Generator syntetycznego CSV do pomiarów profilowania (IAP-81)."""

    def test_writes_requested_number_of_rows(self) -> None:
        stream = io.BytesIO()
        stats = write_synthetic_csv(stream, rows=50)

        lines = stream.getvalue().decode("utf-8").splitlines()
        self.assertEqual(stats.rows, 50)
        self.assertEqual(len(lines), 51)
        self.assertEqual(lines[0].split(","), list(COLUMNS))
        self.assertEqual(stats.bytes_written, len(stream.getvalue()))

    def test_never_exceeds_max_bytes(self) -> None:
        stream = io.BytesIO()
        stats = write_synthetic_csv(stream, max_bytes=10_000)

        self.assertLessEqual(len(stream.getvalue()), 10_000)
        self.assertEqual(stats.bytes_written, len(stream.getvalue()))
        # Kolejny wiersz już by się nie zmieścił: plik jest prawie pełny.
        self.assertGreater(len(stream.getvalue()), 10_000 - 400)

    def test_same_seed_gives_same_file(self) -> None:
        self.assertEqual(_generate(rows=20, seed=7), _generate(rows=20, seed=7))
        self.assertNotEqual(_generate(rows=20, seed=7), _generate(rows=20, seed=8))

    def test_requires_a_limit(self) -> None:
        with self.assertRaises(ValueError):
            write_synthetic_csv(io.BytesIO())

    def test_profiling_detects_synthetic_personal_data(self) -> None:
        profile = profile_csv(io.BytesIO(_generate(rows=500)))

        detected = {column.name: column.detected_type for column in profile.columns}
        self.assertEqual(profile.row_count, 500)
        self.assertEqual(
            {name: detected[name] for name in ("pesel", "email", "telefon", "nip_firmy", "nr_konta")},
            {
                "pesel": "PESEL",
                "email": "EMAIL",
                "telefon": "PHONE",
                "nip_firmy": "NIP",
                "nr_konta": "BANK_ACCOUNT",
            },
        )


class FakeIdentifiersTests(SimpleTestCase):
    """Identyfikatory przechodzą detektory, ale nie mogą należeć do prawdziwych osób i firm."""

    def setUp(self) -> None:
        self.rng = random.Random(1)

    def test_pesel_has_valid_checksum_and_23rd_century_month(self) -> None:
        values = pd.Series([fake_pesel(self.rng, date(1980, 12, 31)) for _ in range(100)])

        self.assertTrue(_pesel_matches(values).all())
        self.assertTrue(values.str.slice(2, 4).eq("72").all())  # grudzień + 60 = rok 2280

    def test_nip_has_valid_checksum_and_nonexistent_tax_office(self) -> None:
        values = pd.Series([fake_nip(self.rng) for _ in range(100)])

        self.assertTrue(_nip_matches(values).all())
        self.assertTrue(values.str.startswith("000-").all())

    def test_bank_account_has_valid_checksum_and_nonexistent_bank(self) -> None:
        values = pd.Series([fake_bank_account(self.rng) for _ in range(100)])

        self.assertTrue(_account_matches(values).all())
        self.assertTrue(values.str.replace(" ", "").str.slice(2, 10).eq("00000000").all())


class SyntheticCsvCommandsTests(SimpleTestCase):
    """Komendy generate_synthetic_csv i benchmark_profiling (IAP-81)."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "synthetic.csv"

    def test_generate_then_benchmark(self) -> None:
        out = io.StringIO()
        call_command("generate_synthetic_csv", str(self.path), rows=200, stdout=out)
        self.assertIn("200 wierszy", out.getvalue())

        out = io.StringIO()
        call_command("benchmark_profiling", str(self.path), repeat=1, stdout=out)
        report = out.getvalue()
        self.assertIn("200 wierszy, 16 kolumn", report)
        self.assertIn("NFR-3", report)
        self.assertNotIn("@example", report)  # raport bez wartości z pliku (NFR-1)

    def test_benchmark_writes_classification_report(self) -> None:
        call_command("generate_synthetic_csv", str(self.path), rows=200, stdout=io.StringIO())
        report_path = self.path.with_suffix(".json")

        call_command(
            "benchmark_profiling", str(self.path), repeat=1,
            report_json=report_path, stdout=io.StringIO(),
        )

        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["rows"], 200)
        self.assertEqual(len(report["columns"]), 16)
        self.assertEqual(report["columns"][3]["name"], "pesel")
        self.assertEqual(report["columns"][3]["classification"], "PII")
        self.assertEqual(report["columns"][3]["detected_type"], "PESEL")
        self.assertEqual(len(report["seconds"]["runs"]), 1)
        self.assertNotIn("@example", report_path.read_text(encoding="utf-8"))

        with self.assertRaises(CommandError):
            call_command(
                "benchmark_profiling", str(self.path), repeat=1,
                report_json=report_path, stdout=io.StringIO(),
            )

    def test_generate_respects_size_limit(self) -> None:
        call_command("generate_synthetic_csv", str(self.path), size_mb=0.05, stdout=io.StringIO())

        self.assertLessEqual(self.path.stat().st_size, int(0.05 * 1024 * 1024))

    def test_generate_wide_file_duplicates_values(self) -> None:
        call_command(
            "generate_synthetic_csv", str(self.path), rows=2,
            column_copies=2, stdout=io.StringIO(),
        )

        with self.path.open(encoding="utf-8") as stream:
            header = stream.readline().strip().split(",")
            first_row = stream.readline().strip().split(",")
        self.assertEqual(len(header), 32)
        self.assertEqual(header[16:], [f"{name}_2" for name in header[:16]])
        self.assertEqual(first_row[:16], first_row[16:])

    def test_generate_does_not_overwrite_without_force(self) -> None:
        self.path.write_bytes(b"x")

        with self.assertRaises(CommandError):
            call_command("generate_synthetic_csv", str(self.path), rows=1, stdout=io.StringIO())
        self.assertEqual(self.path.read_bytes(), b"x")

    def test_benchmark_rejects_missing_file(self) -> None:
        with self.assertRaises(CommandError):
            call_command("benchmark_profiling", str(self.path), stdout=io.StringIO())
