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

import pandas as pd

from apps.catalog.profiling import clean_column_name, missing_mask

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
