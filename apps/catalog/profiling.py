"""Profil kolumn pliku CSV (IAP-70 / IAP-71): liczba wierszy oraz nazwa, typ i klasyfikacja
każdej kolumny (klasyfikacja: IAP-11, moduł ``classification``).

Moduł nie zna bazy ani Celery: dostaje otwarty plik binarny i zwraca ``CsvProfile``.
Zwracany profil zawiera wyłącznie metadane (nazwy kolumn, typy, liczbę wierszy, klasyfikację),
nigdy wartości komórek (NFR-1).
"""
from __future__ import annotations

import io
import warnings
from dataclasses import dataclass, field
from typing import IO

import pandas as pd

from apps.catalog.classification import classify_column
from apps.catalog.validation import detect_delimiter

# Typy logiczne zapisywane w DatasetColumn.dtype (niezależne od wewnętrznych typów pandas).
DTYPE_INTEGER = "integer"
DTYPE_FLOAT = "float"
DTYPE_BOOLEAN = "boolean"
DTYPE_DATETIME = "datetime"
DTYPE_STRING = "string"
DTYPE_EMPTY = "empty"  # kolumna bez żadnej niepustej wartości

# Etykiety typów pokazywane w interfejsie.
DTYPE_LABELS = {
    DTYPE_INTEGER: "liczba całkowita",
    DTYPE_FLOAT: "liczba",
    DTYPE_BOOLEAN: "prawda/fałsz",
    DTYPE_DATETIME: "data",
    DTYPE_STRING: "tekst",
    DTYPE_EMPTY: "pusta",
}

CSV_ENCODING = "utf-8-sig"  # UTF-8, opcjonalny BOM (pliki z Excela)
DEFAULT_DELIMITER = ","
MAX_COLUMN_NAME_LENGTH = 255  # DatasetColumn.name

# Zgodnie z regułą kompletności: puste = NULL, NaN, pusty ciąg (+ typowe zapisy braku).
MISSING_TOKENS = frozenset({"", "nan", "null", "none", "na", "n/a"})
BOOLEAN_TOKENS = frozenset({"true", "false"})
INTEGER_PATTERN = r"[+-]?\d+"
FLOAT_PATTERN = r"[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[eE][+-]?\d+)?"


class ProfilingError(Exception):
    """Błąd profilowania z komunikatem bezpiecznym do zapisu w bazie (bez wartości z pliku)."""


@dataclass(frozen=True)
class ColumnProfile:
    name: str
    dtype: str
    classification: str | None = None  # None = nie sklasyfikowano
    detected_type: str = ""
    detection_confidence: float | None = None


@dataclass(frozen=True)
class CsvProfile:
    row_count: int
    columns: list[ColumnProfile] = field(default_factory=list)


def profile_csv(stream: IO[bytes]) -> CsvProfile:
    """Czyta plik CSV i zwraca liczbę wierszy oraz typ każdej kolumny.

    Rzuca ``ProfilingError`` z ogólnym komunikatem, gdy pliku nie da się odczytać.
    """
    frame = read_csv_frame(stream)
    columns = [_profile_column(name, frame[name]) for name in frame.columns]
    return CsvProfile(row_count=int(frame.shape[0]), columns=columns)


def read_csv_frame(stream: IO[bytes]) -> pd.DataFrame:
    """Czyta plik CSV do ramki, w której każda komórka jest tekstem (bez zamiany braków na NaN).

    Wspólne dla profilowania i oceny jakości (IAP-96), aby oba moduły czytały plik tak samo:
    ten sam separator (IAP-80), kodowanie i rozpoznawanie braków (``missing_mask``).
    Rzuca ``ProfilingError`` z ogólnym komunikatem, gdy pliku nie da się odczytać.
    Komunikaty wyjątków pandas nie są przekazywane dalej, bo mogą zawierać fragmenty danych.
    """
    delimiter = _detect_delimiter(stream)
    _rewind(stream)
    try:
        frame = pd.read_csv(
            stream,
            sep=delimiter,
            encoding=CSV_ENCODING,
            dtype=str,
            keep_default_na=False,
            na_filter=False,
            skipinitialspace=False,
        )
    except pd.errors.EmptyDataError as exc:
        raise ProfilingError("Plik jest pusty albo nie zawiera wiersza nagłówka.") from exc
    except pd.errors.ParserError as exc:
        raise ProfilingError(
            "Nie udało się odczytać pliku CSV: wiersze mają różną liczbę kolumn."
        ) from exc
    except UnicodeDecodeError as exc:
        raise ProfilingError("Plik nie jest zakodowany w UTF-8.") from exc

    if frame.shape[1] == 0:
        raise ProfilingError("Plik nie zawiera żadnej kolumny.")
    return frame


