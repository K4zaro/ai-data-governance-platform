"""Formularze reguł jakości (IAP-14 / FR-2.2). Komunikaty błędów po polsku.

Każdy formularz dostaje kolumny najnowszej przetworzonej wersji jako pary (nazwa, typ)
i po walidacji zwraca ``rule_columns()`` oraz ``rule_params()`` w formacie opisanym
w ``apps/quality/rules.py``.
"""
from __future__ import annotations

import re
from decimal import Decimal

from django import forms

from apps.catalog.profiling import DTYPE_DATETIME, DTYPE_FLOAT, DTYPE_INTEGER, DTYPE_LABELS

from .models import QualityRule

NUMERIC_DTYPES = frozenset({DTYPE_INTEGER, DTYPE_FLOAT})
MAX_PATTERN_LENGTH = 200
MAX_ALLOWED_VALUES = 100
MAX_ALLOWED_VALUE_LENGTH = 200

# Granice zakresu: najwyżej 18 cyfr, w tym 6 po przecinku (12 przed). Bez limitu formularz
# przyjąłby np. 1e999, a float() przy wykonywaniu reguły (IAP-90) rzuca wtedy OverflowError.
RANGE_MAX_DIGITS = 18
RANGE_DECIMAL_PLACES = 6

COLUMN_ERRORS = {
    "required": "Wybierz kolumnę.",
    "invalid_choice": "Kolumny %(value)s nie ma w najnowszej przetworzonej wersji zbioru.",
}


def _number(value: Decimal | None) -> int | float | None:
    """Liczba do JSON: całkowita bez „.0”, pozostałe jako float."""
    if value is None:
        return None
    return int(value) if value == value.to_integral_value() else float(value)


def _column_field(label="Kolumna"):
    return forms.ChoiceField(
        label=label,
        error_messages=COLUMN_ERRORS,
        widget=forms.Select(attrs={"class": "form-select"}),
    )


class RuleForm(forms.Form):
    """Wspólna część formularzy reguł: jedna kolumna z najnowszej przetworzonej wersji."""

    kind: str = ""
    allowed_dtypes: frozenset[str] | None = None  # None = każda kolumna

    column = _column_field()

    def __init__(self, *args, columns: list[tuple[str, str]], **kwargs):
        super().__init__(*args, **kwargs)
        self.dtypes = dict(columns)
        self.fields["column"].choices = self.column_choices(columns)

    def column_choices(self, columns):
        allowed = [
            (name, f"{name} ({DTYPE_LABELS.get(dtype, dtype)})")
            for name, dtype in columns
            if self.allowed_dtypes is None or dtype in self.allowed_dtypes
        ]
        return [("", "— wybierz kolumnę —"), *allowed]

    @property
    def has_columns(self) -> bool:
        return len(self.fields["column"].choices) > 1

    def rule_columns(self) -> list[str]:
        return [self.cleaned_data["column"]]

    def rule_params(self) -> dict:
        raise NotImplementedError


def _bound_field(label: str, help_text: str):
    return forms.DecimalField(
        label=label,
        required=False,
        localize=True,
        max_digits=RANGE_MAX_DIGITS,
        decimal_places=RANGE_DECIMAL_PLACES,
        help_text=help_text,
        error_messages={
            "invalid": f"{label} musi być liczbą.",
            "max_digits": f"{label} może mieć najwyżej {RANGE_MAX_DIGITS} cyfr.",
            "max_decimal_places": f"{label} może mieć najwyżej {RANGE_DECIMAL_PLACES} cyfr "
            "po przecinku.",
            "max_whole_digits": f"{label} może mieć najwyżej "
            f"{RANGE_MAX_DIGITS - RANGE_DECIMAL_PLACES} cyfr przed przecinkiem.",
        },
        widget=forms.TextInput(attrs={"class": "form-control", "inputmode": "decimal"}),
    )


