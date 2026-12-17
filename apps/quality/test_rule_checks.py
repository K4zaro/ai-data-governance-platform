"""Testy wykonywania reguł jakości (IAP-90 / IAP-114). Bez bazy: reguły to proste obiekty."""
import io
import json
import time
from types import SimpleNamespace

from django.test import SimpleTestCase

from apps.catalog.profiling import read_csv_frame
from apps.quality import rule_checks
from apps.quality.rule_checks import run_rules
from apps.quality.scoring import assess_frame

ACC, CON = "ACCURACY", "CONSISTENCY"


def _frame(text: str):
    return read_csv_frame(io.BytesIO(text.encode("utf-8")))


def _rule(kind, columns, params, rule_id=1, dimension=None):
    if dimension is None:
        dimension = CON if kind == "CROSS_COLUMN" else ACC
    return SimpleNamespace(id=rule_id, dimension=dimension, kind=kind, columns=columns, params=params)


def _violations(csv_text, rule):
    """Liczba naruszeń jednej reguły (None = pominięta)."""
    return run_rules(_frame(csv_text), [rule]).outcomes[0].violations


class RangeTests(SimpleTestCase):
    def test_counts_values_outside_range_and_non_numbers(self):
        csv = "age\n10\n-1\n121\nabc\n120\n0\n"
        rule = _rule("RANGE", ["age"], {"min": 0, "max": 120})
        self.assertEqual(_violations(csv, rule), 3)  # -1, 121, abc

    def test_decimal_comma_and_whitespace(self):
        csv = 'x\n"3,5"\n 4.2 \n"5,1"\n'
        rule = _rule("RANGE", ["x"], {"min": 3, "max": 5})
        self.assertEqual(_violations(csv, rule), 1)  # 5,1

    def test_one_sided_bounds(self):
        csv = "x\n1\n5\n9\n"
        self.assertEqual(_violations(csv, _rule("RANGE", ["x"], {"min": 5, "max": None})), 1)
        self.assertEqual(_violations(csv, _rule("RANGE", ["x"], {"min": None, "max": 5})), 1)

    def test_empty_cells_do_not_break_rule(self):
        csv = "x\n\n  \nN/A\n5\n"
        self.assertEqual(_violations(csv, _rule("RANGE", ["x"], {"min": 0, "max": 10})), 0)

    def test_without_any_bound_rule_is_invalid(self):
        outcome = run_rules(_frame("x\n1\n"), [_rule("RANGE", ["x"], {})]).outcomes[0]
        self.assertIsNone(outcome.violations)
        self.assertEqual(outcome.warning_code, rule_checks.WARNING_RULE_INVALID)


class RegexTests(SimpleTestCase):
    def test_whole_value_must_match(self):
        csv = "zip\n00-123\n00-1234\nx00-123\n"
        rule = _rule("REGEX", ["zip"], {"pattern": r"\d{2}-\d{3}"})
        self.assertEqual(_violations(csv, rule), 2)  # fullmatch, nie search

    def test_inline_ignore_case_flag(self):
        rule = _rule("REGEX", ["c"], {"pattern": r"(?i)pl|de"})
        self.assertEqual(_violations("c\nPL\nde\nfr\n", rule), 1)

    def test_values_trimmed_and_empty_ignored(self):
        rule = _rule("REGEX", ["c"], {"pattern": r"\d+"})
        self.assertEqual(_violations("c\n 12 \n\nnull\n", rule), 0)

    def test_invalid_pattern_skips_rule(self):
        outcome = run_rules(_frame("c\na\n"), [_rule("REGEX", ["c"], {"pattern": "("})]).outcomes[0]
        self.assertIsNone(outcome.violations)
        self.assertEqual(outcome.warning_code, rule_checks.WARNING_RULE_INVALID)

    def test_catastrophic_pattern_times_out_and_is_skipped(self):
        frame = _frame("c\n" + "a" * 40 + "!\n")
        rule = _rule("REGEX", ["c"], {"pattern": "(a|aa)+"})
        old = rule_checks.REGEX_TIMEOUT_SECONDS
        rule_checks.REGEX_TIMEOUT_SECONDS = 0.2
        self.addCleanup(setattr, rule_checks, "REGEX_TIMEOUT_SECONDS", old)
        started = time.monotonic()
        result = run_rules(frame, [rule])
        self.assertLess(time.monotonic() - started, 5)
        outcome = result.outcomes[0]
        self.assertIsNone(outcome.violations)
        self.assertEqual(outcome.warning_code, rule_checks.WARNING_RULE_TIMEOUT)
        self.assertIsNone(result.accuracy.score)  # pominięta reguła nie liczy się do wymiaru
        self.assertEqual(result.accuracy.skipped, 1)


