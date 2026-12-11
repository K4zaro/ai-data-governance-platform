"""Stany do audit logu dla reguł, progów i ocen jakości (IAP-94).

Do audit logu trafiają tylko identyfikatory, rodzaje i liczby. Parametry reguł
(np. wartości słownika) i wyniki per kolumna nie są zapisywane: mogą zawierać
wartości z pliku (NFR-1, IAP-14).
"""

from .models import QualityAssessment, QualityRule, QualitySettings


def rule_audit_state(rule: QualityRule) -> dict:
    return {
        "id": rule.pk,
        "dataset_id": str(rule.dataset_id),
        "dimension": rule.dimension,
        "kind": rule.kind,
        "columns": list(rule.columns),
    }


def settings_audit_state(settings: QualitySettings) -> dict:
    return {
        "weights": dict(settings.weights),
        "dimension_threshold": settings.dimension_threshold,
        "dqs_threshold": settings.dqs_threshold,
    }


def assessment_audit_state(assessment: QualityAssessment) -> dict:
    return {
        "id": assessment.pk,
        "version_id": assessment.version_id,
        "status": assessment.status,
    }
