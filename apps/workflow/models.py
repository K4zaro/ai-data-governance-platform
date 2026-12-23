"""Wnioski o dostęp do zbiorów dla projektów AI i decyzje w procesie (IAP-125).

Przejścia między stanami robi IAP-19, a blokadę zmian decyzji IAP-20.
Wniosek i decyzje są zapisem procesu, więc nie znikają kaskadowo (PROTECT).
Decyzja bez oceniającego (`reviewer` NULL) to decyzja automatyczna systemu, np. odrzucenie
wniosku o niedopuszczalnej klasie ryzyka (IAP-18).
"""

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.catalog.models import DatasetVersion


def _choices_check(field, choices, name):
    """Ograniczenie w bazie: pole przyjmuje tylko wartości z listy."""
    return models.CheckConstraint(condition=models.Q(**{f"{field}__in": choices.values}), name=name)


class AccessRequestState(models.TextChoices):
    OWNER_REVIEW = "OWNER_REVIEW", "Ocena właściciela"
    STEWARD_REVIEW = "STEWARD_REVIEW", "Ocena Data Stewarda"
    COMPLIANCE_REVIEW = "COMPLIANCE_REVIEW", "Ocena Compliance"
    DPO_REVIEW = "DPO_REVIEW", "Ocena IOD"
    RETURNED = "RETURNED", "Zwrócony do poprawy"
    APPROVED = "APPROVED", "Zatwierdzony"
    REJECTED = "REJECTED", "Odrzucony"


class AccessRequest(models.Model):
    State = AccessRequestState

    dataset_version = models.ForeignKey(
        DatasetVersion, on_delete=models.PROTECT, related_name="access_requests"
    )
    requester = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="access_requests"
    )
    ai_project_name = models.CharField(max_length=255)
    purpose = models.TextField(help_text="Cel wykorzystania danych w projekcie AI")
    valid_until = models.DateField(help_text="Okres ważności dostępu")
    state = models.CharField(
        max_length=20,
        choices=State.choices,
        default=State.OWNER_REVIEW,
        db_default=State.OWNER_REVIEW,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "access_requests"
        ordering = ["-created_at", "-id"]
        constraints = [_choices_check("state", AccessRequestState, "access_request_state_valid")]

    def __str__(self):
        return f"Wniosek {self.pk} ({self.state})"


class DecisionStage(models.TextChoices):
    OWNER = "OWNER", "Właściciel danych"
    STEWARD = "STEWARD", "Data Steward"
    COMPLIANCE = "COMPLIANCE", "Compliance"
    DPO = "DPO", "IOD"


class DecisionKind(models.TextChoices):
    APPROVE = "APPROVE", "Zatwierdzenie"
    REJECT = "REJECT", "Odrzucenie"
    RETURN = "RETURN", "Zwrot do poprawy"


class ApprovalDecision(models.Model):
    Stage = DecisionStage
    Decision = DecisionKind

    request = models.ForeignKey(AccessRequest, on_delete=models.PROTECT, related_name="decisions")
    stage = models.CharField(max_length=20, choices=Stage.choices)
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="approval_decisions",
        null=True,
        blank=True,
        help_text="Oceniający; NULL = decyzja automatyczna systemu",
    )
    decision = models.CharField(max_length=20, choices=Decision.choices)
    justification = models.TextField(help_text="Uzasadnienie decyzji (wymagane)")
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "approval_decisions"
        ordering = ["decided_at", "id"]
        constraints = [
            _choices_check("stage", DecisionStage, "approval_decision_stage_valid"),
            _choices_check("decision", DecisionKind, "approval_decision_decision_valid"),
            models.CheckConstraint(
                # Co najmniej jeden znak inny niż biały: odrzuca "", spacje, tabulatory i entery.
                condition=models.Q(justification__regex=r"\S"),
                name="approval_decision_justification_not_blank",
            ),
        ]

    def __str__(self):
        return f"{self.stage}: {self.decision} (wniosek {self.request_id})"