class RegexBudgetTests(SimpleTestCase):
    def test_total_budget_stops_rule_even_if_each_value_is_fast(self):
        old = rule_checks.REGEX_TOTAL_TIMEOUT_SECONDS
        rule_checks.REGEX_TOTAL_TIMEOUT_SECONDS = 0.0
        self.addCleanup(setattr, rule_checks, "REGEX_TOTAL_TIMEOUT_SECONDS", old)
        rule = _rule("REGEX", ["c"], {"pattern": r"\d"})
        outcome = run_rules(_frame("c\n1\n"), [rule]).outcomes[0]
        self.assertEqual(outcome.warning_code, rule_checks.WARNING_RULE_TIMEOUT)


class MalformedRuleTests(SimpleTestCase):
    def test_wrongly_typed_rule_is_skipped_not_crashing(self):
        bad_rules = [
            _rule("CROSS_COLUMN", ["a", "b"], {"operator": ["<"], "compare_as": "number"}),
            _rule("RANGE", ["a"], ["x"]),
            _rule("RANGE", "ab", {"min": 0}),
            _rule("RANGE", ["a"], {"min": 0}, dimension="accuracy"),
            _rule("RANGE", ["a"], {"min": {}}),
        ]
        result = run_rules(_frame("a,b\n1,2\n"), bad_rules)
        self.assertEqual(
            [o.warning_code for o in result.outcomes], [rule_checks.WARNING_RULE_INVALID] * 5
        )
        self.assertIsNone(result.accuracy.score)


class ParamSafetyTests(SimpleTestCase):
    def test_deeply_nested_pattern_skips_rule_not_crash(self):
        rule = _rule("REGEX", ["c"], {"pattern": "(" * 1000 + ")" * 1000})
        outcome = run_rules(_frame("c\na\n"), [rule]).outcomes[0]
        self.assertEqual(outcome.warning_code, rule_checks.WARNING_RULE_INVALID)

    def test_non_boolean_ignore_case_is_invalid(self):
        rule = _rule("ALLOWED_VALUES", ["c"], {"values": ["a"], "ignore_case": "false"})
        outcome = run_rules(_frame("c\nA\n"), [rule]).outcomes[0]
        self.assertEqual(outcome.warning_code, rule_checks.WARNING_RULE_INVALID)


