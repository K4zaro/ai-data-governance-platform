"""Syntetyczny plik CSV do pomiarów profilowania (IAP-81) i danych demo.

Dane są w całości wymyślone i celowo nie mogą należeć do prawdziwych osób ani firm,
a mimo to przechodzą detektory klasyfikacji (``apps.catalog.classification``):
  * PESEL: poprawna cyfra kontrolna, ale data urodzenia w latach 2200-2299 (miesiąc + 60),
  * NIP: poprawna cyfra kontrolna, ale prefiks urzędu skarbowego ``000`` (nie istnieje),
  * numer konta: poprawna suma mod 97, ale numer rozliczeniowy banku ``00000000``,
  * telefon: ``+48 0xx xxx xxx`` (polskie numery krajowe nie zaczynają się od 0),
  * e-mail: zarezerwowane domeny ``example.com`` / ``example.pl`` (RFC 2606).

Moduł nie zna bazy ani Django: zapisuje plik do strumienia binarnego.
"""
from __future__ import annotations

import random
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import IO

DEFAULT_SEED = 81
DELIMITER = ","
LINE_END = "\n"
# Odsetek pustych komórek w kolumnach, które mogą mieć braki.
MISSING_RATIO = 0.03

COLUMNS = (
    "id",
    "imie",
    "nazwisko",
    "pesel",
    "email",
    "telefon",
    "nip_firmy",
    "nr_konta",
    "data_urodzenia",
    "miasto",
    "kod_pocztowy",
    "kwota_zamowienia",
    "liczba_zamowien",
    "aktywny",
    "data_rejestracji",
    "uwagi",
)
# Kolumny, w których losowo zostawiamy puste komórki (kompletność < 100%).
OPTIONAL_COLUMNS = frozenset({"email", "telefon", "nip_firmy", "kod_pocztowy", "uwagi"})

FIRST_NAMES = (
    "Anna", "Maria", "Katarzyna", "Małgorzata", "Agnieszka", "Barbara", "Ewa", "Zofia",
    "Piotr", "Krzysztof", "Andrzej", "Tomasz", "Paweł", "Michał", "Łukasz", "Jakub",
)
LAST_NAMES = (
    "Nowak", "Kowalski", "Wiśniewski", "Wójcik", "Kowalczyk", "Kamiński", "Lewandowski",
    "Zieliński", "Szymański", "Woźniak", "Dąbrowski", "Kozłowski", "Jankowski", "Mazur",
)
CITIES = (
    "Białystok", "Warszawa", "Kraków", "Łódź", "Wrocław", "Poznań", "Gdańsk", "Szczecin",
    "Lublin", "Suwałki", "Łomża", "Augustów",
)
NOTE_WORDS = (
    "klient", "zamówienie", "dostawa", "reklamacja", "faktura", "kontakt", "termin",
    "płatność", "rabat", "zwrot", "uwaga", "pilne", "telefonicznie", "mailowo", "odbiór",
)

_PESEL_WEIGHTS = (1, 3, 7, 9, 1, 3, 7, 9, 1, 3)
_NIP_WEIGHTS = (6, 5, 7, 2, 3, 4, 5, 6, 7)
_FAKE_BANK_CODE = "00000000"
_FAKE_NIP_PREFIX = "000"
_PESEL_MONTH_OFFSET_2200 = 60
_REGISTRATION_START = datetime(2024, 1, 1)


@dataclass(frozen=True)
class SyntheticCsvStats:
    rows: int
    bytes_written: int


def write_synthetic_csv(
    stream: IO[bytes],
    *,
    rows: int | None = None,
    max_bytes: int | None = None,
    seed: int = DEFAULT_SEED,
    column_copies: int = 1,
) -> SyntheticCsvStats:
    """Zapisuje nagłówek i wiersze syntetycznego zbioru do ``stream`` (UTF-8, separator ``,``).

    Kończy po ``rows`` wierszach albo przed wierszem, który przekroczyłby ``max_bytes``
    (rozmiar całego pliku z nagłówkiem). Trzeba podać co najmniej jeden z limitów.
    Ten sam ``seed`` i ``column_copies`` dają ten sam plik. Kopie kolumn służą
    do pomiaru szerokich plików (IAP-85).
    """
    if rows is None and max_bytes is None:
        raise ValueError("Podaj liczbę wierszy albo maksymalny rozmiar pliku.")
    if rows is not None and rows < 0:
        raise ValueError("Liczba wierszy nie może być ujemna.")
    if column_copies < 1:
        raise ValueError("Liczba kopii kolumn musi być dodatnia.")

    columns = list(COLUMNS) + [
        f"{name}_{copy}" for copy in range(2, column_copies + 1) for name in COLUMNS
    ]
    header = (DELIMITER.join(columns) + LINE_END).encode("utf-8")
    if max_bytes is not None and len(header) > max_bytes:
        raise ValueError("Limit rozmiaru jest mniejszy niż sam nagłówek.")
    stream.write(header)
    written = len(header)
    count = 0
    for line in _lines(random.Random(seed), column_copies=column_copies):
        if rows is not None and count >= rows:
            break
        encoded = line.encode("utf-8")
        if max_bytes is not None and written + len(encoded) > max_bytes:
            break
        stream.write(encoded)
        written += len(encoded)
        count += 1
    return SyntheticCsvStats(rows=count, bytes_written=written)


