"""Klasyfikacja ryzyka dla kwestionariusza IAP-16 (IAP-131), niezależna od bazy.

Identyfikatory odpowiedzi pochodzą z projektu IAP-130 w Confluence. Treść
przesłanek i przypisanie klas wymagają ponownego sprawdzenia po przeglądzie zespołu.
"""

from collections.abc import Mapping

from .questionnaire import HIGH_RISK_CHOICES, PROHIBITED_CHOICES, TRANSPARENCY_CHOICES


class RiskAnswersError(ValueError):
    """Brakujące, sprzeczne albo nieznane odpowiedzi w kwestionariuszu."""


PROHIBITED_ANSWERS = frozenset(value for value, _ in PROHIBITED_CHOICES) - {
    "prohibited_none"
}
HIGH_RISK_ANSWERS = frozenset(value for value, _ in HIGH_RISK_CHOICES) - {
    "high_use_none"
}
TRANSPARENCY_ANSWERS = frozenset(value for value, _ in TRANSPARENCY_CHOICES) - {
    "transparency_none"
}


def _validate_choices(value, *, field, allowed, none_answer):
    if not isinstance(value, (list, tuple, set, frozenset)) or not value:
        raise RiskAnswersError(f"{field}: wybierz co najmniej jedną odpowiedź")
    if any(not isinstance(item, str) for item in value):
        raise RiskAnswersError(f"{field}: odpowiedzi muszą być identyfikatorami")
    if len(value) != len(set(value)):
        raise RiskAnswersError(f"{field}: powtórzona odpowiedź")

    selected = frozenset(value)
    unknown = selected - allowed - {none_answer}
    if unknown:
        raise RiskAnswersError(f"{field}: nieznana odpowiedź: {', '.join(sorted(unknown))}")
    if none_answer in selected and len(selected) != 1:
        raise RiskAnswersError(f"{field}: 'żadna' wyklucza pozostałe odpowiedzi")
    return selected


def classify_risk(answers: Mapping[str, object]) -> str:
    """Zwróć UNACCEPTABLE, HIGH, LIMITED albo MINIMAL dla pełnych odpowiedzi.

    ``answers`` zawiera cztery wymagane klucze: ``prohibited_practices``,
    ``regulated_safety_product``, ``high_risk_uses`` oraz
    ``transparency_uses``. Trzy bloki wielokrotnego wyboru zawierają listy
    identyfikatorów; blok produktu zawiera jeden z dwóch identyfikatorów.
    Wszystkie bloki są walidowane przed ustaleniem klasy, także gdy wskazano
    praktykę zakazaną.
    """
    if not isinstance(answers, Mapping):
        raise RiskAnswersError("odpowiedzi muszą być mapą czterech bloków")

    expected = {
        "prohibited_practices",
        "regulated_safety_product",
        "high_risk_uses",
        "transparency_uses",
    }
    missing = expected - answers.keys()
    extra = answers.keys() - expected
    if missing or extra:
        raise RiskAnswersError("brakujące lub nieznane bloki kwestionariusza")

    prohibited = _validate_choices(
        answers["prohibited_practices"],
        field="prohibited_practices",
        allowed=PROHIBITED_ANSWERS,
        none_answer="prohibited_none",
    )
    product = answers["regulated_safety_product"]
    if not isinstance(product, str) or product not in {
        "regulated_safety_product_yes",
        "regulated_safety_product_no",
    }:
        raise RiskAnswersError("regulated_safety_product: wybierz Tak albo Nie")
    high_risk = _validate_choices(
        answers["high_risk_uses"],
        field="high_risk_uses",
        allowed=HIGH_RISK_ANSWERS,
        none_answer="high_use_none",
    )
    transparency = _validate_choices(
        answers["transparency_uses"],
        field="transparency_uses",
        allowed=TRANSPARENCY_ANSWERS,
        none_answer="transparency_none",
    )

    if prohibited & PROHIBITED_ANSWERS:
        return "UNACCEPTABLE"
    if product == "regulated_safety_product_yes" or high_risk & HIGH_RISK_ANSWERS:
        return "HIGH"
    if transparency & TRANSPARENCY_ANSWERS:
        return "LIMITED"
    return "MINIMAL"
