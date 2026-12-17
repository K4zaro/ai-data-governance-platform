"""Wykonywanie reguł jakości: poprawność i spójność (FR-2.2, IAP-90).

Zasady: strona Confluence „Reguły Wyliczania Jakości”. Moduł nie zna bazy: dostaje ramkę
(``read_csv_frame``, każda komórka jest tekstem) i reguły (``QualityRule`` albo dowolny obiekt
z polami ``id``, ``dimension``, ``kind``, ``columns``, ``params``) i zwraca same liczby.
Wynik nie zawiera wartości z pliku, tylko nazwy kolumn i liczniki (NFR-1).

Wspólne zasady wszystkich rodzajów reguł:

- wartości są obcinane ze spacji na brzegach przed porównaniem,
- pusta komórka (``missing_mask``) nie łamie reguły,
- poprawność = odsetek wierszy spełniających WSZYSTKIE zakresowe/formatowe/słownikowe reguły,
  spójność = odsetek wierszy spełniających wszystkie reguły między kolumnami; wiersz łamiący
  kilka reguł liczy się w wymiarze raz,
- wymiar bez wykonanych reguł jest nieoceniony (``None``), a nie 0% ani 100%,
- reguła pominięta (brak kolumny w wersji, błędne parametry, przekroczony limit czasu regex)
  nie liczy się do wymiaru i zostawia ostrzeżenie.

Liczby naruszeń: per reguła i per kolumna to liczba wierszy łamiących regułę (wiersz raz na
kolumnę, także gdy łamie kilka reguł); naruszenie relacji liczy się obu kolumnom.
"""
from __future__ import annotations

import math
import operator
import time
from dataclasses import dataclass, field

import pandas as pd
import regex

from apps.catalog.profiling import FLOAT_PATTERN, clean_column_name, missing_mask

# Limit czasu jednego dopasowania wzorca do jednej wartości (ochrona przed ReDoS).
REGEX_TIMEOUT_SECONDS = 1.0
# Łączny budżet czasu jednej reguły REGEX na wszystkie wartości kolumny.
REGEX_TOTAL_TIMEOUT_SECONDS = 30.0

WARNING_RULE_COLUMN_MISSING = "RULE_COLUMN_MISSING"
WARNING_RULE_TIMEOUT = "RULE_TIMEOUT"
WARNING_RULE_INVALID = "RULE_INVALID"

_WARNING_MESSAGES = {
    WARNING_RULE_COLUMN_MISSING: "Kolumny reguły nie ma w tej wersji, więc reguła została "
    "pominięta.",
    WARNING_RULE_TIMEOUT: "Sprawdzenie formatu przekroczyło limit czasu, więc reguła została "
    "pominięta.",
    WARNING_RULE_INVALID: "Parametry reguły są nieprawidłowe, więc reguła została pominięta.",
}

_OPERATORS = {
    "<": operator.lt,
    "<=": operator.le,
    "=": operator.eq,
    "!=": operator.ne,
    ">=": operator.ge,
    ">": operator.gt,
}
_DIMENSIONS = ("ACCURACY", "CONSISTENCY")


class _SkippedRule(Exception):
    """Reguły nie da się wykonać; ``code`` to kod ostrzeżenia."""

    code: str


class _InvalidRule(_SkippedRule):
    """Reguła ma niekompletne albo błędne parametry."""

    code = WARNING_RULE_INVALID


class _RuleTimeout(_SkippedRule):
    """Dopasowanie wzorca przekroczyło ``REGEX_TIMEOUT_SECONDS``."""

    code = WARNING_RULE_TIMEOUT


@dataclass(frozen=True)
class RuleOutcome:
    rule_id: int | None
    dimension: str
    kind: str
    columns: list[str]
    violations: int | None = None  # None = reguła pominięta
    warning_code: str | None = None  # kod ostrzeżenia, gdy pominięta
    warning_columns: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DimensionResult:
    score: float | None  # None = żadna reguła nie została wykonana (albo plik bez wierszy)
    evaluated: int = 0
    skipped: int = 0
    failed_rows: int = 0