class OverflowTests(SimpleTestCase):
    def test_huge_or_infinite_range_params_skip_rule_not_crash(self):
        rules = [
            _rule("RANGE", ["a"], {"min": 10**400}, rule_id=1),
            _rule("RANGE", ["a"], {"max": 10**400}, rule_id=2),
            _rule("RANGE", ["a"], {"min": "1e999"}, rule_id=3),
            _rule("RANGE", ["a"], {"max": float("inf")}, rule_id=4),
            _rule("RANGE", ["a"], {"min": 0}, rule_id=5),
        ]
        result = run_rules(_frame("a\n1\n-1\n"), rules)
        self.assertEqual(
            [o.warning_code for o in result.outcomes],
            [rule_checks.WARNING_RULE_INVALID] * 4 + [None],
        )
        self.assertEqual(result.outcomes[4].violations, 1)  # pozostałe reguły działają dalej
        self.assertEqual(result.accuracy.score, 50.0)

    def test_overflow_anywhere_in_rule_is_caught_by_safety_net(self):
        def overflow(value):
            raise OverflowError

        old = rule_checks._number
        rule_checks._number = overflow
        self.addCleanup(setattr, rule_checks, "_number", old)
        outcome = run_rules(_frame("a\n1\n"), [_rule("RANGE", ["a"], {"min": 0})]).outcomes[0]
        self.assertEqual(outcome.warning_code, rule_checks.WARNING_RULE_INVALID)

    def test_infinite_cell_breaks_range_rule(self):
        csv = "a\n1\n1e999\n-1e999\n"
        self.assertEqual(_violations(csv, _rule("RANGE", ["a"], {"min": 0})), 2)
        self.assertEqual(_violations(csv, _rule("RANGE", ["a"], {"max": 5})), 2)

    def test_infinite_cell_breaks_number_relation(self):
        csv = "a,b\n1e999,1e999\n1,2\n"
        rule = _rule("CROSS_COLUMN", ["a", "b"], {"operator": "<=", "compare_as": "number"})
        self.assertEqual(_violations(csv, rule), 1)


class AllowedValuesTests(SimpleTestCase):
    def test_case_sensitive_by_default(self):
        rule = _rule("ALLOWED_VALUES", ["c"], {"values": ["PL", "DE"]})
        self.assertEqual(_violations("c\nPL\npl\nDE\n", rule), 1)

    def test_ignore_case(self):
        rule = _rule("ALLOWED_VALUES", ["c"], {"values": ["PL"], "ignore_case": True})
        self.assertEqual(_violations("c\nPL\npl\nde\n", rule), 1)

    def test_trims_values_and_skips_empty(self):
        rule = _rule("ALLOWED_VALUES", ["c"], {"values": [" K ", "M"]})
        self.assertEqual(_violations("c\n K\nM \n\nnull\nX\n", rule), 1)

    def test_empty_dictionary_is_invalid(self):
        outcome = run_rules(_frame("c\na\n"), [_rule("ALLOWED_VALUES", ["c"], {"values": []})]).outcomes[0]
        self.assertEqual(outcome.warning_code, rule_checks.WARNING_RULE_INVALID)


class CrossColumnTests(SimpleTestCase):
    def test_number_relation_with_decimal_comma(self):
        csv = 'a,b\n1,2\n"2,5",2\n3,3\n'
        self.assertEqual(_violations(csv, _rule("CROSS_COLUMN", ["a", "b"], {"operator": "<", "compare_as": "number"})), 2)
        self.assertEqual(_violations(csv, _rule("CROSS_COLUMN", ["a", "b"], {"operator": "<=", "compare_as": "number"})), 1)

    def test_all_operators(self):
        csv = "a,b\n1,2\n2,2\n3,2\n"
        expected = {"<": 2, "<=": 1, "=": 2, "!=": 1, ">=": 1, ">": 2}
        for op, count in expected.items():
            with self.subTest(op=op):
                rule = _rule("CROSS_COLUMN", ["a", "b"], {"operator": op, "compare_as": "number"})
                self.assertEqual(_violations(csv, rule), count)

    def test_date_relation_iso(self):
        csv = "start,end\n2026-01-01,2026-01-02\n2026-03-01,2026-02-01\n2026-01-01T10:00:00,2026-01-01\n"
        rule = _rule("CROSS_COLUMN", ["start", "end"], {"operator": "<=", "compare_as": "date"})
        self.assertEqual(_violations(csv, rule), 2)

    def test_unparsable_date_breaks_rule(self):
        csv = "start,end\n2026-01-01,2026-01-02\n01.02.2026,2026-02-01\n"
        rule = _rule("CROSS_COLUMN", ["start", "end"], {"operator": "<=", "compare_as": "date"})
        self.assertEqual(_violations(csv, rule), 1)

    def test_unparsable_number_breaks_rule_even_for_not_equal(self):
        csv = "a,b\nx,1\n1,2\n"
        rule = _rule("CROSS_COLUMN", ["a", "b"], {"operator": "!=", "compare_as": "number"})
        self.assertEqual(_violations(csv, rule), 1)

    def test_text_relation_is_character_by_character(self):
        csv = "a,b\nabc,abd\nb,a\n"
        rule = _rule("CROSS_COLUMN", ["a", "b"], {"operator": "<", "compare_as": "text"})
        self.assertEqual(_violations(csv, rule), 1)

    def test_empty_side_does_not_break_rule(self):
        csv = "a,b\n,5\n5,\n,\nx,\n,y\n"
        rule = _rule("CROSS_COLUMN", ["a", "b"], {"operator": "<", "compare_as": "number"})
        self.assertEqual(_violations(csv, rule), 0)

    def test_needs_two_columns_and_valid_params(self):
        for rule in (
            _rule("CROSS_COLUMN", ["a"], {"operator": "<", "compare_as": "number"}),
            _rule("CROSS_COLUMN", ["a", "b"], {"operator": "~", "compare_as": "number"}),
            _rule("CROSS_COLUMN", ["a", "b"], {"operator": "<", "compare_as": "bool"}),
        ):
            outcome = run_rules(_frame("a,b\n1,2\n"), [rule]).outcomes[0]
            self.assertEqual(outcome.warning_code, rule_checks.WARNING_RULE_INVALID)


