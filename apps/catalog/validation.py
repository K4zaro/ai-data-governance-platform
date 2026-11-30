from __future__ import annotations

import codecs
import csv
import io
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import ValidationError

ALLOWED_EXTENSION = ".csv"
ALLOWED_DELIMITERS = (",", ";")
SAMPLE_ROWS = 1000


@dataclass(frozen=True)
class CsvFileInfo:
    delimiter: str
    columns: list[str]


def validate_dataset_csv(uploaded_file) -> CsvFileInfo:
    """Sprawdza plik CSV przed zapisem. Przy błędzie rzuca ValidationError z komunikatem po polsku.

    Używane przy rejestracji zbioru (IAP-9) i przy wgrywaniu nowej wersji (IAP-10).
    """
    name = (getattr(uploaded_file, "name", "") or "").lower()
    if not name.endswith(ALLOWED_EXTENSION):
        raise ValidationError(
            "Niedozwolony typ pliku: dozwolone są tylko pliki .csv.", code="invalid_type"
        )

    size = uploaded_file.size
    if size == 0:
        raise ValidationError("Plik jest pusty.", code="empty")
    max_bytes = settings.DATASET_MAX_UPLOAD_BYTES
    if size > max_bytes:
        raise ValidationError(
            f"Plik jest za duży: limit to {max_bytes // (1024 * 1024)} MB.", code="too_large"
        )

    sample, truncated = _read_sample(uploaded_file)
    rows = _parse_rows(sample, truncated)
    return _check_structure(rows)


def _read_sample(uploaded_file) -> tuple[str, bool]:
    """Zwraca (początek pliku jako tekst, czy plik jest dłuższy niż ta próbka).

    Przy okazji sprawdza cały plik pod kątem UTF-8 i znaków NUL.
    """
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    sample = ""
    truncated = False
    try:
        for index, chunk in enumerate(uploaded_file.chunks()):
            if b"\x00" in chunk:
                raise ValidationError(
                    "Plik jest uszkodzony lub nie jest plikiem tekstowym.", code="corrupted"
                )
            text = decoder.decode(chunk)
            if index == 0:
                sample = text
            else:
                truncated = True
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        raise ValidationError(
            "Plik musi być zapisany w kodowaniu UTF-8.", code="bad_encoding"
        ) from None
    finally:
        uploaded_file.seek(0)
    return sample, truncated


def _parse_rows(sample: str, truncated: bool) -> dict[str, list[list[str]]]:
    parsed: dict[str, list[list[str]]] = {}
    for delimiter in ALLOWED_DELIMITERS:
        reader = csv.reader(io.StringIO(sample, newline=""), delimiter=delimiter)
        rows: list[list[str]] = []
        try:
            for row in reader:
                if row:  # pomijamy puste linie
                    rows.append(row)
                if len(rows) > SAMPLE_ROWS:
                    break
        except csv.Error:
            raise ValidationError("Plik CSV jest uszkodzony.", code="corrupted") from None
        if truncated and rows:
            rows.pop()  # ostatni wiersz próbki mógł zostać ucięty
        parsed[delimiter] = rows
    return parsed


def _check_structure(parsed: dict[str, list[list[str]]]) -> CsvFileInfo:
    delimiter = max(ALLOWED_DELIMITERS, key=lambda d: len(parsed[d][0]) if parsed[d] else 0)
    rows = parsed[delimiter]

    if not rows:
        raise ValidationError("Plik jest pusty.", code="empty")
    header = rows[0]
    if len(header) < 2:
        raise ValidationError(
            "Nie rozpoznano separatora: dozwolone są przecinek (,) i średnik (;).",
            code="bad_delimiter",
        )
    if len(rows) < 2:
        raise ValidationError(
            "Plik nie zawiera wierszy danych (jest tylko nagłówek).", code="empty"
        )
    for number, row in enumerate(rows[1:], start=2):
        if len(row) != len(header):
            raise ValidationError(
                f"Plik jest uszkodzony: wiersz {number} ma {len(row)} kolumn, "
                f"a nagłówek {len(header)}.",
                code="corrupted",
            )
    columns = [name.strip() for name in header]
    if any(not name for name in columns):
        raise ValidationError("Nagłówek zawiera pustą nazwę kolumny.", code="corrupted")
    return CsvFileInfo(delimiter=delimiter, columns=columns)