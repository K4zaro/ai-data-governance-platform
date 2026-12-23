from __future__ import annotations

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from apps.accounts.roles import Role

from .models import DatasetAssignment, DatasetColumn
from .validation import ALLOWED_EXTENSION, validate_dataset_csv

MAX_TAGS = 20
MAX_TAG_LENGTH = 50


class _CsvFileForm(forms.Form):
    """Pole z plikiem CSV i jego walidacja (IAP-47); wspólne dla rejestracji i nowej wersji."""

    file = forms.FileField(
        label="Plik CSV",
        allow_empty_file=True,  # pusty plik odrzuca validate_dataset_csv, z naszym komunikatem
        help_text="Plik .csv w kodowaniu UTF-8, z nagłówkiem; separator: przecinek lub średnik.",
        widget=forms.ClearableFileInput(
            attrs={"class": "form-control", "accept": ALLOWED_EXTENSION}
        ),
    )

    def clean_file(self):
        uploaded_file = self.cleaned_data["file"]
        validate_dataset_csv(uploaded_file)  # rzuca ValidationError z komunikatem po polsku
        return uploaded_file


class ColumnClassificationForm(forms.Form):
    """Wybór klasyfikacji kolumny przez Stewarda (IAP-83)."""

    classification = forms.ChoiceField(
        label="Klasyfikacja",
        choices=DatasetColumn.Classification.choices,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )


class EvaluationSettingsForm(forms.Form):
    """SLA odświeżania i klucz unikalności zbioru (IAP-88).

    Kolumny klucza wybiera się z najnowszej przetworzonej wersji. Bez takiej wersji
    formularz ma tylko SLA, a zapisany klucz zostaje bez zmian.
    """

    refresh_sla_days = forms.IntegerField(
        label="SLA odświeżania (dni)",
        required=False,
        min_value=1,
        max_value=3650,
        help_text="Po ilu dniach od wgrania wersji dane przestają być aktualne (1–3650). "
        "Puste pole: aktualność nie jest oceniana.",
        widget=forms.NumberInput(attrs={"class": "form-control", "style": "max-width: 12rem"}),
    )
    key_columns = forms.MultipleChoiceField(
        label="Kolumny klucza",
        required=False,
        help_text="Kolumny, których wartości razem identyfikują wiersz. "
        "Bez zaznaczenia kluczem jest cały wiersz.",
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        error_messages={"invalid_choice": "Kolumna %(value)s nie istnieje w najnowszej wersji zbioru."},
    )

    def __init__(self, *args, columns: list[str] | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.columns = columns or []
        if columns:
            self.fields["key_columns"].choices = [(name, name) for name in columns]
        else:
            del self.fields["key_columns"]

    def clean_key_columns(self):
        # Kolejność jak w pliku, bez powtórzeń.
        chosen = set(self.cleaned_data["key_columns"])
        return [name for name in self.columns if name in chosen]


class NewVersionForm(_CsvFileForm):
    """Formularz wgrania nowej wersji istniejącego zbioru (IAP-50)."""


class DatasetUploadForm(_CsvFileForm):
    """Formularz rejestracji zbioru danych (IAP-46)."""

    field_order = ["name", "description", "tags", "file"]

    name = forms.CharField(
        label="Nazwa zbioru",
        max_length=255,
        widget=forms.TextInput(attrs={"class": "form-control", "autofocus": True}),
    )
    description = forms.CharField(
        label="Opis",
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3}),
    )
    tags = forms.CharField(
        label="Tagi",
        required=False,
        max_length=1000,
        help_text="Opcjonalnie, oddzielone przecinkami (np. kredyty, 2026).",
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )

    def clean_tags(self) -> list[str]:
        tags: list[str] = []
        for raw in self.cleaned_data["tags"].split(","):
            tag = raw.strip().lower()  # „Kredyty” i „kredyty” to ten sam tag
            if tag and tag not in tags:
                tags.append(tag)
        if len(tags) > MAX_TAGS:
            raise ValidationError(f"Podaj najwyżej {MAX_TAGS} tagów.")
        if any(len(tag) > MAX_TAG_LENGTH for tag in tags):
            raise ValidationError(f"Pojedynczy tag może mieć najwyżej {MAX_TAG_LENGTH} znaków.")
        return tags



class AssignmentForm(forms.Form):
    user = forms.ModelChoiceField(
        label="Osoba",
        queryset=get_user_model().objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    role = forms.ChoiceField(
        label="Rola przy zbiorze",
        choices=DatasetAssignment.Role.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Tylko aktywne konta z rolą Właściciela lub Stewarda; dopasowanie roli
        # do grupy sprawdza serwis assign_user.
        self.fields["user"].queryset = (
            get_user_model()
            .objects.filter(
                is_active=True,
                groups__name__in=[Role.DATA_OWNER.value, Role.DATA_STEWARD.value],
            )
            .distinct()
            .order_by("username")
        )
        self.fields["user"].label_from_instance = lambda u: u.username