class DimensionTests(SimpleTestCase):
    def test_score_is_share_of_rows_meeting_all_rules(self):
        csv = "age,zip\n10,00-001\n-5,00-002\n5,bad\n-1,bad\n"  # wiersz 4 łamie obie, liczy się raz
        rules = [
            _rule("RANGE", ["age"], {"min": 0, "max": 120}, rule_id=1),
            _rule("REGEX", ["zip"], {"pattern": r"\d{2}-\d{3}"}, rule_id=2),
        ]
        result = run_rules(_frame(csv), rules)
        self.assertEqual(result.accuracy.failed_rows, 3)
        self.assertEqual(result.accuracy.score, 25.0)
        self.assertEqual([o.violations for o in result.outcomes], [2, 2])
        self.assertEqual(result.column_violations, {"age": 2, "zip": 2})

    def test_no_rules_leaves_dimensions_unevaluated(self):
        result = run_rules(_frame("a\n1\n"), [])
        self.assertIsNone(result.accuracy.score)
        self.assertIsNone(result.consistency.score)

    def test_dimension_with_only_other_dimension_rules_is_none(self):
        result = run_rules(_frame("a\n1\n"), [_rule("RANGE", ["a"], {"min": 0})])
        self.assertEqual(result.accuracy.score, 100.0)
        self.assertIsNone(result.consistency.score)

    def test_missing_column_skips_rule(self):
        result = run_rules(_frame("a\n1\n"), [_rule("RANGE", ["zz"], {"min": 0})])
        outcome = result.outcomes[0]
        self.assertEqual(outcome.warning_code, rule_checks.WARNING_RULE_COLUMN_MISSING)
        self.assertEqual(outcome.warning_columns, ["zz"])
        self.assertIsNone(result.accuracy.score)
        self.assertEqual((result.accuracy.evaluated, result.accuracy.skipped), (0, 1))

    def test_skipped_rule_does_not_hide_evaluated_one(self):
        rules = [_rule("RANGE", ["zz"], {"min": 0}, 1), _rule("RANGE", ["a"], {"min": 5}, 2)]
        result = run_rules(_frame("a\n1\n9\n"), rules)
        self.assertEqual(result.accuracy.score, 50.0)
        self.assertEqual((result.accuracy.evaluated, result.accuracy.skipped), (1, 1))

    def test_file_without_rows_is_unevaluated(self):
        result = run_rules(_frame("a\n"), [_rule("RANGE", ["a"], {"min": 0})])
        self.assertIsNone(result.accuracy.score)

    def test_cross_column_violation_counts_for_both_columns(self):
        csv = "a,b,c\n2,1,x\n1,2,x\n"
        result = run_rules(_frame(csv), [_rule("CROSS_COLUMN", ["a", "b"], {"operator": "<", "compare_as": "number"})])
        self.assertEqual(result.column_violations, {"a": 1, "b": 1})
        self.assertEqual(result.consistency.score, 50.0)

    def test_column_names_are_matched_after_trimming(self):
        result = run_rules(_frame(" age \n5\n"), [_rule("RANGE", ["age"], {"min": 0})])
        self.assertEqual(result.outcomes[0].violations, 0)


