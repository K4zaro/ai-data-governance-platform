"""Ocena jakości na przykładzie policzonym ręcznie (IAP-98, kryteria testów IAP-13).

Zasady: strona Confluence „Reguły Wyliczania Jakości”. Przykład pokrywa kryteria testów
IAP-13: przykład policzony ręcznie, brak SLA, pusta kolumna, duplikaty.

Zbiór: 10 wierszy × 5 kolumn = 50 komórek. Wiersz 10 to kopia wiersza 3 zapisana innymi
zapisami braku (``NULL``/``null``, pusty/``NULL``); wiersz 7 powtarza ``id=2``.

 #  | id | imie  | email      | miasto | fax
----+----+-------+------------+--------+---------
 1  | 1  | Anna  | anna@x.pl  | Kraków | (pusty)
 2  | 2  | Jan   | jan@x.pl   | Gdańsk | NULL
 3  | 3  | Ola   | NULL       | Łódź   | (pusty)
 4  | 4  | Piotr | piotr@x.pl | N/A    | n/a
 5  | 5  | none  | ewa@x.pl   | Poznań | (spacje)
 6  | 6  | Adam  | (pusty)    | Kraków | NULL
 7  | 2  | Marek | marek@x.pl | Lublin | (pusty)
 8  | 8  | Kasia | kasia@x.pl | Opole  | None
 9  | 9  | Tomek | tomek@x.pl | Toruń  | NA
 10 | 3  | Ola   | null       | Łódź   | NULL

Kompletność = (1 − braki / komórki) × 100%
    id      0 braków  → 10/10 = 100%
    imie    1 (w. 5)  →  9/10 =  90%
    email   3 (w. 3, 6, 10) → 7/10 = 70%
    miasto  1 (w. 4)  →  9/10 =  90%
    fax    10         →  0/10 =   0%   (pusta kolumna)
    ogółem 15 braków  → 35/50 =  70%

Unikalność = różne wartości klucza / wiersze × 100%
    cały wiersz: wiersz 10 = wiersz 3 (zapisy braku to ta sama wartość) → 9/10 = 90%
    klucz id:    wiersz 7 (id=2) i 10 (id=3) to duplikaty               → 8/10 = 80%
    klucz pesel: brak kolumny w wersji                                  → nieoceniona

Aktualność (SLA 7 dni, wiek 10.5 dnia): (2·7 − 10.5) / 7 × 100% = 3.5/7 = 50%
    brak SLA → nieoceniona

DQS = Σ (w × W) / Σ w, tylko wymiary ocenione
    klucz id, SLA 7, wagi równe:    (70 + 80 + 50) / 3     = 66.666… → 66.67
    cały wiersz, SLA 7, wagi równe: (70 + 90 + 50) / 3     = 70.00
    klucz id, brak SLA:             (70 + 80) / 2          = 75.00
    klucz id, SLA 7, wagi 2/1/1:    (2·70 + 80 + 50) / 4   = 67.50
    klucz pesel, brak SLA:          70 / 1                 = 70.00
"""
import io
from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from apps.quality.scoring import WARNING_KEY_COLUMNS_MISSING, assess_csv

EXAMPLE_CSV = (
    "id,imie,email,miasto,fax\n"
    "1,Anna,anna@x.pl,Kraków,\n"
    "2,Jan,jan@x.pl,Gdańsk,NULL\n"
    "3,Ola,NULL,Łódź,\n"
    "4,Piotr,piotr@x.pl,N/A,n/a\n"
    "5,none,ewa@x.pl,Poznań,   \n"
    "6,Adam,,Kraków,NULL\n"
    "2,Marek,marek@x.pl,Lublin,\n"
    "8,Kasia,kasia@x.pl,Opole,None\n"
    "9,Tomek,tomek@x.pl,Toruń,NA\n"
    "3,Ola,null,Łódź,NULL\n"
)

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
UPLOADED_AT = NOW - timedelta(days=10, hours=12)  # wiek 10.5 dnia
SLA_DAYS = 7