@dataclass(frozen=True)
class RuleChecksResult:
    accuracy: DimensionResult
    consistency: DimensionResult
    outcomes: list[RuleOutcome] = field(default_factory=list)
    column_violations: dict[str, int] = field(default_factory=dict)  # tylko kolumny z regułą


def run_rules(frame: pd.DataFrame, rules) -> RuleChecksResult:
    """Wykonuje reguły na ramce i liczy poprawność oraz spójność (wektorowo, bez pętli po wierszach)."""
    columns = {clean_column_name(name): name for name in frame.columns}
    outcomes: list[RuleOutcome] = []
    failed: dict[str, pd.Series | None] = {dimension: None for dimension in _DIMENSIONS}
    column_failed: dict[str, pd.Series] = {}

    for rule in rules:
        raw_columns = rule.columns if isinstance(rule.columns, list) else []
        names = [clean_column_name(name) for name in raw_columns]
        base = dict(
            rule_id=getattr(rule, "id", None),
            dimension=rule.dimension,
            kind=rule.kind,
            columns=names,
        )
        if not _well_formed(rule):  # JSONField nie jest walidowany w bazie
            outcomes.append(
                RuleOutcome(**base, warning_code=WARNING_RULE_INVALID, warning_columns=names)
            )
            continue
        absent = [name for name in names if name not in columns]
        if absent:
            outcomes.append(
                RuleOutcome(
                    **base, warning_code=WARNING_RULE_COLUMN_MISSING, warning_columns=absent
                )
            )
            continue
        try:
            mask = _violations(frame, columns, rule.kind, names, rule.params)
        except _SkippedRule as skipped:
            outcomes.append(
                RuleOutcome(**base, warning_code=skipped.code, warning_columns=names)
            )
            continue
        except (TypeError, ValueError, AttributeError, OverflowError):  # parametry o złym typie/zakresie
            outcomes.append(
                RuleOutcome(**base, warning_code=WARNING_RULE_INVALID, warning_columns=names)
            )
            continue
        outcomes.append(RuleOutcome(**base, violations=int(mask.sum())))
        _accumulate(failed, rule.dimension, mask)
        for name in names:
            _accumulate(column_failed, name, mask)

    rows = len(frame)
    return RuleChecksResult(
        accuracy=_dimension_result(outcomes, failed, "ACCURACY", rows),
        consistency=_dimension_result(outcomes, failed, "CONSISTENCY", rows),
        outcomes=outcomes,
        column_violations={name: int(mask.sum()) for name, mask in column_failed.items()},
    )


def _well_formed(rule) -> bool:
    return (
        rule.dimension in _DIMENSIONS
        and isinstance(rule.columns, list)
        and all(isinstance(name, str) for name in rule.columns)
        and isinstance(rule.params, dict)
    )


def warning_message(code: str) -> str:
    return _WARNING_MESSAGES[code]


def _accumulate(target: dict, key: str, mask: pd.Series) -> None:
    previous = target.get(key)
    target[key] = mask if previous is None else previous | mask


def _dimension_result(outcomes, failed, dimension: str, rows: int) -> DimensionResult:
    of_dimension = [o for o in outcomes if o.dimension == dimension]
    evaluated = sum(o.violations is not None for o in of_dimension)
    mask = failed[dimension]
    failed_rows = 0 if mask is None else int(mask.sum())
    score = None if evaluated == 0 or rows == 0 else (rows - failed_rows) / rows * 100
    return DimensionResult(
        score=score,
        evaluated=evaluated,
        skipped=len(of_dimension) - evaluated,
        failed_rows=failed_rows,
    )