def _profile_column(raw_name: object, values: pd.Series) -> ColumnProfile:
    name = clean_column_name(raw_name)
    present = present_values(values)
    dtype = _dtype_of_present(present)
    result = classify_column(name, present, dtype=dtype)
    return ColumnProfile(
        name=name,
        dtype=dtype,
        classification=result.classification,
        detected_type=result.detected_type,
        detection_confidence=result.confidence,
    )


def missing_mask(values: pd.Series) -> pd.Series:
    """Maska pustych komórek: po obcięciu spacji pusty ciąg albo zapis braku z ``MISSING_TOKENS``
    (bez rozróżniania wielkości liter). Ta sama definicja co w regule kompletności."""
    return values.astype(str).str.strip().str.lower().isin(MISSING_TOKENS)


def present_values(values: pd.Series) -> pd.Series:
    """Niepuste wartości kolumny (po obcięciu spacji), bez zapisów braku z ``MISSING_TOKENS``."""
    text = values.astype(str).str.strip()
    return text[~missing_mask(text)]


def infer_dtype(values: pd.Series) -> str:
    """Wyznacza typ logiczny kolumny na podstawie jej wartości tekstowych."""
    return _dtype_of_present(present_values(values))


def _dtype_of_present(present: pd.Series) -> str:
    if present.empty:
        return DTYPE_EMPTY
    if present.str.lower().isin(BOOLEAN_TOKENS).all():
        return DTYPE_BOOLEAN
    if present.str.fullmatch(INTEGER_PATTERN).all():
        return DTYPE_INTEGER
    if present.str.fullmatch(FLOAT_PATTERN).all():
        return DTYPE_FLOAT
    if _looks_like_datetime(present):
        return DTYPE_DATETIME
    return DTYPE_STRING


def _looks_like_datetime(present: pd.Series) -> bool:
    # Tylko daty ISO 8601 (np. 2026-11-30, 2026-11-30T12:00:00); bez zgadywania formatów.
    if not present.str.match(r"\d{4}-\d{2}-\d{2}").all():
        return False
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        parsed = pd.to_datetime(present, errors="coerce", format="ISO8601")
    return bool(parsed.notna().all())


def _detect_delimiter(stream: IO[bytes]) -> str:
    """Separator wybrany tak samo jak w walidacji (IAP-80): z pierwszej niepustej linii."""
    # Czytamy całą pierwszą niepustą linię (bez limitu), tak jak walidacja. newline=""
    # dzieli linie tak samo (tylko \n, \r\n i \r). errors="ignore": reszta pliku nie jest tu
    # sprawdzana, błędy kodowania zgłosi dopiero pandas.
    wrapper = io.TextIOWrapper(stream, encoding=CSV_ENCODING, errors="ignore", newline="")
    try:
        header_line = next((line for line in wrapper if line.strip()), None)
    finally:
        wrapper.detach()  # bez tego zamknięcie wrappera zamknęłoby też przekazany strumień
    if header_line is None:
        return DEFAULT_DELIMITER
    return detect_delimiter(header_line)


def _rewind(stream: IO[bytes]) -> None:
    seek = getattr(stream, "seek", None)
    if callable(seek):
        seek(0)


def clean_column_name(name: object) -> str:
    """Nazwa kolumny w postaci zapisywanej w ``DatasetColumn.name`` (używa też ocena jakości)."""
    return str(name).strip()[:MAX_COLUMN_NAME_LENGTH]