def _assess(**kwargs):
    params = {"key_columns": ["id"], "uploaded_at": UPLOADED_AT, "sla_days": SLA_DAYS, "now": NOW}
    params.update(kwargs)
    return assess_csv(io.BytesIO(EXAMPLE_CSV.encode("utf-8")), **params)


class HandComputedExampleTests(SimpleTestCase):
    def test_completeness_overall_and_per_column(self):
        result = _assess()

        self.assertEqual(result.completeness, 70.0)
        self.assertEqual(
            result.column_details["columns"],
            {
                "id": {"completeness": 100.0, "missing": 0},
                "imie": {"completeness": 90.0, "missing": 1},
                "email": {"completeness": 70.0, "missing": 3},
                "miasto": {"completeness": 90.0, "missing": 1},
                "fax": {"completeness": 0.0, "missing": 10},
            },
        )

    def test_empty_column(self):
        result = _assess()

        self.assertEqual(
            result.column_details["columns"]["fax"], {"completeness": 0.0, "missing": 10}
        )

    def test_duplicates_whole_row(self):
        result = _assess(key_columns=[])

        self.assertEqual(result.uniqueness, 90.0)
        self.assertEqual(
            result.column_details["uniqueness"], {"key_columns": [], "duplicates": 1}
        )

    def test_duplicates_by_key(self):
        result = _assess()

        self.assertEqual(result.uniqueness, 80.0)
        self.assertEqual(
            result.column_details["uniqueness"], {"key_columns": ["id"], "duplicates": 2}
        )

    def test_missing_key_column(self):
        result = _assess(key_columns=["pesel"])

        self.assertIsNone(result.uniqueness)
        self.assertEqual(
            [w["code"] for w in result.column_details["warnings"]], [WARNING_KEY_COLUMNS_MISSING]
        )

    def test_timeliness(self):
        result = _assess()

        self.assertEqual(result.timeliness, 50.0)
        self.assertEqual(result.column_details["timeliness"], {"sla_days": 7, "age_days": 10.5})

    def test_without_sla(self):
        result = _assess(sla_days=None)

        self.assertIsNone(result.timeliness)
        self.assertEqual(result.dqs, 75.0)

    def test_dqs_scenarios(self):
        scenarios = [
            ("klucz id, SLA 7, wagi równe", {}, 66.67),
            ("cały wiersz, SLA 7, wagi równe", {"key_columns": []}, 70.0),
            ("klucz id, brak SLA", {"sla_days": None}, 75.0),
            (
                "klucz id, SLA 7, wagi 2/1/1",
                {
                    "weights": {
                        "completeness": 2,
                        "uniqueness": 1,
                        "accuracy": 1,
                        "consistency": 1,
                        "timeliness": 1,
                    }
                },
                67.5,
            ),
            ("klucz pesel, brak SLA", {"key_columns": ["pesel"], "sla_days": None}, 70.0),
        ]
        for name, kwargs, expected in scenarios:
            with self.subTest(name):
                self.assertEqual(_assess(**kwargs).dqs, expected)

    def test_full_result(self):
        result = _assess()

        self.assertEqual(
            result.as_model_fields(),
            {
                "completeness": 70.0,
                "uniqueness": 80.0,
                "accuracy": None,
                "consistency": None,
                "timeliness": 50.0,
                "dqs": 66.67,
                "column_details": {
                    "row_count": 10,
                    "columns": {
                        "id": {"completeness": 100.0, "missing": 0},
                        "imie": {"completeness": 90.0, "missing": 1},
                        "email": {"completeness": 70.0, "missing": 3},
                        "miasto": {"completeness": 90.0, "missing": 1},
                        "fax": {"completeness": 0.0, "missing": 10},
                    },
                    "uniqueness": {"key_columns": ["id"], "duplicates": 2},
                    "timeliness": {"sla_days": 7, "age_days": 10.5},
                    "warnings": [],
                },
            },
        )
