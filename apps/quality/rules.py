"""Reguły jakości zbioru definiowane przez Stewarda (IAP-14 / FR-2.2).

Regułę dodaje i usuwa Administrator albo Steward przypisany do zbioru (jak IAP-83, IAP-88).
Listę reguł widzi każdy zalogowany użytkownik, który widzi kartę zbioru. Zbiór
zarchiwizowany nie przyjmuje nowych reguł; istniejące można usuwać. Edycji nie ma:
regułę usuwa się i dodaje nową.

Kolumny wybiera się z najnowszej przetworzonej wersji. Reguła zapisuje nazwy kolumn, bo
dotyczy zbioru, a nie jednej wersji; wykonuje ją ocena jakości (IAP-90).

Format ``params`` (kontrakt z IAP-90):

- RANGE (poprawność), 1 kolumna liczbowa: ``{"min": 0, "max": 120}``; jedno może być ``None``,
- REGEX (poprawność), 1 kolumna: ``{"pattern": "^\\d{2}-\\d{3}$"}``; pasować ma cała wartość,
- ALLOWED_VALUES (poprawność), 1 kolumna: ``{"values": ["K", "M"], "ignore_case": false}``,
- CROSS_COLUMN (spójność), 2 różne kolumny [lewa, prawa]:
  ``{"operator": ">=", "compare_as": "date"}``; operator: < <= = != >= >,
  compare_as: number, date, text.
"""
from __future__ import annotations

from django.db import transaction

from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event
from apps.catalog.assignments import CatalogRuleError, is_steward_or_admin
from apps.catalog.evaluation_settings import available_key_columns, latest_processed_version
from apps.catalog.models import Dataset, DatasetVersion

from .audit import rule_audit_state
from .models import QualityRule

ARCHIVED_RULES_MESSAGE = "Zbiór jest zarchiwizowany, więc nie przyjmuje nowych reguł jakości."

DIMENSION_BY_KIND = {
    QualityRule.Kind.RANGE: QualityRule.Dimension.ACCURACY,
    QualityRule.Kind.REGEX: QualityRule.Dimension.ACCURACY,
    QualityRule.Kind.ALLOWED_VALUES: QualityRule.Dimension.ACCURACY,
    QualityRule.Kind.CROSS_COLUMN: QualityRule.Dimension.CONSISTENCY,
}

OPERATOR_LABELS = {
    "<": "<",
    "<=": "≤",
    "=": "=",
    "!=": "≠",
    ">=": "≥",
    ">": ">",
}

COMPARE_AS_LABELS = {
    "number": "jako liczby",
    "date": "jako daty",
    "text": "jako tekst",
}


def can_manage_rules(user, dataset: Dataset) -> bool:
    """Reguły dodaje i usuwa Administrator albo Steward przypisany do tego zbioru."""
    return is_steward_or_admin(user, dataset)


def accepts_new_rules(dataset: Dataset) -> bool:
    """Zbiór ARCHIVED nie przyjmuje nowych reguł (usuwać istniejące można)."""
    return dataset.status != Dataset.Status.ARCHIVED


def rules_version(dataset: Dataset) -> DatasetVersion | None:
    """Wersja, z której pochodzą kolumny do wyboru: najnowsza przetworzona (jak IAP-88)."""
    return latest_processed_version(dataset)


def available_columns(version: DatasetVersion | None) -> list[str]:
    """Nazwy kolumn wersji w kolejności z pliku."""
    return available_key_columns(version)


def describe_params(rule: QualityRule) -> str:
    """Parametry reguły w czytelnej postaci do listy reguł."""
    params = rule.params or {}
    if rule.kind == QualityRule.Kind.RANGE:
        low, high = params.get("min"), params.get("max")
        if low is not None and high is not None:
            return f"od {low} do {high}"
        if low is not None:
            return f"co najmniej {low}"
        return f"co najwyżej {high}"
    if rule.kind == QualityRule.Kind.REGEX:
        return f"wzorzec {params.get('pattern', '')}"
    if rule.kind == QualityRule.Kind.ALLOWED_VALUES:
        values = ", ".join(str(value) for value in params.get("values", []))
        suffix = " (bez rozróżniania wielkości liter)" if params.get("ignore_case") else ""
        return f"jedna z: {values}{suffix}"
    if rule.kind == QualityRule.Kind.CROSS_COLUMN:
        left, right = (list(rule.columns) + ["?", "?"])[:2]
        operator = OPERATOR_LABELS.get(params.get("operator"), params.get("operator", "?"))
        compare_as = COMPARE_AS_LABELS.get(params.get("compare_as"), "")
        return f"{left} {operator} {right} {compare_as}".strip()
    return ""


def create_rule(dataset: Dataset, *, kind: str, columns: list[str], params: dict, by, request=None):
    """Zapisuje regułę i wpis w audit logu. Wymiar wynika z rodzaju reguły.

    Parametry muszą być już sprawdzone przez formularz reguły (IAP-108, IAP-109).
    """
    with transaction.atomic():
        # Blokada wiersza zbioru: archiwizacja nie przejdzie w trakcie dodawania reguły.
        dataset = Dataset.objects.select_for_update().get(pk=dataset.pk)
        if not accepts_new_rules(dataset):
            raise CatalogRuleError(ARCHIVED_RULES_MESSAGE)
        rule = QualityRule.objects.create(
            dataset=dataset,
            dimension=DIMENSION_BY_KIND[kind],
            kind=kind,
            columns=list(columns),
            params=dict(params),
            created_by=by,
        )
        log_audit_event(
            action=AuditAction.QUALITY_RULE_CREATED,
            object_type="quality_rule",
            object_id=rule.pk,
            actor=by,
            request=request,
            after=rule_audit_state(rule),
        )
    return rule


def delete_rule(rule: QualityRule, *, by, request=None) -> None:
    """Usuwa regułę i zapisuje wpis w audit logu (stan przed usunięciem)."""
    with transaction.atomic():
        rule = QualityRule.objects.select_for_update().get(pk=rule.pk)
        before = rule_audit_state(rule)
        rule_id = rule.pk
        rule.delete()
        log_audit_event(
            action=AuditAction.QUALITY_RULE_DELETED,
            object_type="quality_rule",
            object_id=rule_id,
            actor=by,
            request=request,
            before=before,
        )
