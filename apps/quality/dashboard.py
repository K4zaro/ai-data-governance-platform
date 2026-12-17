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
    if key == "accuracy":
        return "zbiór nie ma reguł poprawności"
    if key == "consistency":
        return "zbiór nie ma reguł spójności"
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
    }
    if assessment is not None and assessment.status == QualityAssessment.Status.DONE:
        context["cards"] = dimension_cards(assessment, settings)
        context["dqs_below_threshold"] = (
            assessment.dqs is not None and assessment.dqs < settings.dqs_threshold
        )
    return context
