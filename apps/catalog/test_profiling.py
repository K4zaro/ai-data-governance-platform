from __future__ import annotations

import io
import time

import pandas as pd
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from apps.catalog import profiling
from apps.catalog.profiling import (
    DTYPE_BOOLEAN,
    DTYPE_DATETIME,
    DTYPE_EMPTY,
    DTYPE_FLOAT,
    DTYPE_INTEGER,
    DTYPE_STRING,
    ProfilingError,
    infer_dtype,
    profile_csv,
)
from apps.catalog.validation import validate_dataset_csv


def _profile(text: str | bytes):
    data = text.encode("utf-8") if isinstance(text, str) else text
    return profile_csv(io.BytesIO(data))


def _types(profile) -> dict[str, str]:
    return {column.name: column.dtype for column in profile.columns}


class ProfileCsvTests(SimpleTestCase):
    """Profil kolumn CSV (IAP-71): liczba wierszy, nazwy i typy kolumn."""

    def test_counts_rows_and_reads_columns_in_order(self) -> None:
        profile = _profile("id,nazwa,kwota\n1,a,1.5\n2,b,2\n3,c,\n")

        self.assertEqual(profile.row_count, 3)
        self.assertEqual([c.name for c in profile.columns], ["id", "nazwa", "kwota"])

    def test_detects_basic_types(self) -> None:
        profile = _profile(
            "id,cena,aktywny,data,opis,pusta\n"
            "1,10.5,true,2026-11-30,abc,\n"
            "-2,3,False,2026-12-01T10:00:00,def,\n"
        )

        self.assertEqual(
            _types(profile),
            {
                "id": DTYPE_INTEGER,
                "cena": DTYPE_FLOAT,
                "aktywny": DTYPE_BOOLEAN,
                "data": DTYPE_DATETIME,
                "opis": DTYPE_STRING,
                "pusta": DTYPE_EMPTY,
            },
        )

    def test_missing_values_do_not_change_type(self) -> None:
        profile = _profile("wiek\n30\n\nNaN\nnull\n41\n")

        self.assertEqual(_types(profile), {"wiek": DTYPE_INTEGER})
        # Całkowicie pusta linia jest pomijana przez parser CSV (domyślne zachowanie pandas).
        self.assertEqual(profile.row_count, 4)

    def test_semicolon_delimiter_polish_decimals_and_bom(self) -> None:
        data = "﻿id;imię;dochód\n1;Żaneta;4500,50\n2;Łukasz;3900\n".encode("utf-8")

        profile = _profile(data)

        self.assertEqual(
            _types(profile), {"id": DTYPE_INTEGER, "imię": DTYPE_STRING, "dochód": DTYPE_FLOAT}
        )

    def test_tab_is_not_a_delimiter(self) -> None:
        # IAP-80: tylko przecinek i średnik, tak jak w walidacji.
        profile = _profile("a\tb\n1\tx\n")

        self.assertEqual([c.name for c in profile.columns], ["a\tb"])

    def test_header_only_gives_zero_rows(self) -> None:
        profile = _profile("id,nazwa\n")

        self.assertEqual(profile.row_count, 0)
        self.assertEqual(_types(profile), {"id": DTYPE_EMPTY, "nazwa": DTYPE_EMPTY})

    def test_invalid_date_is_string(self) -> None:
        self.assertEqual(infer_dtype(pd.Series(["2026-13-45", "2026-01-01"])), DTYPE_STRING)

    def test_empty_file_raises_profiling_error(self) -> None:
        with self.assertRaises(ProfilingError):
            _profile(b"")

    def test_ragged_rows_raise_profiling_error(self) -> None:
        with self.assertRaises(ProfilingError):
            _profile("a,b\n1,2\n3,4,5\n")

    def test_non_utf8_raises_profiling_error(self) -> None:
        with self.assertRaises(ProfilingError):
            _profile("imię,miasto\nŻaneta,Łódź\n".encode("cp1250"))

    def test_error_messages_do_not_contain_file_values(self) -> None:
        secret = "44051401359"
        with self.assertRaises(ProfilingError) as ctx:
            _profile(f"a,b\n1,2\n{secret},4,5\n")
        self.assertNotIn(secret, str(ctx.exception))

    def test_100k_rows_profiled_well_under_nfr3_limit(self) -> None:
        rows = "\n".join(f"{i},{i * 1.5},user{i}@example.com,2026-11-30,{i % 2 == 0}" for i in range(100_000))
        data = ("id,kwota,email,data,flaga\n" + rows + "\n").encode("utf-8")

        start = time.perf_counter()
        profile = _profile(data)
        elapsed = time.perf_counter() - start

        self.assertEqual(profile.row_count, 100_000)
        self.assertLess(elapsed, 15)


class DelimiterMatchesValidationTests(SimpleTestCase):
    """IAP-80: dla pliku przyjętego przez walidację profilowanie wybiera ten sam separator."""

    FILES = {
        "przecinek": b"id,imie,kwota\n1,Jan,10.5\n2,Anna,3\n",
        "srednik": "id;imię;dochód\n1;Żaneta;4500,50\n2;Łukasz;3900\n".encode("utf-8-sig"),
        "srednik_przecinki_w_danych": b"id;opis\n1;a,b,c\n2;d,e,f\n",
        "przecinek_srednik_w_cudzyslowie": b'id,opis\n1,"a;b;c"\n2,"d;e;f"\n',
        # przy tych dwóch plikach csv.Sniffer wybierał inny separator niż walidacja
        "przecinek_srednik_przy_cudzyslowie": b'a,b\n1,"p";"q"\n2,"r";"s"\n',
        "przecinek_tabulator_przy_cudzyslowie": b'id,tekst\n1,"a"\t"b"\n2,"c"\t"d"\n',
        "puste_linie_przed_naglowkiem": b"\n\r\nid;nazwa\r\n1;x\r\n",
    }

    def test_header_longer_than_64_kib_uses_same_delimiter_as_validation(self) -> None:
        content = b"x" * 70_000 + b";y\n1;2\n"

        info = validate_dataset_csv(SimpleUploadedFile("dane.csv", content, content_type="text/csv"))
        profile = profile_csv(io.BytesIO(content))

        self.assertEqual(info.delimiter, ";")
        self.assertEqual(profiling._detect_delimiter(io.BytesIO(content)), ";")
        # nazwy w profilu są skracane do MAX_COLUMN_NAME_LENGTH, więc porównujemy liczbę kolumn
        self.assertEqual(len(profile.columns), len(info.columns))
        self.assertEqual(len(profile.columns), 2)

    def test_profile_reads_same_columns_as_validation(self) -> None:
        for label, content in self.FILES.items():
            with self.subTest(plik=label):
                info = validate_dataset_csv(
                    SimpleUploadedFile("dane.csv", content, content_type="text/csv")
                )
                profile = profile_csv(io.BytesIO(content))

                self.assertEqual([c.name for c in profile.columns], info.columns)
                self.assertEqual(profiling._detect_delimiter(io.BytesIO(content)), info.delimiter)