def _violations(frame, columns, kind: str, names: list[str], params: dict) -> pd.Series:
    """Maska wierszy łamiących regułę (``True`` = naruszenie); puste komórki nigdy nie łamią."""
    if kind == "CROSS_COLUMN":
        if len(names) != 2:
            raise _InvalidRule
        return _cross_column(_text(frame, columns, names[0]), _text(frame, columns, names[1]), params)
    if len(names) != 1:
        raise _InvalidRule
    text = _text(frame, columns, names[0])
    present = ~missing_mask(text)
    if kind == "RANGE":
        return _range(text, present, params)
    if kind == "REGEX":
        return _regex(text, present, params)
    if kind == "ALLOWED_VALUES":
        return _allowed_values(text, present, params)
    raise _InvalidRule


def _text(frame, columns, name: str) -> pd.Series:
    return frame[columns[name]].astype(str).str.strip()


def _number(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise _InvalidRule
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):  # np. 10**400
        raise _InvalidRule from None
    if not math.isfinite(number):  # np. "1e999" albo "nan" w parametrach
        raise _InvalidRule
    return number


def _parse_numbers(text: pd.Series) -> pd.Series:
    """Liczby z tekstu (przecinek dziesiętny jak kropka); co nie jest liczbą skończoną
    (np. „abc”, „1e999” = nieskończoność), to NaN."""
    matching = text.where(text.str.fullmatch(FLOAT_PATTERN))
    numbers = pd.to_numeric(matching.str.replace(",", ".", regex=False), errors="coerce")
    return numbers.mask(numbers.abs() == math.inf)


def _range(text, present, params) -> pd.Series:
    low, high = _number(params.get("min")), _number(params.get("max"))
    if low is None and high is None:
        raise _InvalidRule
    numbers = _parse_numbers(text)
    bad = present & numbers.isna()  # nie-liczba łamie regułę
    if low is not None:
        bad |= present & (numbers < low)
    if high is not None:
        bad |= present & (numbers > high)
    return bad


def _regex(text, present, params) -> pd.Series:
    pattern = params.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        raise _InvalidRule
    try:
        compiled = regex.compile(pattern)
    except (regex.error, RecursionError, OverflowError, MemoryError):  # np. 500 zagnieżdżonych nawiasów
        raise _InvalidRule from None
    bad_values = set()
    deadline = time.monotonic() + REGEX_TOTAL_TIMEOUT_SECONDS
    for value in text[present].unique():  # każda różna wartość raz
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _RuleTimeout
        try:
            if compiled.fullmatch(value, timeout=min(REGEX_TIMEOUT_SECONDS, remaining)) is None:
                bad_values.add(value)
        except TimeoutError:
            raise _RuleTimeout from None
    return present & text.isin(bad_values)


def _allowed_values(text, present, params) -> pd.Series:
    values = params.get("values")
    if not isinstance(values, (list, tuple)) or not values:
        raise _InvalidRule
    ignore_case = params.get("ignore_case", False)
    if not isinstance(ignore_case, bool):  # np. "false" z JSON-a nie może znaczyć „tak”
        raise _InvalidRule
    allowed = {str(value).strip() for value in values}
    if ignore_case:
        allowed = {value.casefold() for value in allowed}
        text = text.str.casefold()
    return present & ~text.isin(allowed)


def _parse_dates(text: pd.Series) -> pd.Series:
    return pd.to_datetime(text, errors="coerce", format="ISO8601", utc=True)


_PARSERS = {"number": _parse_numbers, "date": _parse_dates, "text": lambda text: text}


def _cross_column(left, right, params) -> pd.Series:
    compare = _OPERATORS.get(params.get("operator"))
    parse = _PARSERS.get(params.get("compare_as"))
    if compare is None or parse is None:
        raise _InvalidRule
    both = ~missing_mask(left) & ~missing_mask(right)  # puste po jednej ze stron nie łamie
    left, right = parse(left), parse(right)
    parsed = left.notna() & right.notna()  # nie da się sparsować = łamie
    return both & ~(parsed & compare(left, right))
