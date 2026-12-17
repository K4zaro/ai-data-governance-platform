"""Stany do audit logu dla reguł, progów i ocen jakości (IAP-94).

Do audit logu trafiają tylko identyfikatory, rodzaje i liczby. Parametry reguł
(np. wartości słownika) i wyniki per kolumna nie są zapisywane: mogą zawierać
wartości z pliku (NFR-1, IAP-14).

Kolumny reguły trafiają jako identyfikatory kolumn najnowszej przetworzonej wersji, nie
nazwy (IAP-14, jak klucz w IAP-88). Nazwy pochodzą z nagłówka pliku i mogą wyglądać jak
dane osobowe (np. plik bez nagłówka), a log_audit_event odrzuca takie wartości.
"""

from apps.catalog.evaluation_settings import latest_processed_version

from .models import QualityAssessment, QualityRule, QualitySettings


def rule_audit_state(rule: QualityRule) -> dict:
    """Stan reguły bez nazw kolumn i parametrów. Kolumna spoza tej wersji ma id None."""
    version = latest_processed_version(rule.dataset)
    column_ids = dict(version.columns.values_list("name", "pk")) if version else {}
    return {
        "id": rule.pk,
        "dataset_id": str(rule.dataset_id),
        "dimension": rule.dimension,
        "kind": rule.kind,
        "columns_version_id": version.pk if version else None,
        "column_ids": [column_ids.get(name) for name in rule.columns],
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
