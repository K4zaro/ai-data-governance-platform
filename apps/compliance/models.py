"""Ocena ryzyka AI i weryfikacje zgodności dla wniosków o dostęp (IAP-125).

Wypełnianie kwestionariusza robi IAP-18, a weryfikacje RODO i Art. 10 IAP-17.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.workflow.models import AccessRequest


class RiskLevel(models.TextChoices):
    UNACCEPTABLE = "UNACCEPTABLE", "Niedopuszczalne"
    HIGH = "HIGH", "Wysokie"
    LIMITED = "LIMITED", "Ograniczone"
    MINIMAL = "MINIMAL", "Minimalne"


class CheckKind(models.TextChoices):
    GDPR = "GDPR", "RODO"
    ART10 = "ART10", "AI Act Art. 10"


class AIRiskAssessment(models.Model):
    """Kwestionariusz ryzyka AI z wyliczoną klasą. Jeden na wniosek."""

    Level = RiskLevel

    request = models.OneToOneField(
        AccessRequest, on_delete=models.PROTECT, related_name="risk_assessment"
    )
    answers = models.JSONField(default=dict, help_text="Odpowiedzi z kwestionariusza")
    risk_level = models.CharField(max_length=20, choices=RiskLevel.choices)

    class Meta:
        db_table = "ai_risk_assessments"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(risk_level__in=RiskLevel.values),
                name="ai_risk_assessment_level_valid",
            ),
        ]

    def __str__(self):
        return f"Ryzyko {self.risk_level} (wniosek {self.request_id})"


class ComplianceCheck(models.Model):
    """Weryfikacja zgodności wniosku.

    Każde sprawdzenie to osobny wiersz: po zwrocie wniosku ten sam rodzaj
    sprawdza się ponownie, a aktualny jest najnowszy (`checked_at`).
    """

    Kind = CheckKind

    request = models.ForeignKey(
        AccessRequest, on_delete=models.PROTECT, related_name="compliance_checks"
    )
    kind = models.CharField(max_length=10, choices=CheckKind.choices)
    results = models.JSONField(default=dict, help_text="Wyniki sprawdzenia")
    checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="compliance_checks"
    )
    checked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "compliance_checks"
        ordering = ["-checked_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind__in=CheckKind.values),
                name="compliance_check_kind_valid",
            ),
        ]

    def __str__(self):
        return f"{self.kind} (wniosek {self.request_id})"
