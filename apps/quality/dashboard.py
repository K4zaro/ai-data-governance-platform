"""Dashboard jakości zbioru (IAP-15 / FR-2.3).

Pokazuje najnowszą ocenę wybranej wersji: pięć wymiarów, DQS i problemy per kolumna.
Wszystko pochodzi z ``QualityAssessment`` (wyniki i ``column_details``), który nie zawiera
wartości z pliku, więc dashboard też ich nie pokazuje.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.http import Http404

from apps.catalog.models import Dataset, DatasetVersion

from .models import QualityAssessment, QualitySettings

# Kolejność i nazwy jak na stronie „Reguły Wyliczania Jakości”.
DIMENSIONS = (
    ("completeness", "Kompletność"),
    ("uniqueness", "Unikalność"),
    ("accuracy", "Poprawność"),
    ("consistency", "Spójność"),
    ("timeliness", "Aktualność"),
)


@dataclass(frozen=True)
class DimensionCard:
    key: str
    label: str
    score: float | None
    below_threshold: bool
    reason: str  # dlaczego wymiar jest nieoceniony; pusty, gdy oceniony

    @property
    def assessed(self) -> bool:
        return self.score is not None


def selected_version(dataset: Dataset, requested: str | None) -> DatasetVersion | None:
    """Wersja z parametru ``wersja``; bez parametru najnowsza. Nieznana wersja: 404."""
    versions = dataset.versions.order_by("-version_no")
    if requested is None:
        return versions.first()
    try:
        version_no = int(requested)
    except ValueError:
        raise Http404("Nie ma takiej wersji zbioru.") from None
    version = versions.filter(version_no=version_no).first()
    if version is None:
        raise Http404("Nie ma takiej wersji zbioru.")
    return version


def latest_assessment(version: DatasetVersion | None) -> QualityAssessment | None:
    if version is None:
        return None
    return version.quality_assessments.order_by("-pk").first()


def _unassessed_reason(key: str, assessment: QualityAssessment) -> str:
    details = assessment.column_details or {}
    warning_codes = {warning.get("code") for warning in details.get("warnings", [])}
    if details.get("row_count") == 0:
        return "plik nie ma wierszy"
    if key == "uniqueness" and "KEY_COLUMNS_MISSING" in warning_codes:
        return "kolumn klucza nie ma w tej wersji"
    if key == "timeliness":
        return "zbiór nie ma ustawionego SLA odświeżania"
    if key in ("accuracy", "consistency"):
        # IAP-90: reguły pominięte (brak kolumny, błędne parametry, limit czasu) są w
        # column_details["rules"][wymiar]["skipped"], a szczegóły w ostrzeżeniach oceny.
        rules = details.get("rules", {}).get(key, {})
        noun = "poprawności" if key == "accuracy" else "spójności"
        if rules.get("skipped"):
            return f"wszystkie reguły {noun} zostały pominięte (szczegóły w sekcji Problemy)"
        return f"zbiór nie ma reguł {noun}"
    return "brak danych do oceny"


def dimension_cards(assessment: QualityAssessment, settings: QualitySettings) -> list[DimensionCard]:
    cards = []
    for key, label in DIMENSIONS:
        score = getattr(assessment, key)
        cards.append(
            DimensionCard(
                key=key,
                label=label,
                score=score,
                below_threshold=score is not None and score < settings.dimension_threshold,
                reason="" if score is not None else _unassessed_reason(key, assessment),
            )
        )
    return cards


@dataclass(frozen=True)
class ColumnProblem:
    name: str
    completeness: float | None
    missing: int
    violations: int | None  # None = żadna reguła tej kolumny nie została wykonana
    rule_skipped: bool = False  # kolumna ma regułę, ale ocena ją pominęła (IAP-90)

    @property
    def problem_count(self) -> int:
        return self.missing + (self.violations or 0)


def column_problems(assessment: QualityAssessment) -> tuple[list[ColumnProblem], int]:
    """Kolumny z brakami albo naruszeniami reguł (najwięcej problemów najpierw) i liczba
    kolumn bez problemów. Same liczby z ``column_details``, bez wartości z pliku."""
    details = assessment.column_details or {}
    columns = details.get("columns", {})
    skipped = {
        name
        for warning in details.get("warnings", [])
        if str(warning.get("code", "")).startswith("RULE_")
        for name in warning.get("columns", [])
    }
    problems = [
        ColumnProblem(
            name=name,
            completeness=info.get("completeness"),
            missing=int(info.get("missing") or 0),
            violations=info.get("violations"),
            rule_skipped=info.get("violations") is None and name in skipped,
        )
        for name, info in columns.items()
    ]
    with_problems = [p for p in problems if p.problem_count > 0]
    order = {name: index for index, name in enumerate(columns)}
    with_problems.sort(key=lambda p: (-p.problem_count, order[p.name]))
    return with_problems, len(problems) - len(with_problems)


def dataset_problems(assessment: QualityAssessment) -> dict:
    """Problemy całego zbioru: duplikaty klucza, wiek danych względem SLA, ostrzeżenia oceny."""
    details = assessment.column_details or {}
    uniqueness = details.get("uniqueness", {})
    timeliness = details.get("timeliness", {})
    sla_days, age_days = timeliness.get("sla_days"), timeliness.get("age_days")
    return {
        "row_count": details.get("row_count"),
        "duplicates": int(uniqueness.get("duplicates") or 0),
        "key_columns": uniqueness.get("key_columns") or [],
        "sla_days": sla_days,
        "age_days": age_days,
        "stale": sla_days is not None and age_days is not None and age_days > sla_days,
        "warnings": [w.get("message", "") for w in details.get("warnings", []) if w.get("message")],
    }


IN_PROGRESS = ("PENDING", "RUNNING")


def is_in_progress(version: DatasetVersion | None, assessment: QualityAssessment | None) -> bool:
    """Czy dashboard ma się odświeżać: trwa profilowanie wersji albo jej ocena."""
    if version is None:
        return False
    if version.processing_status in IN_PROGRESS:
        return True
    return assessment is not None and assessment.status in IN_PROGRESS


def state_fingerprint(version: DatasetVersion | None, assessment: QualityAssessment | None) -> str:
    """Odcisk stanu: odpytanie z tym samym odciskiem dostaje 204 i HTMX nic nie podmienia."""
    if version is None:
        return "-"
    parts = [str(version.pk), version.processing_status]
    if assessment is not None:
        parts += [str(assessment.pk), assessment.status]
    return ":".join(parts)


def dashboard_context(dataset: Dataset, requested_version: str | None) -> dict:
    version = selected_version(dataset, requested_version)
    assessment = latest_assessment(version)
    settings = QualitySettings.load()
    context = {
        "dataset": dataset,
        "versions": list(dataset.versions.order_by("-version_no")),
        "selected": version,
        "assessment": assessment,
        "settings": settings,
        "cards": [],
        "dqs_below_threshold": False,
        "column_problems": [],
        "columns_without_problems": 0,
        "dataset_problems": {},
        "in_progress": is_in_progress(version, assessment),
        "state": state_fingerprint(version, assessment),
    }
    if assessment is not None and assessment.status == QualityAssessment.Status.DONE:
        context["cards"] = dimension_cards(assessment, settings)
        context["dqs_below_threshold"] = (
            assessment.dqs is not None and assessment.dqs < settings.dqs_threshold
        )
        problems, without = column_problems(assessment)
        context["column_problems"] = problems
        context["columns_without_problems"] = without
        context["dataset_problems"] = dataset_problems(assessment)
    return context
