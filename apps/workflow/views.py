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

from .forms import AccessRequestForm
from .models import AccessRequest
from .services import AccessRequestError, submit_access_request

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
        {"access_request": access_request, "decisions": decisions},
    )