class RangeRuleForm(RuleForm):
    """Zakres wartości (poprawność). Tylko kolumny liczbowe; co najmniej jedna granica."""

    kind = QualityRule.Kind.RANGE
    allowed_dtypes = NUMERIC_DTYPES

    min_value = _bound_field(
        "Minimum", "Najmniejsza dozwolona wartość. Puste pole: bez dolnej granicy."
    )
    max_value = _bound_field(
        "Maksimum", "Największa dozwolona wartość. Puste pole: bez górnej granicy."
    )

    def clean(self):
        cleaned = super().clean()
        low, high = cleaned.get("min_value"), cleaned.get("max_value")
        if "min_value" in self.errors or "max_value" in self.errors:
            return cleaned
        if low is None and high is None:
            raise forms.ValidationError("Podaj minimum, maksimum albo obie granice.")
        if low is not None and high is not None and low > high:
            raise forms.ValidationError("Minimum nie może być większe od maksimum.")
        return cleaned

    def rule_params(self) -> dict:
        return {
            "min": _number(self.cleaned_data["min_value"]),
            "max": _number(self.cleaned_data["max_value"]),
        }


class RegexRuleForm(RuleForm):
    """Format (wyrażenie regularne, poprawność). Pasować musi cała wartość."""

    kind = QualityRule.Kind.REGEX

    pattern = forms.CharField(
        label="Wzorzec (wyrażenie regularne)",
        max_length=MAX_PATTERN_LENGTH,
        strip=False,
        help_text="Cała wartość musi pasować do wzorca, np. ^\\d{2}-\\d{3}$ dla kodu pocztowego. "
        "Bez rozróżniania wielkości liter: dodaj (?i) na początku.",
        error_messages={
            "required": "Podaj wzorzec.",
            "max_length": f"Wzorzec może mieć najwyżej {MAX_PATTERN_LENGTH} znaków.",
        },
        widget=forms.TextInput(attrs={"class": "form-control font-monospace"}),
    )

    def clean_pattern(self):
        pattern = self.cleaned_data["pattern"]
        if not pattern.strip():
            raise forms.ValidationError("Podaj wzorzec.")
        try:
            re.compile(pattern)
        except re.error as exc:
            position = f" (znak {exc.pos + 1})" if exc.pos is not None else ""
            raise forms.ValidationError(
                f"Wzorzec nie jest poprawnym wyrażeniem regularnym{position}."
            ) from None
        return pattern

    def rule_params(self) -> dict:
        return {"pattern": self.cleaned_data["pattern"]}


