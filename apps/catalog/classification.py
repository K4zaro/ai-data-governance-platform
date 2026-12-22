"""Automatyczna klasyfikacja kolumn (IAP-11, FR-1.3).

Moduł nie zna bazy ani Celery: dostaje nazwę kolumny i jej niepuste wartości tekstowe,
a zwraca ``ColumnClassification``. Wynik zawiera wyłącznie klasyfikację, rozpoznany typ
i pewność detekcji, nigdy wartości z pliku (NFR-1).

Kolejność reguł (pierwsza pasująca wygrywa):
  1. nazwa ze słownika kategorii szczególnych (art. 9 RODO)  -> SENSITIVE
  2. wartości: co najmniej ``MATCH_THRESHOLD`` niepustych pasuje do detektora -> PII
  3. nazwa ze słownika danych osobowych                    -> PII, chyba że wartości są
     wyraźnie innego rodzaju niż typ z nazwy: flaga (boolean, true/false, tak/nie), np.
     ``email_verified``, albo - dla typów numerycznych (PESEL, NIP, telefon, konto) - same
     krótkie liczby, np. ``liczba_telefonow``. Wartości, które tylko nie pasują do wzorca
     (numer zagraniczny, VAT UE, zamaskowany e-mail), nie przeczą nazwie: PII z pewnością 0.0
  4. nic nie pasuje                                         -> INTERNAL (bezpieczniejsze niż PUBLIC)

Nazwy ze słownika ``ignore`` (np. ``adres_url``) nie dają PII po nazwie.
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
# Porównujemy surowy odsetek; zaokrąglamy dopiero pewność zapisywaną w bazie.
MATCH_THRESHOLD = 0.8
CONFIDENCE_DECIMALS = 4

# Równe apps.catalog.profiling.DTYPE_BOOLEAN (profiling importuje ten moduł, nie odwrotnie).
DTYPE_BOOLEAN = "boolean"

# Wartości flagi (porównanie bez wielkości liter); kolumna z samymi flagami nie jest PII.
FLAG_TOKENS = frozenset({"true", "false", "tak", "nie", "yes", "no", "t", "f", "y", "n"})
# "Krótka liczba" przeczy typom numerycznym: najkrótszy z nich (telefon) ma 9 cyfr.
SHORT_NUMBER_MAX_DIGITS = 6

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
_NIP_WEIGHTS = np.array([6, 5, 7, 2, 3, 4, 5, 6, 7], dtype=np.int64)

# \w obejmuje litery Unicode, więc adresy z polskimi literami (łukasz@example.pl) też pasują.
_EMAIL_RE = r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)*\.[^\W\d_]{2,}"

# Numer z prefiksem kraju albo z separatorami grupującymi cyfry (np. "+48 600 100 200",
# "600-100-200", "12 345 67 89"). Dwa zapisy są niejednoznaczne i liczą się tylko wtedy,
# gdy nazwa kolumny wskazuje telefon (patrz _phone_matches):
#   * same 9 cyfr bez formatowania - zwykle identyfikator (numer klienta, zamówienia),
#   * "ddd ddd ddd" bez +48 - tak samo wygląda kwota z odstępami tysięcy (100 000 000).
_PHONE_PREFIX = r"\(?(?:\+|00)48\)?"
_PHONE_FORMATTED_RE = (
    rf"(?:{_PHONE_PREFIX}[ .-]?[0-9]{{9}}"
    rf"|(?:{_PHONE_PREFIX}[ .-]?)?\(?[0-9]{{2,3}}\)?[ .-][0-9]{{3}}[ .-][0-9]{{2,3}}(?:[ .-][0-9]{{2}})?)"
)
_PHONE_BARE_RE = r"[0-9]{9}"
# Kwota z separatorem tysięcy (spacja albo kropka) wygląda jak "ddd ddd ddd".
_PHONE_AMOUNT_LIKE_RE = r"[0-9]{3}([ .])[0-9]{3}\1[0-9]{3}"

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
        numbers = (
            np.frombuffer("".join(candidates).encode("ascii"), dtype=np.uint8).reshape(-1, 10)
            - ord("0")
        ).astype(np.int64)
        control = numbers[:, :9] @ _NIP_WEIGHTS % 11
        result.loc[candidates.index] = (control != 10) & (control == numbers[:, 9])
    return result


def _email_matches(values: pd.Series) -> pd.Series:
    return values.str.fullmatch(_EMAIL_RE)


def _phone_matches(values: pd.Series, *, name_suggests_phone: bool) -> pd.Series:
    """Polski numer telefonu: dokładnie 9 cyfr po opcjonalnym prefiksie +48 / 0048."""
    formatted = values[values.str.fullmatch(_PHONE_FORMATTED_RE)]
    matches = pd.Series(False, index=values.index)
    if not formatted.empty:
        national_digits = formatted.str.replace(
            rf"^{_PHONE_PREFIX}", "", regex=True
        ).str.replace(r"[^0-9]", "", regex=True)
        valid = national_digits.str.len() == 9
        if not name_suggests_phone:
            valid &= ~formatted.str.fullmatch(_PHONE_AMOUNT_LIKE_RE)
        matches.loc[formatted.index] = valid
    if name_suggests_phone:
        matches |= values.str.fullmatch(_PHONE_BARE_RE)
    return matches


def _account_matches(values: pd.Series) -> pd.Series:
    """Numer konta: NRB albo IBAN z poprawną sumą kontrolną mod 97 (ISO 13616)."""
    compact = values.str.replace(" ", "", regex=False).str.upper()
    candidates = compact[compact.str.fullmatch(_ACCOUNT_RE)]
    result = pd.Series(False, index=values.index)
    if not candidates.empty:
        result.loc[candidates.index] = _iban_checksums_ok(candidates)
    return result


def _iban_checksums_ok(accounts: pd.Series) -> np.ndarray:
    """Sprawdza mod 97 równolegle dla kont; pętla przechodzi po pozycjach, nie po kontach."""
    # NRB to polski IBAN bez prefiksu kraju. Po przeniesieniu czterech pierwszych
    # znaków na koniec cyfry zajmują jedną pozycję, a litery dwie (A=10 ... Z=35).
    is_nrb = accounts.str.slice(0, 1).str.isdigit()
    normalized = accounts.where(~is_nrb, "PL" + accounts)
    rearranged = normalized.str.slice(4) + normalized.str.slice(0, 4)
    width = int(rearranged.str.len().max())
    padded = rearranged.str.pad(width, side="right", fillchar="\0")
    chars = np.frombuffer("".join(padded).encode("ascii"), dtype=np.uint8).reshape(-1, width)
    remainder = np.zeros(len(accounts), dtype=np.int64)
    for column in chars.T:
        digit = (column >= ord("0")) & (column <= ord("9"))
        letter = (column >= ord("A")) & (column <= ord("Z"))
        remainder = np.where(
            digit,
            (remainder * 10 + column.astype(np.int64) - ord("0")) % 97,
            np.where(
                letter,
                (remainder * 100 + column.astype(np.int64) - ord("A") + 10) % 97,
                remainder,
            ),
        )
    return remainder == 1


# Kolejność rozstrzyga remis przy tej samej pewności (od najbardziej specyficznego).
_VALUE_DETECTORS: tuple[tuple[str, Callable[..., pd.Series]], ...] = (
    (TYPE_PESEL, _pesel_matches),
    (TYPE_NIP, _nip_matches),
    (TYPE_BANK_ACCOUNT, _account_matches),
    (TYPE_EMAIL, _email_matches),
    (TYPE_PHONE, _phone_matches),
)
_TYPES_WITH_DETECTOR = frozenset(kind for kind, _ in _VALUE_DETECTORS)
_NUMERIC_TYPES = frozenset({TYPE_PESEL, TYPE_NIP, TYPE_PHONE, TYPE_BANK_ACCOUNT})


# --- słowniki nazw ----------------------------------------------------------------------

@dataclass(frozen=True)
class _NameEntry:
    category: str
    tokens: tuple[str, ...]
    last_is_prefix: bool
    whole_name: bool = False  # wpis "=ip": pasuje tylko kolumna o dokładnie tej nazwie


@dataclass(frozen=True)
class _Dictionaries:
    sensitive: tuple[_NameEntry, ...]
    pii: tuple[_NameEntry, ...]
    ignore: tuple[_NameEntry, ...] = ()


_UPPER = "A-ZĄĆĘŁŃÓŚŹŻ"
_LOWER = "a-ząćęłńóśźż"
# "peselOjca" -> "pesel_Ojca" oraz skrót przed kolejnym słowem: "PESELOjca" -> "PESEL_Ojca".
_CAMEL_BOUNDARY = re.compile(
    rf"(?<=[{_LOWER}0-9])(?=[{_UPPER}])|(?<=[{_UPPER}])(?=[{_UPPER}][{_LOWER}])"
)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_POLISH_L = str.maketrans({"ł": "l", "Ł": "L"})  # NFKD nie rozkłada litery ł


def name_tokens(name: str) -> tuple[str, ...]:
    """Dzieli nazwę na słowa: małe litery, bez polskich znaków, bez separatorów."""
    text = _CAMEL_BOUNDARY.sub("_", name).translate(_POLISH_L).lower()
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return tuple(token for token in _NON_ALNUM.split(text) if token)


def _entry(category: str, raw: str) -> _NameEntry:
    whole_name = raw.startswith("=")
    last_is_prefix = raw.endswith("*")
    if whole_name and last_is_prefix:
        raise ValueError(f"Wpis {raw!r} nie może łączyć '=' i '*' (kategoria {category!r}).")
    tokens = name_tokens(raw.lstrip("=").rstrip("*"))
    if not tokens:
        raise ValueError(f"Pusty wpis słownika klasyfikacji w kategorii {category!r}.")
    return _NameEntry(
        category=category, tokens=tokens, last_is_prefix=last_is_prefix, whole_name=whole_name
    )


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
    ignore = data.get("ignore", [])
    if not isinstance(ignore, list):
        raise ValueError("Sekcja 'ignore' słownika klasyfikacji musi być listą.")
    groups["ignore"] = tuple(_entry("ignore", raw) for raw in ignore)
    return _Dictionaries(**groups)


def _entry_matches(tokens: tuple[str, ...], entry: _NameEntry) -> bool:
    if entry.whole_name:
        return tokens == entry.tokens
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

def classify_column(
    name: str, present_values: pd.Series, *, dtype: str | None = None
) -> ColumnClassification:
    """Klasyfikuje kolumnę na podstawie nazwy, niepustych wartości (typ ``str``) i typu kolumny.

    ``present_values`` nie może zawierać braków (puste, NULL itp. odfiltrowuje profilowanie).
    ``dtype`` to typ logiczny z profilowania (``DatasetColumn.dtype``), jeśli jest znany.
    """
    dictionaries = load_dictionaries()
    tokens = name_tokens(name)

    sensitive_category = _match_name(tokens, dictionaries.sensitive)
    if sensitive_category:
        return ColumnClassification(CLASSIFICATION_SENSITIVE, sensitive_category)

    pii_category = "" if _match_name(tokens, dictionaries.ignore) else _match_name(
        tokens, dictionaries.pii
    )
    ratios = _detector_ratios(
        present_values.str.strip(), name_suggests_phone=pii_category == TYPE_PHONE
    )

    detected = [(ratio, -order, kind) for order, (kind, ratio) in enumerate(ratios.items())]
    best_ratio, _, best_kind = max(detected, default=(0.0, 0, ""))
    if best_ratio >= MATCH_THRESHOLD:
        return ColumnClassification(CLASSIFICATION_PII, best_kind, _rounded(best_ratio))

    if pii_category and not _values_contradict_name(pii_category, present_values, dtype):
        # Nazwa wskazuje dane osobowe; jeśli typ ma detektor, pokazujemy, ile wartości pasuje.
        return ColumnClassification(
            CLASSIFICATION_PII, pii_category, _rounded(ratios.get(pii_category))
        )

    return ColumnClassification(CLASSIFICATION_INTERNAL)


def _values_contradict_name(category: str, values: pd.Series, dtype: str | None) -> bool:
    """Czy wartości są wyraźnie innego rodzaju niż typ wskazany nazwą.

    Przeczy tylko flaga (``email_verified``: true/false) albo, dla typów numerycznych, same
    krótkie liczby (``liczba_telefonow``: 0, 1, 2). Wartości, które jedynie nie pasują do
    wzorca (``+44 20 7946 0958``, ``DE123456789``, ``j***@example.com``), nie przeczą:
    kolumna zostaje PII po nazwie, żeby nie ominąć etapu IOD. Pusta kolumna niczemu nie przeczy.
    """
    if values.empty:
        return False
    text = values.str.strip()
    if dtype == DTYPE_BOOLEAN or text.str.lower().isin(FLAG_TOKENS).all():
        return True
    if category in _NUMERIC_TYPES:
        return bool(text.str.fullmatch(rf"[0-9]{{1,{SHORT_NUMBER_MAX_DIGITS}}}").all())
    return False


def _rounded(ratio: float | None) -> float | None:
    return None if ratio is None else round(ratio, CONFIDENCE_DECIMALS)


def _detector_ratios(values: pd.Series, *, name_suggests_phone: bool) -> dict[str, float]:
    if values.empty:
        return {}
    lengths = values.str.len()
    has_at = values.str.contains("@", regex=False)
    # Warunki konieczne, więc odrzucenie wartości nie może ukryć poprawnego dopasowania.
    possible = {
        TYPE_PESEL: lengths.eq(11),
        TYPE_NIP: lengths.between(10, 17),
        TYPE_BANK_ACCOUNT: lengths.ge(15) & ~has_at,
        TYPE_EMAIL: has_at,
        # Najdłuższy format telefonu ma mniej niż 32 znaki; zapas chroni nowe formaty.
        TYPE_PHONE: lengths.between(9, 32),
    }
    ratios = {}
    for kind, detector in _VALUE_DETECTORS:
        candidates = values[possible[kind]]
        if candidates.empty:
            ratios[kind] = 0.0
            continue
        if kind == TYPE_PHONE:
            matches = detector(candidates, name_suggests_phone=name_suggests_phone)
        else:
            matches = detector(candidates)
        ratios[kind] = float(matches.sum() / len(values))
    return ratios
