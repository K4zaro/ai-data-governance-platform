from __future__ import annotations

import csv
import io
import re
import tempfile
from collections import Counter
from datetime import date
from pathlib import Path

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

from apps.catalog.demo_credit import (
    COLUMNS,
    DEFECTS,
    DEMO_RULES,
    EMAIL_PATTERN,
    EXPECTED_SCORES,
    PURPOSES,
    ROWS,
    demo_credit_rows,
    write_demo_credit_csv,
)


def generate(seed: int | None = None) -> bytes:
    stream = io.BytesIO()
    if seed is None:
        write_demo_credit_csv(stream)
    else:
        write_demo_credit_csv(stream, seed=seed)
    return stream.getvalue()


def parse(content: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(content.decode("utf-8"))))


class DemoCreditGeneratorTests(SimpleTestCase):
    """Generator zbioru demo „Wnioski kredytowe” (IAP-119)."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.content = generate()
        cls.rows = parse(cls.content)

    def test_same_seed_gives_same_file(self) -> None:
        self.assertEqual(generate(), self.content)
        self.assertEqual(generate(seed=7), generate(seed=7))

    def test_different_seed_gives_different_file(self) -> None:
        self.assertNotEqual(generate(seed=7), self.content)

    def test_header_and_row_count(self) -> None:
        header = self.content.decode("utf-8").splitlines()[0]
        self.assertEqual(header.split(","), list(COLUMNS))
        self.assertEqual(len(self.rows), ROWS)
        self.assertTrue(all(len(row) == len(COLUMNS) for row in self.rows))

    def test_missing_income(self) -> None:
        missing = [row for row in self.rows if row["dochod_miesieczny"] == ""]
        self.assertEqual(len(missing), DEFECTS.missing_income)
        other_empty = [
            (name, row["id_wniosku"]) for row in self.rows for name in COLUMNS
            if name != "dochod_miesieczny" and row[name] == ""
        ]
        self.assertEqual(other_empty, [])

    def test_duplicates_are_exact_copies_after_original(self) -> None:
        ids = [row["id_wniosku"] for row in self.rows]
        duplicated = [key for key, count in Counter(ids).items() if count > 1]
        self.assertEqual(len(ids) - len(set(ids)), DEFECTS.duplicates)
        self.assertEqual(len(duplicated), DEFECTS.duplicates)
        for key in duplicated:
            copies = [row for row in self.rows if row["id_wniosku"] == key]
            self.assertEqual(copies[0], copies[1])

    def test_accuracy_defects_match_demo_rules(self) -> None:
        bad_age = [r for r in self.rows if not 18 <= float(r["wiek"]) <= 100]
        bad_email = [r for r in self.rows if not re.fullmatch(EMAIL_PATTERN, r["email"])]
        bad_purpose = [r for r in self.rows if r["cel_kredytu"] not in PURPOSES]

        self.assertEqual(len(bad_age), DEFECTS.invalid_age)
        self.assertEqual(len(bad_email), DEFECTS.invalid_email)
        self.assertEqual(len(bad_purpose), DEFECTS.invalid_purpose)
        failing = {r["id_wniosku"] for r in bad_age + bad_email + bad_purpose}
        self.assertEqual(len(failing), DEFECTS.accuracy_rows)

    def test_consistency_defects(self) -> None:
        before = [
            r for r in self.rows
            if date.fromisoformat(r["data_decyzji"]) < date.fromisoformat(r["data_wniosku"])
        ]
        self.assertEqual(len(before), DEFECTS.decision_before_application)

    def test_defects_are_in_separate_rows(self) -> None:
        def defects(row) -> int:
            return sum((
                row["dochod_miesieczny"] == "",
                not 18 <= float(row["wiek"]) <= 100,
                not re.fullmatch(EMAIL_PATTERN, row["email"]),
                row["cel_kredytu"] not in PURPOSES,
                date.fromisoformat(row["data_decyzji"]) < date.fromisoformat(row["data_wniosku"]),
            ))

        self.assertTrue(all(defects(row) <= 1 for row in self.rows))
        ids = Counter(row["id_wniosku"] for row in self.rows)
        self.assertTrue(all(defects(row) == 0 for row in self.rows if ids[row["id_wniosku"]] > 1))

    def test_no_real_personal_data(self) -> None:
        for row in self.rows:
            with self.subTest(id=row["id_wniosku"]):
                # PESEL z miesiącem +60 = data urodzenia w XXIII w., nie może należeć do żywej osoby.
                self.assertRegex(row["pesel"], r"^\d{11}$")
                self.assertGreaterEqual(int(row["pesel"][2:4]), 61)
                if "@" in row["email"]:
                    self.assertRegex(row["email"], r"@example\.(com|pl)$")

    def test_demo_rules_cover_both_dimensions(self) -> None:
        self.assertEqual({rule["dimension"] for rule in DEMO_RULES}, {"ACCURACY", "CONSISTENCY"})
        self.assertTrue(all(name in COLUMNS for rule in DEMO_RULES for name in rule["columns"]))

    def test_expected_scores_follow_from_defects(self) -> None:
        cells = ROWS * len(COLUMNS)
        self.assertAlmostEqual(EXPECTED_SCORES["completeness"], (1 - DEFECTS.missing_income / cells) * 100)
        self.assertAlmostEqual(EXPECTED_SCORES["uniqueness"], (ROWS - DEFECTS.duplicates) / ROWS * 100)
        self.assertAlmostEqual(EXPECTED_SCORES["accuracy"], (ROWS - DEFECTS.accuracy_rows) / ROWS * 100)
        self.assertAlmostEqual(
            EXPECTED_SCORES["consistency"], (ROWS - DEFECTS.decision_before_application) / ROWS * 100
        )
        dimensions = [v for k, v in EXPECTED_SCORES.items() if k != "dqs"]
        self.assertAlmostEqual(EXPECTED_SCORES["dqs"], sum(dimensions) / len(dimensions))

    def test_rows_function_matches_file(self) -> None:
        self.assertEqual([list(row.values()) for row in self.rows], demo_credit_rows())


class GenerateDemoCreditCommandTests(SimpleTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "wnioski_kredytowe.csv"

    def test_writes_file_and_reports_expected_scores(self) -> None:
        out = io.StringIO()

        call_command("generate_demo_credit_csv", str(self.path), stdout=out)

        self.assertEqual(self.path.read_bytes(), generate())
        self.assertIn(f"Zapisano {ROWS} wierszy", out.getvalue())
        self.assertIn("dqs 97.65%", out.getvalue())

    def test_refuses_to_overwrite_without_force(self) -> None:
        self.path.write_text("stary plik")

        with self.assertRaises(CommandError):
            call_command("generate_demo_credit_csv", str(self.path), stdout=io.StringIO())
        self.assertEqual(self.path.read_text(), "stary plik")

        call_command("generate_demo_credit_csv", str(self.path), "--force", "--seed", "7", stdout=io.StringIO())
        self.assertEqual(self.path.read_bytes(), generate(seed=7))