class AssessIntegrationTests(SimpleTestCase):
    CSV = "age,zip,start,end\n10,00-001,2026-01-01,2026-01-02\n-5,SECRET-ZIP,2026-03-01,2026-02-01\n"

    def _rules(self):
        return [
            _rule("RANGE", ["age"], {"min": 0}, rule_id=7),
            _rule("REGEX", ["zip"], {"pattern": r"\d{2}-\d{3}"}, rule_id=8),
            _rule("CROSS_COLUMN", ["start", "end"], {"operator": "<=", "compare_as": "date"}, rule_id=9),
        ]

    def test_scores_and_details(self):
        result = assess_frame(_frame(self.CSV), rules=self._rules())
        self.assertEqual((result.accuracy, result.consistency), (50.0, 50.0))
        details = result.column_details
        self.assertEqual(details["columns"]["age"]["violations"], 1)
        self.assertEqual(details["columns"]["start"]["violations"], 1)
        self.assertEqual(
            details["rules"]["accuracy"],
            {"evaluated": 2, "skipped": 0, "failed_rows": 1,
             "items": [{"rule_id": 7, "violations": 1}, {"rule_id": 8, "violations": 1}]},
        )
        self.assertEqual(details["rules"]["consistency"]["failed_rows"], 1)

    def test_dimensions_enter_dqs_only_when_evaluated(self):
        frame = _frame(self.CSV)
        with_rules = assess_frame(frame, rules=self._rules())
        without = assess_frame(frame)
        self.assertIsNone(without.accuracy)
        self.assertNotIn("rules", without.column_details)
        self.assertNotIn("violations", without.column_details["columns"]["age"])
        self.assertEqual(without.dqs, 100.0)
        self.assertEqual(with_rules.dqs, 75.0)  # (100 + 100 + 50 + 50) / 4

    def test_warnings_carry_rule_id_and_columns_only(self):
        rules = [_rule("RANGE", ["nope"], {"min": 0}, rule_id=5)]
        warnings = assess_frame(_frame(self.CSV), rules=rules).column_details["warnings"]
        self.assertEqual(
            [(w["code"], w["rule_id"], w["columns"]) for w in warnings],
            [(rule_checks.WARNING_RULE_COLUMN_MISSING, 5, ["nope"])],
        )

    def test_no_file_values_in_details(self):
        rules = self._rules() + [_rule("REGEX", ["zip"], {"pattern": "(a|aa)+SECRET"}, rule_id=10)]
        dumped = json.dumps(assess_frame(_frame(self.CSV), rules=rules).column_details)
        for secret in ("SECRET-ZIP", "2026-03-01", "00-001", r"\d{2}", "(a|aa)+"):
            self.assertNotIn(secret, dumped)

    def test_performance_on_large_file(self):
        n = 100_000
        csv = "age,zip,a,b\n" + "".join(f"{i % 150},{i % 90:02d}-{i % 1000:03d},{i},{i + 1}\n" for i in range(n))
        rules = [
            _rule("RANGE", ["age"], {"min": 0, "max": 120}),
            _rule("REGEX", ["zip"], {"pattern": r"\d{2}-\d{3}"}),
            _rule("ALLOWED_VALUES", ["age"], {"values": ["1", "2"], "ignore_case": True}),
            _rule("CROSS_COLUMN", ["a", "b"], {"operator": "<", "compare_as": "number"}),
        ]
        frame = _frame(csv)
        started = time.monotonic()
        result = run_rules(frame, rules)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(result.consistency.score, 100.0)
