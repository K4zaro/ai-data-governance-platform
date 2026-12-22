"""Zbiór demo „Wnioski kredytowe” ze znanymi z góry wadami (IAP-91, IAP-119).

Na review pokazujemy dashboard jakości na zbiorze, którego wynik znamy przed oceną.
Dlatego wady nie są losowane procentowo, tylko mają stałe liczby i trafiają do
rozłącznych wierszy; losowanie (``random.Random(seed)``) wybiera tylko które wiersze
i jakie wartości. Ten sam seed daje ten sam plik.

Dane są w całości wymyślone, tak jak w ``synthetic_data`` (IAP-81): PESEL z datą z XXIII w.,
e-maile w zarezerwowanych domenach example.com / example.pl.

Wady (``DEFECTS``) i reguły, które je wykrywają (``DEMO_RULES``):
  * puste komórki w ``dochod_miesieczny``          -> kompletność,
  * zduplikowane wiersze (kopie całych wierszy)     -> unikalność (klucz ``id_wniosku``),
  * wiek spoza 18-100                               -> poprawność (RANGE),
  * e-mail w złym formacie                          -> poprawność (REGEX),
  * cel kredytu spoza słownika                      -> poprawność (ALLOWED_VALUES),
  * data decyzji wcześniejsza niż data wniosku      -> spójność (CROSS_COLUMN).

Oczekiwane wyniki po ocenie z tymi regułami, kluczem ``id_wniosku`` i SLA (zbiór oceniony
zaraz po wgraniu): ``EXPECTED_SCORES``. Wyliczenie jest w komentarzu przy stałej.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, timedelta
from typing import IO

from .synthetic_data import CITIES, FIRST_NAMES, LAST_NAMES, fake_pesel

DEFAULT_SEED = 91
DELIMITER = ","
LINE_END = "\n"

COLUMNS = (
    "id_wniosku",
    "imie",
    "nazwisko",
    "pesel",
    "email",
    "data_urodzenia",
    "wiek",
    "miasto",
    "status_zatrudnienia",
    "dochod_miesieczny",
    "kwota_kredytu",
    "okres_mies",
    "cel_kredytu",
    "data_wniosku",
    "data_decyzji",
    "decyzja",
)

ROWS = 200  # wszystkie wiersze danych, razem z duplikatami
KEY_COLUMNS = ["id_wniosku"]
SLA_DAYS = 30

PURPOSES = ("mieszkanie", "samochód", "remont", "konsolidacja", "edukacja", "gotówkowy")
EMPLOYMENT = ("umowa o pracę", "działalność", "umowa zlecenie", "emerytura", "bezrobotny")
DECISIONS = ("przyznany", "odrzucony", "w analizie")


@dataclass(frozen=True)
class Defects:
    missing_income: int = 24
    duplicates: int = 6
    invalid_age: int = 5
    invalid_email: int = 4
    invalid_purpose: int = 3
    decision_before_application: int = 4

    @property
    def accuracy_rows(self) -> int:
        """Wiersze łamiące co najmniej jedną regułę poprawności (wady są w różnych wierszach)."""
        return self.invalid_age + self.invalid_email + self.invalid_purpose


DEFECTS = Defects()

# Wartości użyte jako wady. Każda łamie swoją regułę z DEMO_RULES.
_BAD_AGES = ("-4", "0", "17", "131", "150")
_BAD_EMAILS = ("anna.nowak.example.com", "jan@@example.com", "@example.pl", "piotr kowal@example.com")
_BAD_PURPOSES = ("kasyno", "wakacje", "inny")

EMAIL_PATTERN = r"[a-z0-9._-]+@example\.(com|pl)"

# Reguły w formacie QualityRule (dimension, kind, columns, params), jak tworzą je formularze IAP-14.
DEMO_RULES = (
    {"dimension": "ACCURACY", "kind": "RANGE", "columns": ["wiek"], "params": {"min": 18, "max": 100}},
    {"dimension": "ACCURACY", "kind": "REGEX", "columns": ["email"], "params": {"pattern": EMAIL_PATTERN}},
    {
        "dimension": "ACCURACY",
        "kind": "ALLOWED_VALUES",
        "columns": ["cel_kredytu"],
        "params": {"values": list(PURPOSES), "ignore_case": False},
    },
    {
        "dimension": "CONSISTENCY",
        "kind": "CROSS_COLUMN",
        "columns": ["data_decyzji", "data_wniosku"],
        "params": {"operator": ">=", "compare_as": "date"},
    },
)

# Wyliczenie (wymiary wg „Reguł Wyliczania Jakości”, wagi równe):
#   kompletność = (1 - 24 / (200 × 16)) × 100 = 99.25
#   unikalność  = (200 - 6) / 200 × 100         = 97.0
#   poprawność  = (200 - (5 + 4 + 3)) / 200 × 100 = 94.0
#   spójność    = (200 - 4) / 200 × 100         = 98.0
#   aktualność  = 100.0 (wiek danych ≤ SLA)
#   DQS         = (99.25 + 97 + 94 + 98 + 100) / 5 = 97.65
EXPECTED_SCORES = {
    "completeness": 99.25,
    "uniqueness": 97.0,
    "accuracy": 94.0,
    "consistency": 98.0,
    "timeliness": 100.0,
    "dqs": 97.65,
}

_APPLICATION_START = date(2026, 9, 1)
_ASCII = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")


def _ascii(text: str) -> str:
    return text.translate(_ASCII).lower()


def write_demo_credit_csv(stream: IO[bytes], *, seed: int = DEFAULT_SEED) -> int:
    """Zapisuje zbiór demo do ``stream`` (UTF-8, separator ``,``). Zwraca liczbę wierszy danych."""
    rows = demo_credit_rows(seed)
    stream.write((DELIMITER.join(COLUMNS) + LINE_END).encode("utf-8"))
    for row in rows:
        stream.write((DELIMITER.join(row) + LINE_END).encode("utf-8"))
    return len(rows)


def demo_credit_rows(seed: int = DEFAULT_SEED) -> list[list[str]]:
    """Wiersze zbioru (bez nagłówka) z wadami z ``DEFECTS`` w rozłącznych wierszach."""
    rng = random.Random(seed)
    unique = ROWS - DEFECTS.duplicates
    rows = [_clean_row(rng, row_id) for row_id in range(1, unique + 1)]

    defect_sizes = (
        ("income", DEFECTS.missing_income),
        ("age", DEFECTS.invalid_age),
        ("email", DEFECTS.invalid_email),
        ("purpose", DEFECTS.invalid_purpose),
        ("decision", DEFECTS.decision_before_application),
        ("duplicate_source", DEFECTS.duplicates),
    )
    picked = rng.sample(range(unique), sum(size for _, size in defect_sizes))
    groups, start = {}, 0
    for name, size in defect_sizes:
        groups[name] = picked[start : start + size]
        start += size

    index = {name: COLUMNS.index(name) for name in COLUMNS}
    for i in groups["income"]:
        rows[i][index["dochod_miesieczny"]] = ""
    for i, value in zip(groups["age"], _BAD_AGES):
        rows[i][index["wiek"]] = value
    for i, value in zip(groups["email"], _BAD_EMAILS):
        rows[i][index["email"]] = value
    for i, value in zip(groups["purpose"], _BAD_PURPOSES):
        rows[i][index["cel_kredytu"]] = value
    for i in groups["decision"]:
        applied = date.fromisoformat(rows[i][index["data_wniosku"]])
        rows[i][index["data_decyzji"]] = (applied - timedelta(days=rng.randint(1, 10))).isoformat()

    # Duplikaty to kopie wierszy bez wad, wstawione w losowe miejsca po oryginale:
    # zmieniają tylko unikalność. Pozycję oryginału szukamy na nowo, bo wstawki ją przesuwają.
    for source in [rows[i] for i in groups["duplicate_source"]]:
        position = rows.index(source)
        rows.insert(rng.randint(position + 1, len(rows)), list(source))
    return rows


def _clean_row(rng: random.Random, row_id: int) -> list[str]:
    first_name = rng.choice(FIRST_NAMES)
    last_name = rng.choice(LAST_NAMES)
    # Nierówny rozkład wieku: większość wnioskodawców ma 25-40 lat.
    age = int(rng.triangular(19, 75, 30))
    applied = _APPLICATION_START + timedelta(days=rng.randint(0, 90))
    birth = applied - timedelta(days=age * 365 + rng.randint(0, 364))
    decided = applied + timedelta(days=rng.randint(0, 21))
    income = round(rng.lognormvariate(8.6, 0.45), -1)  # ok. 3 000-12 000 zł
    values = {
        "id_wniosku": f"WK-{row_id:05d}",
        "imie": first_name,
        "nazwisko": last_name,
        "pesel": fake_pesel(rng, birth),
        "email": f"{_ascii(first_name)}.{_ascii(last_name)}{row_id}@{rng.choice(('example.com', 'example.pl'))}",
        "data_urodzenia": birth.isoformat(),
        "wiek": str(age),
        "miasto": rng.choice(CITIES),
        "status_zatrudnienia": rng.choice(EMPLOYMENT),
        "dochod_miesieczny": f"{income:.2f}",
        "kwota_kredytu": f"{rng.randrange(5_000, 400_001, 500):.2f}",
        "okres_mies": str(rng.choice((12, 24, 36, 48, 60, 84, 120, 240, 360))),
        "cel_kredytu": rng.choice(PURPOSES),
        "data_wniosku": applied.isoformat(),
        "data_decyzji": decided.isoformat(),
        "decyzja": rng.choice(DECISIONS),
    }
    return [values[name] for name in COLUMNS]
