"""Formularz wniosku o dostęp do wersji zbioru (IAP-18). Kwestionariusz ryzyka jest osobnym formularzem (IAP-16)."""

from django import forms

from .services import AccessRequestError, ensure_future_date, requestable_versions


class VersionChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.dataset.name} – wersja {obj.version_no}"


class AccessRequestForm(forms.Form):
    dataset_version = VersionChoiceField(
        queryset=requestable_versions().none(),
        label="Wersja zbioru",
        empty_label="Wybierz wersję",
        error_messages={
            "required": "Wybierz wersję zbioru.",
            "invalid_choice": "Ta wersja nie jest dostępna do wnioskowania.",
        },
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    ai_project_name = forms.CharField(
        label="Projekt AI",
        max_length=255,
        error_messages={"required": "Podaj nazwę projektu AI."},
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    purpose = forms.CharField(
        label="Cel wykorzystania danych",
        error_messages={"required": "Opisz cel wykorzystania danych."},
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 4}),
    )
    valid_until = forms.DateField(
        label="Ważność dostępu do",
        error_messages={
            "required": "Podaj datę końca ważności dostępu.",
            "invalid": "Podaj poprawną datę.",
        },
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}, format="%Y-%m-%d"),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["dataset_version"].queryset = requestable_versions().order_by(
            "dataset__name", "-version_no"
        )

    def clean_valid_until(self):
        value = self.cleaned_data["valid_until"]
        try:
            ensure_future_date(value)
        except AccessRequestError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return value
