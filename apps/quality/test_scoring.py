"""Testy obliczeń wymiarów jakości (IAP-96). Bez bazy: ramki budowane z tekstu CSV."""
import io
import json

from django.test import SimpleTestCase

from apps.catalog.profiling import ProfilingError, read_csv_frame
from apps.quality.models import QualityAssessment
from apps.quality.scoring import (
    WARNING_KEY_COLUMNS_MISSING,
    AssessmentResult,
    ColumnCompleteness,
    assess_csv,
    completeness,
    round_score,
    uniqueness,
)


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


class UniquenessTests(SimpleTestCase):
    def test_all_unique_rows_is_100(self):
        result = uniqueness(_frame("a,b\n1,x\n2,x\n1,y\n"))

        self.assertEqual(result.score, 100.0)
        self.assertEqual(result.duplicates, 0)

    def test_distinct_keys_over_rows(self):
        # 1, 2, 2, 3, 3, 3: 3 różne wartości / 6 wierszy (3 duplikaty).
        result = uniqueness(_frame("id,v\n1,a\n2,b\n2,c\n3,d\n3,e\n3,f\n"), ["id"])

        self.assertEqual(result.score, 50.0)
        self.assertEqual(result.duplicates, 3)
        self.assertEqual(result.key_columns, ["id"])

    def test_default_key_is_whole_row(self):
        # Wiersz 3 powtarza wiersz 1; wiersz 2 różni się tylko kolumną b.
        result = uniqueness(_frame("a,b\n1,x\n1,y\n1,x\n"))

        self.assertAlmostEqual(result.score, 200 / 3)
        self.assertEqual(result.duplicates, 1)
        self.assertEqual(result.key_columns, [])

    def test_all_rows_identical(self):
        result = uniqueness(_frame("a,b\n1,x\n1,x\n1,x\n1,x\n1,x\n"))

        self.assertEqual(result.score, 20.0)
        self.assertEqual(result.duplicates, 4)

    def test_multi_column_key(self):
        text = "imie,miasto,wiek\nJan,Kraków,30\nJan,Kraków,31\nJan,Gdańsk,30\n"

        result = uniqueness(_frame(text), ["imie", "miasto"])

        self.assertAlmostEqual(result.score, 200 / 3)
        self.assertEqual(result.duplicates, 1)

    def test_whitespace_is_ignored_but_case_is_not(self):
        result = uniqueness(_frame("id,v\nJan,1\n  Jan  ,2\njan,3\n"), ["id"])

        self.assertEqual(result.duplicates, 1)  # „  Jan  ” = „Jan”, „jan” to inna wartość

    def test_missing_tokens_are_one_value(self):
        result = uniqueness(_frame("id,v\n,1\nNULL,2\nn/a,3\nNone,4\n5,5\n"), ["id"])

        self.assertEqual(result.duplicates, 3)
        self.assertEqual(result.score, 40.0)

    def test_missing_key_column_is_not_assessed(self):
        result = uniqueness(_frame("a,b\n1,x\n1,x\n"), ["a", "brak", "inna"])

        self.assertIsNone(result.score)
        self.assertEqual(result.missing_key_columns, ["brak", "inna"])

    def test_key_matches_cleaned_column_names(self):
        result = uniqueness(_frame(" id ,v\n1,a\n1,b\n"), ["id"])

        self.assertEqual(result.score, 50.0)

    def test_repeated_key_column_counts_once(self):
        result = uniqueness(_frame("id,v\n1,a\n1,b\n2,c\n2,d\n"), ["id", "id"])

        self.assertEqual(result.key_columns, ["id"])
        self.assertEqual(result.score, 50.0)

    def test_file_without_rows_is_not_assessed(self):
        result = uniqueness(_frame("a,b\n"))

        self.assertIsNone(result.score)
        self.assertEqual(result.duplicates, 0)


class RoundScoreTests(SimpleTestCase):
    def test_rounds_to_two_decimals(self):
        self.assertEqual(round_score(100 / 3), 33.33)
        self.assertEqual(round_score(200 / 3), 66.67)
        self.assertEqual(round_score(100.0), 100.0)

    def test_none_stays_none(self):
        self.assertIsNone(round_score(None))


def _assess(text: str, **kwargs) -> AssessmentResult:
    return assess_csv(io.BytesIO(text.encode("utf-8")), **kwargs)


class AssessCsvTests(SimpleTestCase):
    def test_scores_and_column_details(self):
        # 4 wiersze × 2 kolumny: id 0 braków, email 1 brak → 7/8; wiersz 4 powtarza wiersz 1.
        result = _assess("id,email\n1,a@x.pl\n2,\n3,c@x.pl\n1,a@x.pl\n")

        self.assertEqual(result.completeness, 87.5)
        self.assertEqual(result.uniqueness, 75.0)
        self.assertEqual(
            result.column_details,
            {
                "row_count": 4,
                "columns": {
                    "id": {"completeness": 100.0, "missing": 0},
                    "email": {"completeness": 75.0, "missing": 1},
                },
                "uniqueness": {"key_columns": [], "duplicates": 1},
                "warnings": [],
            },
        )

    def test_uses_key_columns(self):
        result = _assess("id,v\n1,a\n1,b\n2,c\n", key_columns=["id"])

        self.assertEqual(result.uniqueness, 66.67)
        self.assertEqual(result.column_details["uniqueness"]["key_columns"], ["id"])

    def test_dimensions_outside_iap_96_are_not_assessed(self):
        result = _assess("a\n1\n")

        self.assertIsNone(result.accuracy)  # IAP-90
        self.assertIsNone(result.consistency)  # IAP-90
        self.assertIsNone(result.timeliness)  # IAP-97
        self.assertIsNone(result.dqs)  # IAP-97

    def test_scores_are_rounded_to_two_decimals(self):
        result = _assess("a,b\n1,x\nNULL,x\nNULL,x\n")

        self.assertEqual(result.completeness, 66.67)  # 4/6
        self.assertEqual(result.uniqueness, 66.67)  # 2/3
        self.assertEqual(result.column_details["columns"]["a"]["completeness"], 33.33)

    def test_missing_key_column_leaves_uniqueness_not_assessed_with_warning(self):
        result = _assess("a,b\n1,x\n", key_columns=["a", "pesel"])

        self.assertIsNone(result.uniqueness)
        self.assertEqual(result.completeness, 100.0)
        [warning] = result.column_details["warnings"]
        self.assertEqual(warning["code"], WARNING_KEY_COLUMNS_MISSING)
        self.assertEqual(warning["columns"], ["pesel"])

    def test_file_without_rows_has_no_scores(self):
        result = _assess("a,b\n")

        self.assertIsNone(result.completeness)
        self.assertIsNone(result.uniqueness)
        self.assertEqual(result.column_details["row_count"], 0)

    def test_column_details_contain_no_file_values(self):
        values = ["90010112345", "jan.kowalski@example.com", "Tajna-Wartosc"]
        text = "pesel,email,uwagi\n" + ",".join(values) + "\n" + ",".join(values) + "\n"

        result = _assess(text)

        stored = json.dumps(result.as_model_fields(), ensure_ascii=False)
        for value in values:
            self.assertNotIn(value, stored)

    def test_model_fields_match_quality_assessment(self):
        fields = _assess("a\n1\n").as_model_fields()

        model_fields = {f.name for f in QualityAssessment._meta.get_fields()}
        self.assertLessEqual(set(fields), model_fields)
        json.dumps(fields)  # column_details musi dać się zapisać jako JSON

    def test_unreadable_file_raises_profiling_error(self):
        with self.assertRaises(ProfilingError):
            _assess("")
