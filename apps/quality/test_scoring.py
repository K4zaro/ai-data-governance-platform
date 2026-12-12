"""Testy obliczeń wymiarów jakości (IAP-96). Bez bazy: ramki budowane z tekstu CSV."""
import io

from django.test import SimpleTestCase

from apps.catalog.profiling import read_csv_frame
from apps.quality.scoring import ColumnCompleteness, completeness, round_score


def _frame(text: str):
    return read_csv_frame(io.BytesIO(text.encode("utf-8")))


class CompletenessTests(SimpleTestCase):
    def test_full_file_is_100(self):
        result = completeness(_frame("a,b\n1,x\n2,y\n"))

        self.assertEqual(result.score, 100.0)
        self.assertEqual(
            result.columns,
            {"a": ColumnCompleteness(100.0, 0), "b": ColumnCompleteness(100.0, 0)},
        )

    def test_overall_counts_cells_and_each_column_separately(self):
        # 4 wiersze × 2 kolumny = 8 komórek; a: 1 brak, b: 2 braki → 5/8 niepustych.
        result = completeness(_frame("a,b\n1,x\n,y\n3,\n4,\n"))

        self.assertEqual(result.score, 62.5)
        self.assertEqual(result.columns["a"], ColumnCompleteness(75.0, 1))
        self.assertEqual(result.columns["b"], ColumnCompleteness(50.0, 2))

    def test_missing_tokens_ignore_case_and_whitespace(self):
        tokens = ["", "   ", "NULL", "null", "NaN", "None", "NA", "n/a", "N/A"]
        text = "id,v\n" + "".join(f"{i},{t}\n" for i, t in enumerate(tokens))

        result = completeness(_frame(text))

        self.assertEqual(result.columns["v"], ColumnCompleteness(0.0, len(tokens)))

    def test_values_resembling_missing_are_not_missing(self):
        result = completeness(_frame("v,id\n0,1\n-,2\nbrak,3\nnan1,4\nfalse,5\n"))

        self.assertEqual(result.columns["v"], ColumnCompleteness(100.0, 0))

    def test_empty_column_is_0_and_lowers_overall(self):
        result = completeness(_frame("a,pusta\n1,\n2,NULL\n"))

        self.assertEqual(result.columns["pusta"], ColumnCompleteness(0.0, 2))
        self.assertEqual(result.columns["a"], ColumnCompleteness(100.0, 0))
        self.assertEqual(result.score, 50.0)

    def test_file_without_rows_is_not_assessed(self):
        result = completeness(_frame("a,b\n"))

        self.assertIsNone(result.score)
        self.assertEqual(
            result.columns,
            {"a": ColumnCompleteness(None, 0), "b": ColumnCompleteness(None, 0)},
        )

    def test_column_names_match_dataset_column_names(self):
        result = completeness(_frame(" a , b \n1,2\n"))

        self.assertEqual(set(result.columns), {"a", "b"})

    def test_score_is_exact_until_rounded(self):
        result = completeness(_frame("a\n1\nNULL\nNULL\n"))

        self.assertAlmostEqual(result.score, 100 / 3)
        self.assertEqual(round_score(result.score), 33.33)


class RoundScoreTests(SimpleTestCase):
    def test_rounds_to_two_decimals(self):
        self.assertEqual(round_score(100 / 3), 33.33)
        self.assertEqual(round_score(200 / 3), 66.67)
        self.assertEqual(round_score(100.0), 100.0)

    def test_none_stays_none(self):
        self.assertIsNone(round_score(None))
