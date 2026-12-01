from __future__ import annotations

import codecs
import csv
import io
import itertools
from collections.abc import Iterator
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import ValidationError

ALLOWED_EXTENSION = ".csv"
ALLOWED_DELIMITERS = (",", ";")


@dataclass(frozen=True)
class CsvFileInfo:
    delimiter: str
    columns: list[str]


def validate_dataset_csv(uploaded_file) -> CsvFileInfo:
    """Sprawdza plik CSV przed zapisem. Przy błędzie rzuca ValidationError z komunikatem po polsku.

    Używane przy rejestracji zbioru (IAP-9) i przy wgrywaniu nowej wersji (IAP-10).
    Cały plik jest czytany strumieniowo (kodowanie UTF-8 i liczba kolumn w każdym wierszu).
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

    try:
        return _check_structure(_iter_text_lines(uploaded_file))
    except csv.Error:
        raise ValidationError("Plik CSV jest uszkodzony.", code="corrupted") from None
    finally:
        uploaded_file.seek(0)


def _iter_text_lines(uploaded_file) -> Iterator[str]:
    """Zwraca kolejne linie pliku (z zachowanymi końcami linii), czytając go w kawałkach.

    Przy okazji sprawdza cały plik pod kątem UTF-8 i znaków NUL.
    """
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    pending = ""
    try:
        for chunk in uploaded_file.chunks():
            if b"\x00" in chunk:
                raise ValidationError(
                    "Plik jest uszkodzony lub nie jest plikiem tekstowym.", code="corrupted"
                )
            # newline="" dzieli tylko po \n, \r\n i \r (tak jak csv); splitlines() ciąłby
            # też po \x0b, \x0c, \x85, U+2028 i U+2029, które csv traktuje jak zwykły tekst
            lines = list(io.StringIO(pending + decoder.decode(chunk), newline=""))
            # ostatnia linia kawałka może być niepełna - dołączymy ją do następnego kawałka
            pending = lines.pop() if lines and not lines[-1].endswith(("\n", "\r")) else ""
            yield from lines
        pending += decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        raise ValidationError(
            "Plik musi być zapisany w kodowaniu UTF-8.", code="bad_encoding"
        ) from None
    if pending:
        yield pending


def _check_structure(lines: Iterator[str]) -> CsvFileInfo:
    header_line = next((line for line in lines if line.strip()), None)
    if header_line is None:
        raise ValidationError("Plik jest pusty.", code="empty")

    # separator wykrywamy z nagłówka: wygrywa ten, który daje więcej kolumn
    delimiter = max(
        ALLOWED_DELIMITERS,
        key=lambda d: len(next(csv.reader([header_line], delimiter=d), [])),
    )
    reader = csv.reader(itertools.chain([header_line], lines), delimiter=delimiter)
    header = next(reader)
    if len(header) < 2:
        raise ValidationError(
            "Plik musi mieć co najmniej dwie kolumny oddzielone przecinkiem (,) "
            "lub średnikiem (;).",
            code="bad_delimiter",
        )
    columns = [name.strip() for name in header]
    if any(not name for name in columns):
        raise ValidationError("Nagłówek zawiera pustą nazwę kolumny.", code="corrupted")

    data_rows = 0
    for row in reader:
        if not row:  # pomijamy puste linie
            continue
        data_rows += 1
        if len(row) != len(header):
            raise ValidationError(
                f"Plik jest uszkodzony: wiersz {reader.line_num} ma {len(row)} kolumn, "
                f"a nagłówek {len(header)}.",
                code="corrupted",
            )
    if data_rows == 0:
        raise ValidationError(
            "Plik nie zawiera wierszy danych (jest tylko nagłówek).", code="empty"
        )
    return CsvFileInfo(delimiter=delimiter, columns=columns)
