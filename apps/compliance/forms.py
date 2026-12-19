"""Formularz Django dla czterech wymaganych bloków IAP-130 (IAP-132)."""

from django import forms

from .questionnaire import (
    HIGH_RISK_CHOICES,
    IAP130_URL,
    PRODUCT_CHOICES,
    PROHIBITED_CHOICES,
    TRANSPARENCY_CHOICES,
)
from .risk import RiskAnswersError, classify_risk


class RiskQuestionnaireForm(forms.Form):
    iap130_url = IAP130_URL

    prohibited_practices = forms.MultipleChoiceField(
        label=(
            "Czy planowane zastosowanie systemu AI spełnia którąkolwiek z poniższych "
            "przesłanek praktyki zakazanej?"
        ),
        choices=PROHIBITED_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        help_text="Zaznacz wszystkie pasujące odpowiedzi albo „Żadna z powyższych”. Uwzględnij warunki i wyjątki z art. 5.",
        error_messages={"required": "Wybierz przynajmniej jedną odpowiedź."},
    )
    regulated_safety_product = forms.ChoiceField(
        label=(
            "Czy system AI jest produktem objętym aktem z załącznika I albo jego "
            "elementem bezpieczeństwa, a właściwy akt wymaga oceny zgodności przez "
            "stronę trzecią przed wprowadzeniem do obrotu lub oddaniem do użytku?"
        ),
        choices=PRODUCT_CHOICES,
        widget=forms.RadioSelect,
        help_text="Warunki są łączne. Uwzględnij art. 6 ust. 1–1c; lista aktów z załącznika I służy wyłącznie jako pomoc.",
        error_messages={"required": "Wybierz Tak albo Nie."},
    )
    high_risk_uses = forms.MultipleChoiceField(
        label="Czy zamierzone zastosowanie systemu AI odpowiada którejkolwiek pozycji załącznika III?",
        choices=HIGH_RISK_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        help_text="Zaznacz wszystkie pasujące odpowiedzi albo „Żadne z powyższych”. Uwzględnij warunki i wyłączenia opisane przy pozycjach załącznika III.",
        error_messages={"required": "Wybierz przynajmniej jedną odpowiedź."},
    )
    transparency_uses = forms.MultipleChoiceField(
        label="Czy po uwzględnieniu warunków i wyjątków występuje sytuacja wymagająca przejrzystości?",
        choices=TRANSPARENCY_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        help_text="Zaznacz wszystkie pasujące odpowiedzi albo „Żadna z powyższych”. Oceniaj obowiązek z art. 50 po uwzględnieniu jego wyjątków.",
        error_messages={"required": "Wybierz przynajmniej jedną odpowiedź."},
    )

    answer_fields = (
        "prohibited_practices",
        "regulated_safety_product",
        "high_risk_uses",
        "transparency_uses",
    )

    def clean(self):
        cleaned_data = super().clean()
        if self.errors:
            return cleaned_data

        answers = {name: cleaned_data[name] for name in self.answer_fields}
        try:
            self.risk_level = classify_risk(answers)
        except RiskAnswersError as exc:
            field, separator, message = str(exc).partition(": ")
            self.add_error(field if separator and field in self.fields else None, message if separator else str(exc))
        return cleaned_data

    def get_answers(self):
        """Zwróć zwalidowane odpowiedzi do zapisania na etapie wniosku."""
        if not self.is_valid():
            raise ValueError("Nie można pobrać odpowiedzi z niepoprawnego formularza.")
        return {name: self.cleaned_data[name] for name in self.answer_fields}
