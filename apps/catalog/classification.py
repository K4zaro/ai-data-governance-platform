"""Automatyczna klasyfikacja kolumn (IAP-11, FR-1.3).

Moduł nie zna bazy ani Celery: dostaje nazwę kolumny i jej niepuste wartości tekstowe,
a zwraca ``ColumnClassification``. Wynik zawiera wyłącznie klasyfikację, rozpoznany typ
i pewność detekcji, nigdy wartości z pliku (NFR-1).

Kolejność reguł (pierwsza pasująca wygrywa):
  1. nazwa ze słownika kategorii szczególnych (art. 9 RODO)  -> SENSITIVE
  2. wartości: co najmniej ``MATCH_THRESHOLD`` niepustych pasuje do detektora -> PII
  3. nazwa ze słownika danych osobowych                    -> PII
  4. nic nie pasuje                                         -> INTERNAL (bezpieczniejsze niż PUBLIC)

Automat nigdy nie nadaje PUBLIC; tę klasyfikację ustawia ręcznie Steward (IAP-83).

Pewność detekcji (``confidence``, 0-1) to odsetek niepustych wartości pasujących do
detektora rozpoznanego typu. Jeśli typ nie ma detektora wartości (np. nazwisko, zdrowie)
albo kolumna dostała INTERNAL, pewność jest ``None``: nie mamy czego zmierzyć.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

# Wartości zgodne z DatasetColumn.Classification (moduł celowo nie importuje modeli).
CLASSIFICATION_INTERNAL = "INTERNAL"
CLASSIFICATION_PII = "PII"
CLASSIFICATION_SENSITIVE = "SENSITIVE"

# Typy rozpoznawane na wartościach (DatasetColumn.detected_type).
TYPE_PESEL = "PESEL"
TYPE_NIP = "NIP"
TYPE_EMAIL = "EMAIL"
TYPE_PHONE = "PHONE"
TYPE_BANK_ACCOUNT = "BANK_ACCOUNT"

# Odsetek niepustych wartości, który musi pasować do detektora (ustalone przy starcie IAP-11).
MATCH_THRESHOLD = 0.8

DICTIONARIES_PATH = Path(__file__).resolve().parent / "data" / "classification_dictionaries.json"


@dataclass(frozen=True)
class ColumnClassification:
    classification: str
    detected_type: str = ""
    confidence: float | None = None


# --- detektory wartości -----------------------------------------------------------------

_PESEL_RE = r"[0-9]{11}"
_PESEL_WEIGHTS = np.array([1, 3, 7, 9, 1, 3, 7, 9, 1, 3], dtype=np.int64)

# NIP: 10 cyfr, opcjonalnie z prefiksem PL i myślnikami lub spacjami (np. 123-456-78-90,
# 123-45-67-890).
_NIP_RE = r"(?:PL ?)?[0-9]{3}[- ]?[0-9]{2,3}[- ]?[0-9]{2}[- ]?[0-9]{2,3}"
_NIP_WEIGHTS = (6, 5, 7, 2, 3, 4, 5, 6, 7)

_EMAIL_RE = r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"

# Numer z prefiksem kraju albo z separatorami grupującymi cyfry (np. "+48 600 100 200",
# "600-100-200", "12 345 67 89"). Same 9 cyfr bez formatowania to zwykle identyfikator,
# więc liczą się tylko wtedy, gdy nazwa kolumny wskazuje telefon (patrz _phone_matches).
_PHONE_FORMATTED_RE = (
    r"(?:(?:\+|00)48[ -]?[0-9]{9}"
    r"|(?:(?:\+|00)48[ -]?)?\(?[0-9]{2,3}\)?[ -][0-9]{3}[ -][0-9]{2,3}(?:[ -][0-9]{2})?)"
)
_PHONE_BARE_RE = r"[0-9]{9}"

# NRB (26 cyfr) albo IBAN z kodem kraju; spacje między grupami są dozwolone.
_ACCOUNT_RE = r"(?:[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}|[0-9]{26})"


def _pesel_matches(values: pd.Series) -> pd.Series:
    """PESEL: 11 cyfr i poprawna cyfra kontrolna (wagi 1-3-7-9)."""
    result = pd.Series(False, index=values.index)
    candidates = values[values.str.fullmatch(_PESEL_RE)]
    if candidates.empty:
        return result
    digits = (
        np.frombuffer("".join(candidates).encode("ascii"), dtype=np.uint8).reshape(-1, 11)
        - ord("0")
    ).astype(np.int64)
    control = (10 - (digits[:, :10] @ _PESEL_WEIGHTS) % 10) % 10
    result.loc[candidates.index] = control == digits[:, 10]
    return result


def _nip_matches(values: pd.Series) -> pd.Series:
    """NIP: 10 cyfr i poprawna cyfra kontrolna (wagi 6-5-7-2-3-4-5-6-7, modulo 11)."""
    upper = values.str.upper()
    digits = upper.str.replace(r"^PL|[- ]", "", regex=True)
    candidates = digits[upper.str.fullmatch(_NIP_RE) & digits.str.fullmatch(r"[0-9]{10}")]
    result = pd.Series(False, index=values.index)
    if not candidates.empty:
        result.loc[candidates.index] = candidates.map(_nip_checksum_ok).astype(bool)
    return result


def _nip_checksum_ok(nip: str) -> bool:
    control = sum(int(digit) * weight for digit, weight in zip(nip, _NIP_WEIGHTS)) % 11
    return control != 10 and control == int(nip[9])


def _email_matches(values: pd.Series) -> pd.Series:
    return values.str.fullmatch(_EMAIL_RE)


def _phone_matches(values: pd.Series, *, name_suggests_phone: bool) -> pd.Series:
    """Polski numer telefonu: dokładnie 9 cyfr po opcjonalnym prefiksie +48 / 0048."""
    national_digits = values.str.replace(r"^(?:\+|00)48", "", regex=True).str.replace(
        r"[^0-9]", "", regex=True
    )
    matches = values.str.fullmatch(_PHONE_FORMATTED_RE) & (national_digits.str.len() == 9)
    if name_suggests_phone:
        matches |= values.str.fullmatch(_PHONE_BARE_RE)
    return matches


def _account_matches(values: pd.Series) -> pd.Series:
    """Numer konta: NRB albo IBAN z poprawną sumą kontrolną mod 97 (ISO 13616)."""
    compact = values.str.replace(" ", "", regex=False).str.upper()
    candidates = compact[compact.str.fullmatch(_ACCOUNT_RE)]
    result = pd.Series(False, index=values.index)
    if not candidates.empty:
        result.loc[candidates.index] = candidates.map(_iban_checksum_ok).astype(bool)
    return result


def _iban_checksum_ok(account: str) -> bool:
    if account.isdigit():  # NRB to polski IBAN bez prefiksu kraju
        account = "PL" + account
    rearranged = account[4:] + account[:4]
    numeric = "".join(str(int(char, 36)) for char in rearranged)
    return int(numeric) % 97 == 1


# Kolejność rozstrzyga remis przy tej samej pewności (od najbardziej specyficznego).
_VALUE_DETECTORS: tuple[tuple[str, Callable[..., pd.Series]], ...] = (
    (TYPE_PESEL, _pesel_matches),
    (TYPE_NIP, _nip_matches),
    (TYPE_BANK_ACCOUNT, _account_matches),
    (TYPE_EMAIL, _email_matches),
    (TYPE_PHONE, _phone_matches),
)


# --- słowniki nazw ----------------------------------------------------------------------

@dataclass(frozen=True)
class _NameEntry:
    category: str
    tokens: tuple[str, ...]
    last_is_prefix: bool


@dataclass(frozen=True)
class _Dictionaries:
    sensitive: tuple[_NameEntry, ...]
    pii: tuple[_NameEntry, ...]


_CAMEL_BOUNDARY = re.compile(r"(?<=[a-ząćęłńóśźż0-9])(?=[A-ZĄĆĘŁŃÓŚŹŻ])")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_POLISH_L = str.maketrans({"ł": "l", "Ł": "L"})  # NFKD nie rozkłada litery ł


def name_tokens(name: str) -> tuple[str, ...]:
    """Dzieli nazwę na słowa: małe litery, bez polskich znaków, bez separatorów."""
    text = _CAMEL_BOUNDARY.sub("_", name).translate(_POLISH_L).lower()
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return tuple(token for token in _NON_ALNUM.split(text) if token)


def _entry(category: str, raw: str) -> _NameEntry:
    last_is_prefix = raw.endswith("*")
    tokens = name_tokens(raw.rstrip("*"))
    if not tokens:
        raise ValueError(f"Pusty wpis słownika klasyfikacji w kategorii {category!r}.")
    return _NameEntry(category=category, tokens=tokens, last_is_prefix=last_is_prefix)


@lru_cache(maxsize=1)
def load_dictionaries(path: Path = DICTIONARIES_PATH) -> _Dictionaries:
    with open(path, encoding="utf-8") as file:
        data = json.load(file)
    groups = {}
    for group in ("sensitive", "pii"):
        categories = data.get(group)
        if not isinstance(categories, dict) or not categories:
            raise ValueError(f"Słownik klasyfikacji nie ma sekcji {group!r}.")
        groups[group] = tuple(
            _entry(category, raw) for category, entries in categories.items() for raw in entries
        )
    return _Dictionaries(**groups)


def _entry_matches(tokens: tuple[str, ...], entry: _NameEntry) -> bool:
    size = len(entry.tokens)
    for start in range(len(tokens) - size + 1):
        window = tokens[start : start + size]
        if window[:-1] != entry.tokens[:-1]:
            continue
        last, expected = window[-1], entry.tokens[-1]
        if last == expected or (entry.last_is_prefix and last.startswith(expected)):
            return True
    return False


def _match_name(tokens: tuple[str, ...], entries: tuple[_NameEntry, ...]) -> str:
    """Zwraca kategorię najdłuższego pasującego wpisu albo pusty ciąg."""
    best: _NameEntry | None = None
    for entry in entries:
        if _entry_matches(tokens, entry) and (best is None or len(entry.tokens) > len(best.tokens)):
            best = entry
    return best.category if best else ""


# --- klasyfikacja -----------------------------------------------------------------------

def classify_column(name: str, present_values: pd.Series) -> ColumnClassification:
    """Klasyfikuje kolumnę na podstawie nazwy i niepustych wartości (typ ``str``).

    ``present_values`` nie może zawierać braków (puste, NULL itp. odfiltrowuje profilowanie).
    """
    dictionaries = load_dictionaries()
    tokens = name_tokens(name)

    sensitive_category = _match_name(tokens, dictionaries.sensitive)
    if sensitive_category:
        return ColumnClassification(CLASSIFICATION_SENSITIVE, sensitive_category)

    pii_category = _match_name(tokens, dictionaries.pii)
    ratios = _detector_ratios(
        present_values.str.strip(), name_suggests_phone=pii_category == TYPE_PHONE
    )

    detected = [(ratio, -order, kind) for order, (kind, ratio) in enumerate(ratios.items())]
    best_ratio, _, best_kind = max(detected, default=(0.0, 0, ""))
    if best_ratio >= MATCH_THRESHOLD:
        return ColumnClassification(CLASSIFICATION_PII, best_kind, best_ratio)

    if pii_category:
        # Nazwa wskazuje dane osobowe; jeśli typ ma detektor, pokazujemy, ile wartości pasuje.
        return ColumnClassification(CLASSIFICATION_PII, pii_category, ratios.get(pii_category))

    return ColumnClassification(CLASSIFICATION_INTERNAL)


def _detector_ratios(values: pd.Series, *, name_suggests_phone: bool) -> dict[str, float]:
    if values.empty:
        return {}
    ratios = {}
    for kind, detector in _VALUE_DETECTORS:
        if kind == TYPE_PHONE:
            matches = detector(values, name_suggests_phone=name_suggests_phone)
        else:
            matches = detector(values)
        ratios[kind] = round(float(matches.mean()), 4)
    return ratios
