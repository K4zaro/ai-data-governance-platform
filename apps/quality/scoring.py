"""Obliczanie wymiarów jakości wersji zbioru (FR-2.1, IAP-13).

Zasady liczenia: strona Confluence „Reguły Wyliczania Jakości”.

Moduł nie zna bazy ani Celery: dostaje ramkę (albo otwarty plik) i zwraca liczby. Pobranie
klucza, SLA i wag z bazy oraz zapis wyniku w ``QualityAssessment`` należą do zadania w tle
(IAP-87). Wynik zawiera wyłącznie liczby i nazwy kolumn, nigdy wartości komórek (NFR-1).

Funkcje wymiarów zwracają wyniki dokładne (0-100, ``None`` = wymiar nieoceniony);
zaokrąglenie do ``SCORE_DECIMALS`` miejsc następuje dopiero przy składaniu wyniku oceny,
żeby DQS (IAP-97) liczyć z dokładnych wartości.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import IO

import pandas as pd
from django.utils import timezone

from apps.catalog.profiling import clean_column_name, missing_mask, read_csv_frame
from apps.quality.models import default_weights
from apps.quality.rule_checks import run_rules, warning_message

SCORE_DECIMALS = 2


def round_score(score: float | None) -> float | None:
    """Wynik do zapisu: 2 miejsca po przecinku (1/3 → 33.33); ``None`` zostaje ``None``."""
    return None if score is None else round(score, SCORE_DECIMALS)


def _percent(part: int, whole: int) -> float | None:
    return None if whole == 0 else part / whole * 100


@dataclass(frozen=True)
class ColumnCompleteness:
    score: float | None  # None = kolumna bez wierszy
    missing: int  # liczba pustych komórek


@dataclass(frozen=True)
class CompletenessResult:
    score: float | None  # ogółem, po wszystkich komórkach; None = plik bez wierszy
    columns: dict[str, ColumnCompleteness] = field(default_factory=dict)


def completeness(frame: pd.DataFrame) -> CompletenessResult:
    """Kompletność = (1 − N_brak / N_komórek) × 100%, ogółem i dla każdej kolumny.

    Pusta komórka: pusty ciąg (także same spacje), NULL, NaN, none, na, n/a, bez rozróżniania
    wielkości liter (``missing_mask``). Plik bez wierszy nie ma komórek, więc kompletność
    pozostaje nieoceniona (``None``), a nie 0% ani 100%.
    """
    rows = len(frame)
    columns: dict[str, ColumnCompleteness] = {}
    total_missing = 0
    for name in frame.columns:
        missing = int(missing_mask(frame[name]).sum())
        total_missing += missing
        columns[clean_column_name(name)] = ColumnCompleteness(
            score=_percent(rows - missing, rows), missing=missing
        )
    cells = rows * len(frame.columns)
    return CompletenessResult(score=_percent(cells - total_missing, cells), columns=columns)


@dataclass(frozen=True)
class UniquenessResult:
    score: float | None  # None = nieoceniona (brak kolumny klucza albo plik bez wierszy)
    duplicates: int  # wiersze powtarzające klucz wcześniejszego wiersza
    key_columns: list[str] = field(default_factory=list)  # pusta lista = cały wiersz
    missing_key_columns: list[str] = field(default_factory=list)  # kolumny klucza spoza wersji


def uniqueness(frame: pd.DataFrame, key_columns=()) -> UniquenessResult:
    """Unikalność = liczba różnych wartości klucza / liczba wierszy × 100%.

    Odczyt: jaki odsetek wierszy zostałby po usunięciu duplikatów (pierwsze wystąpienie
    każdej wartości to oryginał, każde kolejne to duplikat). Pusty ``key_columns`` oznacza,
    że kluczem jest cały wiersz.

    Przed porównaniem wartości są obcinane ze spacji, a wszystkie zapisy braku (``missing_mask``)
    traktowane jako ta sama wartość. Wielkość liter ma znaczenie („Jan” ≠ „jan”).
    GDY którejś kolumny klucza nie ma w wersji, unikalność pozostaje nieoceniona.
    """
    columns = {clean_column_name(name): name for name in frame.columns}
    key = list(dict.fromkeys(key_columns))  # bez powtórzeń, kolejność zachowana
    missing = [name for name in key if name not in columns]
    if missing:
        return UniquenessResult(
            score=None, duplicates=0, key_columns=key, missing_key_columns=missing
        )

    selected = key or list(columns)
    values = pd.DataFrame(
        {name: _comparable(frame[columns[name]]) for name in selected}, index=frame.index
    )
    duplicates = int(values.duplicated().sum())
    rows = len(values)
    return UniquenessResult(
        score=_percent(rows - duplicates, rows), duplicates=duplicates, key_columns=key
    )


def _comparable(values: pd.Series) -> pd.Series:
    """Wartości do porównania: bez spacji na brzegach, każdy zapis braku jako ``None``."""
    text = values.astype(str).str.strip()
    return text.where(~missing_mask(text), None)


@dataclass(frozen=True)
class TimelinessResult:
    score: float | None  # None = nieoceniona (brak SLA)
    age_days: float  # wiek danych w dniach, z częścią ułamkową (36 h = 1.5)
    sla_days: int | None


def timeliness(uploaded_at: datetime, sla_days: int | None, now: datetime) -> TimelinessResult:
    """Aktualność: 100% gdy wiek ≤ SLA, 0% gdy wiek ≥ 2 × SLA, liniowo pomiędzy.

    Wiek danych = czas od wgrania wersji (``DatasetVersion.uploaded_at``) do chwili oceny,
    w dniach z częścią ułamkową, żeby wynik spadał płynnie (przy SLA = 1 dzień pełne doby
    przeskakiwałyby ze 100% od razu na 0%). Data wgrania późniejsza niż chwila oceny
    (rozjechane zegary) liczy się jak wiek 0. Brak SLA albo SLA ≤ 0 (``refresh_sla_days``
    dopuszcza 0 do czasu walidacji z IAP-88): aktualność nieoceniona.
    """
    age_days = max((now - uploaded_at) / timedelta(days=1), 0.0)
    if sla_days is None or sla_days <= 0:
        return TimelinessResult(score=None, age_days=age_days, sla_days=sla_days)
    if age_days <= sla_days:
        score = 100.0
    elif age_days >= 2 * sla_days:
        score = 0.0
    else:
        score = (2 * sla_days - age_days) / sla_days * 100
    return TimelinessResult(score=score, age_days=age_days, sla_days=sla_days)


def dqs(scores: dict[str, float | None], weights: dict[str, float] | None = None) -> float | None:
    """DQS = Σ (w × W) / Σ w, gdzie sumy obejmują tylko wymiary ocenione.

    ``scores``: wyniki wymiarów (klucze jak w ``default_weights()``), ``None`` = nieoceniony.
    Należy podawać wyniki dokładne, nie zaokrąglone. ``weights``: ``QualitySettings.weights``;
    ``None`` = wagi domyślne (równe). Wymiar bez wagi albo z wagą ≤ 0 nie wchodzi do DQS,
    choć sam pozostaje oceniony. Gdy żaden oceniony wymiar nie ma dodatniej wagi
    (w tym gdy nic nie oceniono), DQS jest nieoceniony (``None``), a nie 0%.
    """
    weights = default_weights() if weights is None else weights
    weighted_sum = 0.0
    weight_sum = 0.0
    for dimension in default_weights():
        score = scores.get(dimension)
        weight = weights.get(dimension, 0)
        if score is None or weight <= 0:
            continue
        weighted_sum += weight * score
        weight_sum += weight
    return None if weight_sum == 0 else weighted_sum / weight_sum


WARNING_KEY_COLUMNS_MISSING = "KEY_COLUMNS_MISSING"


@dataclass(frozen=True)
class AssessmentResult:
    """Wynik oceny wersji: pola jak w ``QualityAssessment``, wyniki zaokrąglone do zapisu.

    ``None`` = wymiar nieoceniony. Poprawność i spójność liczą reguły (IAP-90); bez wykonanych
    reguł danego wymiaru pozostaje on ``None`` i nie wchodzi do DQS.
    """

    completeness: float | None = None
    uniqueness: float | None = None
    accuracy: float | None = None
    consistency: float | None = None
    timeliness: float | None = None
    dqs: float | None = None
    column_details: dict = field(default_factory=dict)

    def as_model_fields(self) -> dict:
        """Słownik pól do zapisu w ``QualityAssessment`` (np. ``.update(**result.as_model_fields())``)."""
        return {
            "completeness": self.completeness,
            "uniqueness": self.uniqueness,
            "accuracy": self.accuracy,
            "consistency": self.consistency,
            "timeliness": self.timeliness,
            "dqs": self.dqs,
            "column_details": self.column_details,
        }


def assess_csv(
    stream: IO[bytes],
    *,
    key_columns=(),
    uploaded_at: datetime | None = None,
    sla_days: int | None = None,
    weights: dict[str, float] | None = None,
    now: datetime | None = None,
    rules=(),
) -> AssessmentResult:
    """Główna funkcja oceny: czyta plik wersji i liczy wymiary jakości oraz DQS.

    Parametry pobiera z bazy wywołujący (zadanie w tle, IAP-87):

    - ``key_columns``: klucz unikalności (``Dataset.key_columns``, IAP-88); pusty = cały wiersz,
    - ``uploaded_at``: data wgrania wersji (``DatasetVersion.uploaded_at``),
    - ``sla_days``: SLA odświeżania (``Dataset.refresh_sla_days``); brak = aktualność
      nieoceniona,
    - ``weights``: wagi wymiarów (``QualitySettings.weights``); brak = wagi domyślne (równe),
    - ``now``: chwila oceny; domyślnie teraz,
    - ``rules``: reguły jakości zbioru (``QualityRule``, IAP-14); brak = poprawność i spójność
      nieocenione.

    Plik jest czytany tak samo jak przy profilowaniu (``read_csv_frame``), więc gdy nie da się
    go odczytać, rzuca ``ProfilingError`` z komunikatem bez wartości z pliku.
    """
    return assess_frame(
        read_csv_frame(stream),
        key_columns=key_columns,
        uploaded_at=uploaded_at,
        sla_days=sla_days,
        weights=weights,
        now=now,
        rules=rules,
    )


def assess_frame(
    frame: pd.DataFrame,
    *,
    key_columns=(),
    uploaded_at: datetime | None = None,
    sla_days: int | None = None,
    weights: dict[str, float] | None = None,
    now: datetime | None = None,
    rules=(),
) -> AssessmentResult:
    """Liczy wymiary dla odczytanej ramki i składa wynik do zapisu (parametry jak ``assess_csv``).

    DQS jest liczony z wyników dokładnych; zaokrąglane są dopiero zapisywane liczby.
    Bez ``uploaded_at`` aktualność pozostaje nieoceniona.

    ``column_details`` (JSON, bez wartości z pliku)::

        {
            "row_count": 4,
            "columns": {"email": {"completeness": 75.0, "missing": 1}, ...},
            "uniqueness": {"key_columns": [], "duplicates": 1},
            "timeliness": {"sla_days": 7, "age_days": 9.5},
            "warnings": [{"code": "KEY_COLUMNS_MISSING", "columns": ["id"], "message": "..."}],
        }

    Gdy są reguły, dochodzą (liczby, bez wartości z pliku): ``columns[nazwa]["violations"]``
    (wiersze łamiące reguły tej kolumny; tylko kolumny z wykonaną regułą) oraz::

        "rules": {
            "accuracy": {"evaluated": 2, "skipped": 1, "failed_rows": 3,
                         "items": [{"rule_id": 7, "violations": 2}]},
            "consistency": {...},
        }

    Pominięta reguła (brak kolumny, błędne parametry, limit czasu regex) nie liczy się do
    wymiaru i zostawia ostrzeżenie (``RULE_COLUMN_MISSING``, ``RULE_INVALID``, ``RULE_TIMEOUT``).
    """
    completeness_result = completeness(frame)
    uniqueness_result = uniqueness(frame, key_columns)
    timeliness_result = (
        None
        if uploaded_at is None
        else timeliness(uploaded_at, sla_days, timezone.now() if now is None else now)
    )
    timeliness_score = None if timeliness_result is None else timeliness_result.score

    warnings = []
    if uniqueness_result.missing_key_columns:
        warnings.append(
            {
                "code": WARNING_KEY_COLUMNS_MISSING,
                "columns": uniqueness_result.missing_key_columns,
                "message": "Kolumn klucza nie ma w tej wersji, więc unikalność nie została "
                "oceniona.",
            }
        )

    rule_checks = run_rules(frame, rules)
    for outcome in rule_checks.outcomes:
        if outcome.warning_code:
            warnings.append(
                {
                    "code": outcome.warning_code,
                    "rule_id": outcome.rule_id,
                    "columns": outcome.warning_columns,
                    "message": warning_message(outcome.warning_code),
                }
            )

    column_details = {
        "row_count": len(frame),
        "columns": {
            name: {"completeness": round_score(column.score), "missing": column.missing}
            for name, column in completeness_result.columns.items()
        },
        "uniqueness": {
            "key_columns": uniqueness_result.key_columns,
            "duplicates": uniqueness_result.duplicates,
        },
        "timeliness": {
            "sla_days": sla_days,
            "age_days": None
            if timeliness_result is None
            else round_score(timeliness_result.age_days),
        },
        "warnings": warnings,
    }
    for name, violations in rule_checks.column_violations.items():
        column_details["columns"][name]["violations"] = violations
    if rule_checks.outcomes:
        column_details["rules"] = {
            dimension.lower(): {
                "evaluated": result.evaluated,
                "skipped": result.skipped,
                "failed_rows": result.failed_rows,
                "items": [
                    {"rule_id": outcome.rule_id, "violations": outcome.violations}
                    for outcome in rule_checks.outcomes
                    if outcome.dimension == dimension and outcome.violations is not None
                ],
            }
            for dimension, result in (
                ("ACCURACY", rule_checks.accuracy),
                ("CONSISTENCY", rule_checks.consistency),
            )
        }
    scores = {
        "accuracy": rule_checks.accuracy.score,
        "consistency": rule_checks.consistency.score,
        "completeness": completeness_result.score,
        "uniqueness": uniqueness_result.score,
        "timeliness": timeliness_score,
    }
    return AssessmentResult(
        completeness=round_score(completeness_result.score),
        uniqueness=round_score(uniqueness_result.score),
        accuracy=round_score(rule_checks.accuracy.score),
        consistency=round_score(rule_checks.consistency.score),
        timeliness=round_score(timeliness_score),
        dqs=round_score(dqs(scores, weights)),
        column_details=column_details,
    )
