"""Formularze wniosku o dostęp: złożenie (IAP-18), poprawa po zwrocie (IAP-140)
i decyzja recenzenta (IAP-139).

Kwestionariusz ryzyka jest osobnym formularzem (IAP-16).
"""

from django import forms

from .models import AccessRequest, ApprovalDecision
from .services import AccessRequestError, ensure_future_date, requestable_versions


class VersionChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.dataset.name} – wersja {obj.version_no}"


class AccessRequestDetailsForm(forms.Form):
    """Projekt, cel i okres ważności: wspólne dla złożenia i poprawy wniosku (IAP-140)."""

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

    def clean_valid_until(self):
        value = self.cleaned_data["valid_until"]
        try:
            ensure_future_date(value)
        except AccessRequestError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return value


class AccessRequestForm(AccessRequestDetailsForm):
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

    field_order = ["dataset_version", "ai_project_name", "purpose", "valid_until"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["dataset_version"].queryset = requestable_versions().order_by(
            "dataset__name", "-version_no"
        )


class ResubmitForm(AccessRequestDetailsForm):
    """Poprawa zwróconego wniosku: wersja zbioru zostaje ta sama (IAP-140)."""

    @classmethod
    def for_request(cls, access_request, data=None):
        initial = {
            "ai_project_name": access_request.ai_project_name,
            "purpose": access_request.purpose,
            "valid_until": access_request.valid_until,
        }
        return cls(data, initial=initial)


class DecisionForm(forms.Form):
    """Decyzja recenzenta na bieżącym etapie wniosku (IAP-139)."""

    decision = forms.ChoiceField(
        label="Decyzja",
        choices=ApprovalDecision.Decision.choices,
        widget=forms.RadioSelect,
        error_messages={
            "required": "Wybierz decyzję.",
            "invalid_choice": "Wybierz jedną z dostępnych decyzji.",
        },
    )
    justification = forms.CharField(
        label="Uzasadnienie",
        max_length=2000,
        help_text="Wymagane przy każdej decyzji. Widoczne w historii decyzji wniosku.",
        error_messages={
            "required": "Podaj uzasadnienie decyzji.",
            "max_length": "Uzasadnienie może mieć najwyżej %(limit_value)d znaków.",
        },
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3}),
    )
    # Stan widziany przez recenzenta; serwis odrzuca decyzję, jeśli wniosek zmienił stan.
    expected_state = forms.ChoiceField(
        choices=AccessRequest.State.choices, widget=forms.HiddenInput
    )

    @classmethod
    def for_request(cls, access_request, data=None):
        return cls(data, initial={"expected_state": access_request.state})
