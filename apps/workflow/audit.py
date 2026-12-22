"""Stany do audit logu dla wniosków o dostęp i decyzji (IAP-125).

Do audit logu trafiają tylko identyfikatory, stany i daty. Wolny tekst
(`ai_project_name`, `purpose`, `justification`) nie jest zapisywany: wpisuje go
użytkownik, więc może zawierać dane osobowe (NFR-1). Treść zostaje w tabelach
wniosków i decyzji, a wpis audytu wskazuje ją przez id.
"""

from django.core.exceptions import ObjectDoesNotExist

from .models import AccessRequest, ApprovalDecision


def request_audit_state(access_request: AccessRequest) -> dict:
    try:
        risk_level = access_request.risk_assessment.risk_level
    except ObjectDoesNotExist:
        risk_level = None
    return {
        "id": access_request.pk,
        "dataset_version_id": access_request.dataset_version_id,
        "requester_id": access_request.requester_id,
        "state": access_request.state,
        "valid_until": access_request.valid_until.isoformat(),
        "risk_level": risk_level,
    }


def decision_audit_state(decision: ApprovalDecision) -> dict:
    return {
        "id": decision.pk,
        "request_id": decision.request_id,
        "stage": decision.stage,
        "decision": decision.decision,
        "reviewer_id": decision.reviewer_id,
    }
