from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.permissions import has_any_role, role_required
from apps.accounts.roles import Role
from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event
from apps.compliance.forms import RiskQuestionnaireForm

from .forms import AccessRequestForm, ResubmitForm
from .models import AccessRequest, ApprovalDecision
from .services import AccessRequestError, submit_access_request
from .transitions import WorkflowError, can_resubmit, resubmit

# Wniosek widzi składający oraz każda rola po stronie oceny (nie-inżynier AI).
REVIEWER_ROLES = tuple(role for role in Role if role is not Role.AI_ENGINEER)


@role_required(Role.AI_ENGINEER)
@require_http_methods(["GET", "POST"])
def request_create(request):
    """Składanie wniosku o dostęp do wersji zbioru (IAP-18). Tylko AI_ENGINEER; reszta dostaje 403."""
    post = request.POST if request.method == "POST" else None
    form = AccessRequestForm(post)
    questionnaire = RiskQuestionnaireForm(post)
    if request.method == "POST" and form.is_valid() and questionnaire.is_valid():
        try:
            access_request = submit_access_request(
                requester=request.user,
                answers=questionnaire.get_answers(),
                request=request,
                **form.cleaned_data,
            )
        except AccessRequestError as exc:
            form.add_error(None, str(exc))
        else:
            if access_request.state == AccessRequest.State.REJECTED:
                messages.warning(request, "Wniosek został złożony i od razu odrzucony: klasa ryzyka jest niedopuszczalna.")
            else:
                messages.success(request, "Wniosek został złożony.")
            return redirect("workflow:request_detail", pk=access_request.pk)
    return render(request, "workflow/request_form.html", {"form": form, "questionnaire": questionnaire})


@login_required
@require_GET
def request_detail(request, pk):
    """Karta wniosku: stan, wersja, ryzyko i historia decyzji (IAP-136). Składający i role oceniające."""
    access_request = get_object_or_404(
        AccessRequest.objects.select_related(
            "dataset_version__dataset", "requester", "risk_assessment"
        ),
        pk=pk,
    )
    if access_request.requester_id != request.user.pk and not has_any_role(request.user, *REVIEWER_ROLES):
        log_audit_event(
            action=AuditAction.ACCESS_DENIED,
            object_type="access_request",
            object_id=access_request.pk,
            request=request,
            after={"required": "requester or reviewer role"},
        )
        raise PermissionDenied("Nie masz uprawnień do tego wniosku.")
    decisions = access_request.decisions.select_related("reviewer")
    return render(
        request,
        "workflow/request_detail.html",
        {
            "access_request": access_request,
            "decisions": decisions,
            "can_resubmit": can_resubmit(request.user, access_request),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def request_resubmit(request, pk):
    """Poprawa i ponowne złożenie zwróconego wniosku (IAP-140). Tylko wnioskodawca."""
    access_request = get_object_or_404(
        AccessRequest.objects.select_related("dataset_version__dataset", "risk_assessment"),
        pk=pk,
    )
    if access_request.requester_id != request.user.pk:
        log_audit_event(
            action=AuditAction.ACCESS_DENIED,
            object_type="access_request",
            object_id=access_request.pk,
            request=request,
            after={"required": "requester"},
        )
        raise PermissionDenied("Poprawić wniosek może tylko wnioskodawca.")
    if not can_resubmit(request.user, access_request):
        messages.error(request, "Poprawić i złożyć ponownie można tylko wniosek zwrócony do poprawy.")
        return redirect("workflow:request_detail", pk=access_request.pk)

    post = request.POST if request.method == "POST" else None
    form = ResubmitForm.for_request(access_request, post)
    assessment = getattr(access_request, "risk_assessment", None)
    questionnaire = RiskQuestionnaireForm(post, initial=assessment.answers if assessment else None)
    if request.method == "POST" and form.is_valid() and questionnaire.is_valid():
        try:
            access_request = resubmit(
                access_request,
                user=request.user,
                answers=questionnaire.get_answers(),
                http_request=request,
                **form.cleaned_data,
            )
        except AccessRequestError as exc:
            form.add_error(None, str(exc))
        except WorkflowError as exc:
            messages.error(request, str(exc))
            return redirect("workflow:request_detail", pk=access_request.pk)
        else:
            if access_request.state == AccessRequest.State.REJECTED:
                messages.warning(
                    request,
                    "Wniosek został złożony ponownie i od razu odrzucony: klasa ryzyka jest niedopuszczalna.",
                )
            else:
                messages.success(request, "Wniosek został złożony ponownie i wrócił do etapu Właściciela.")
            return redirect("workflow:request_detail", pk=access_request.pk)

    return_decision = (
        access_request.decisions.filter(decision=ApprovalDecision.Decision.RETURN)
        .order_by("-decided_at", "-id")
        .first()
    )
    return render(
        request,
        "workflow/request_resubmit.html",
        {
            "access_request": access_request,
            "form": form,
            "questionnaire": questionnaire,
            "return_decision": return_decision,
        },
    )
