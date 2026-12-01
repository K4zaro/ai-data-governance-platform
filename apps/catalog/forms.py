from __future__ import annotations

from django import forms
from django.core.exceptions import ValidationError

from .validation import ALLOWED_EXTENSION, validate_dataset_csv

MAX_TAGS = 20
MAX_TAG_LENGTH = 50


class DatasetUploadForm(forms.Form):
    """Formularz rejestracji zbioru danych (IAP-46)."""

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
    file = forms.FileField(
        label="Plik CSV",
        allow_empty_file=True,  # pusty plik odrzuca validate_dataset_csv, z naszym komunikatem
        help_text="Plik .csv w kodowaniu UTF-8, z nagłówkiem; separator: przecinek lub średnik.",
        widget=forms.ClearableFileInput(
            attrs={"class": "form-control", "accept": ALLOWED_EXTENSION}
        ),
    )

    def clean_tags(self) -> list[str]:
        tags: list[str] = []
        for raw in self.cleaned_data["tags"].split(","):
            tag = raw.strip()
            if tag and tag not in tags:
                tags.append(tag)
        if len(tags) > MAX_TAGS:
            raise ValidationError(f"Podaj najwyżej {MAX_TAGS} tagów.")
        if any(len(tag) > MAX_TAG_LENGTH for tag in tags):
            raise ValidationError(f"Pojedynczy tag może mieć najwyżej {MAX_TAG_LENGTH} znaków.")
        return tags

    def clean_file(self):
        uploaded_file = self.cleaned_data["file"]
        validate_dataset_csv(uploaded_file)  # rzuca ValidationError z komunikatem po polsku
        return uploaded_file