def _lines(rng: random.Random, *, column_copies: int) -> Iterator[str]:
    row_id = 0
    while True:
        row_id += 1
        yield DELIMITER.join(_row(rng, row_id) * column_copies) + LINE_END


def _row(rng: random.Random, row_id: int) -> list[str]:
    first_name = rng.choice(FIRST_NAMES)
    last_name = rng.choice(LAST_NAMES)
    birth_date = _fake_birth_date(rng)
    values = {
        "id": str(row_id),
        "imie": first_name,
        "nazwisko": last_name,
        "pesel": fake_pesel(rng, birth_date),
        "email": f"{_ascii(first_name)}.{_ascii(last_name)}{row_id}@{rng.choice(('example.com', 'example.pl'))}",
        "telefon": f"+48 0{rng.randint(0, 99):02d} {rng.randint(0, 999):03d} {rng.randint(0, 999):03d}",
        "nip_firmy": fake_nip(rng),
        "nr_konta": fake_bank_account(rng),
        # Data urodzenia w kolumnie jest realistyczna (XX w.); PESEL koduje rok 2200+.
        "data_urodzenia": birth_date.isoformat(),
        "miasto": rng.choice(CITIES),
        "kod_pocztowy": f"{rng.randint(0, 99):02d}-{rng.randint(0, 999):03d}",
        "kwota_zamowienia": f"{rng.uniform(1, 20000):.2f}",
        "liczba_zamowien": str(rng.randint(0, 250)),
        "aktywny": rng.choice(("true", "false")),
        "data_rejestracji": (
            _REGISTRATION_START + timedelta(seconds=rng.randint(0, 3 * 365 * 24 * 3600))
        ).isoformat(),
        "uwagi": " ".join(rng.choices(NOTE_WORDS, k=rng.randint(3, 12))),
    }
    return [
        "" if name in OPTIONAL_COLUMNS and rng.random() < MISSING_RATIO else values[name]
        for name in COLUMNS
    ]


def _fake_birth_date(rng: random.Random) -> date:
    return date(1950, 1, 1) + timedelta(days=rng.randint(0, 50 * 365))


def fake_pesel(rng: random.Random, birth_date: date) -> str:
    """PESEL z poprawną cyfrą kontrolną i datą z XXIII w. (nie może należeć do żywej osoby)."""
    month = birth_date.month + _PESEL_MONTH_OFFSET_2200
    body = f"{birth_date.year % 100:02d}{month:02d}{birth_date.day:02d}{rng.randint(0, 9999):04d}"
    control = (10 - sum(int(d) * w for d, w in zip(body, _PESEL_WEIGHTS)) % 10) % 10
    return body + str(control)


def fake_nip(rng: random.Random) -> str:
    """NIP z poprawną cyfrą kontrolną i nieistniejącym prefiksem urzędu ``000``."""
    while True:
        body = _FAKE_NIP_PREFIX + f"{rng.randint(0, 999999):06d}"
        control = sum(int(d) * w for d, w in zip(body, _NIP_WEIGHTS)) % 11
        if control != 10:  # takiego NIP-u nie wydaje się; losujemy ponownie
            return f"{body[:3]}-{body[3:6]}-{body[6:8]}-{body[8]}{control}"


def fake_bank_account(rng: random.Random) -> str:
    """NRB (26 cyfr) z poprawną sumą mod 97 i nieistniejącym numerem banku ``00000000``."""
    bban = _FAKE_BANK_CODE + f"{rng.randrange(10**16):016d}"
    # IBAN: cyfry kontrolne = 98 - (BBAN + "PL00" jako liczby) mod 97; P=25, L=21.
    check = 98 - int(bban + "252100") % 97
    nrb = f"{check:02d}{bban}"
    return " ".join([nrb[:2]] + [nrb[i : i + 4] for i in range(2, 26, 4)])


_ASCII = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")


def _ascii(text: str) -> str:
    return text.translate(_ASCII).lower()