class AllowedValuesRuleForm(RuleForm):
    """Słownik dozwolonych wartości (poprawność). Jedna wartość na linię."""

    kind = QualityRule.Kind.ALLOWED_VALUES

    values = forms.CharField(
        label="Dozwolone wartości",
        help_text=f"Jedna wartość w linii, najwyżej {MAX_ALLOWED_VALUES}. "
        "Spacje na początku i końcu są pomijane.",
        error_messages={"required": "Podaj co najmniej jedną dozwoloną wartość."},
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 6}),
    )
    ignore_case = forms.BooleanField(
        label="Ignoruj wielkość liter",
        required=False,
        help_text="Zaznaczone: „Kraków” i „KRAKÓW” to ta sama wartość. "
        "Odznaczone: wielkość liter ma znaczenie (np. kody krajów PL).",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def clean(self):
        cleaned = super().clean()
        if "values" in self.errors:
            return cleaned
        values = [line.strip() for line in cleaned.get("values", "").splitlines()]
        values = [value for value in values if value]
        if not values:
            self.add_error("values", "Podaj co najmniej jedną dozwoloną wartość.")
            return cleaned
        if len(values) > MAX_ALLOWED_VALUES:
            self.add_error("values", f"Podaj najwyżej {MAX_ALLOWED_VALUES} wartości.")
            return cleaned
        if any(len(value) > MAX_ALLOWED_VALUE_LENGTH for value in values):
            self.add_error(
                "values", f"Wartość może mieć najwyżej {MAX_ALLOWED_VALUE_LENGTH} znaków."
            )
            return cleaned
        key = str.casefold if cleaned.get("ignore_case") else (lambda value: value)
        seen, duplicates = set(), []
        for value in values:
            if key(value) in seen and value not in duplicates:
                duplicates.append(value)
            seen.add(key(value))
        if duplicates:
            self.add_error("values", f"Wartości powtarzają się: {', '.join(duplicates)}.")
            return cleaned
        cleaned["values_list"] = values
        return cleaned

    def rule_params(self) -> dict:
        return {
            "values": self.cleaned_data["values_list"],
            "ignore_case": self.cleaned_data["ignore_case"],
        }


OPERATOR_CHOICES = [
    ("<", "< mniejsza niż"),
    ("<=", "≤ mniejsza lub równa"),
    ("=", "= równa"),
    ("!=", "≠ różna od"),
    (">=", "≥ większa lub równa"),
    (">", "> większa niż"),
]

COMPARE_AS_CHOICES = [
    ("number", "jako liczby"),
    ("date", "jako daty"),
    ("text", "jako tekst"),
]

# Typy kolumn dopuszczalne dla sposobu porównania (tekst: każda kolumna).
COMPARE_AS_DTYPES = {
    "number": (NUMERIC_DTYPES, ("nie jest liczbowa", "nie są liczbowe")),
    "date": (frozenset({DTYPE_DATETIME}), ("nie zawiera dat", "nie zawierają dat")),
}


class CrossColumnRuleForm(RuleForm):
    """Relacja między kolumnami (spójność): lewa kolumna, operator, prawa kolumna.

    Np. data_do ≥ data_od jako daty. Kolumny muszą być różne, a ich typ musi pasować
    do sposobu porównania (liczby: kolumny liczbowe, daty: kolumny z datami).
    """

    kind = QualityRule.Kind.CROSS_COLUMN

    operator = forms.ChoiceField(
        label="Warunek",
        choices=OPERATOR_CHOICES,
        error_messages={"required": "Wybierz warunek.", "invalid_choice": "Wybierz warunek z listy."},
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    right_column = _column_field("Druga kolumna")
    compare_as = forms.ChoiceField(
        label="Porównaj",
        choices=COMPARE_AS_CHOICES,
        help_text="Liczby i daty porównuje się według wartości, tekst znak po znaku.",
        error_messages={
            "required": "Wybierz sposób porównania.",
            "invalid_choice": "Wybierz sposób porównania z listy.",
        },
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    field_order = ["column", "operator", "right_column", "compare_as"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["column"].label = "Pierwsza kolumna"
        self.fields["right_column"].choices = self.fields["column"].choices

    @property
    def has_columns(self) -> bool:
        return len(self.fields["column"].choices) > 2  # potrzebne dwie różne kolumny

    def clean(self):
        cleaned = super().clean()
        left, right = cleaned.get("column"), cleaned.get("right_column")
        if not left or not right:
            return cleaned
        if left == right:
            raise forms.ValidationError("Wybierz dwie różne kolumny.")
        compare_as = cleaned.get("compare_as")
        if compare_as in COMPARE_AS_DTYPES:
            dtypes, (singular, plural) = COMPARE_AS_DTYPES[compare_as]
            wrong = [name for name in (left, right) if self.dtypes.get(name) not in dtypes]
            if wrong:
                subject = f"Kolumna {wrong[0]} {singular}" if len(wrong) == 1 else (
                    f"Kolumny {', '.join(wrong)} {plural}"
                )
                raise forms.ValidationError(
                    f"{subject}. Wybierz inny sposób porównania albo inne kolumny."
                )
        return cleaned

    def rule_columns(self) -> list[str]:
        return [self.cleaned_data["column"], self.cleaned_data["right_column"]]

    def rule_params(self) -> dict:
        return {
            "operator": self.cleaned_data["operator"],
            "compare_as": self.cleaned_data["compare_as"],
        }


RULE_FORMS = {
    "zakres": RangeRuleForm,
    "format": RegexRuleForm,
    "slownik": AllowedValuesRuleForm,
    "relacja": CrossColumnRuleForm,
}
