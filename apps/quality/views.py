from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event
from apps.catalog.models import Dataset

from .models import QualityRule
from .rules import (
    accepts_new_rules,
    available_columns,
    can_manage_rules,
    delete_rule,
    describe_params,
    rules_version,
)

FORBIDDEN_MESSAGE = "Regułami jakości zarządza Administrator albo Steward tego zbioru."


def _require_rule_manager(request, dataset):
    """403 i wpis ACCESS_DENIED w audit logu, gdy użytkownik nie zarządza regułami (jak IAP-88)."""
    if can_manage_rules(request.user, dataset):
        return
    log_audit_event(
        action=AuditAction.ACCESS_DENIED,
        object_type="dataset",
        object_id=dataset.pk,
        request=request,
        after={"required": "ADMIN or dataset STEWARD"},
    )
    raise PermissionDenied(FORBIDDEN_MESSAGE)


@login_required
@require_GET
def dataset_rules(request, pk):
    """Lista reguł jakości zbioru (IAP-107). Widzi każdy zalogowany; zmienia Steward i Admin."""
    dataset = get_object_or_404(Dataset, pk=pk)
    version = rules_version(dataset)
    columns = set(available_columns(version))
    rules = [
        {
            "rule": rule,
            "description": describe_params(rule),
            "missing_columns": [name for name in rule.columns if version and name not in columns],
        }
        for rule in dataset.quality_rules.select_related("created_by")
    ]
    context = {
        "dataset": dataset,
        "rules": rules,
        "version": version,
        "can_manage_rules": can_manage_rules(request.user, dataset),
        "accepts_new_rules": accepts_new_rules(dataset),
        "rule_kinds": QualityRule.Kind.choices,
    }
    return render(request, "quality/dataset_rules.html", context)


@login_required
@require_POST
def rule_delete(request, pk, rule_id):
    """Usunięcie reguły (IAP-107). Tylko POST; Steward zbioru albo Administrator."""
    dataset = get_object_or_404(Dataset, pk=pk)
    _require_rule_manager(request, dataset)
    rule = get_object_or_404(QualityRule, pk=rule_id, dataset=dataset)
    delete_rule(rule, by=request.user, request=request)
    messages.success(request, "Usunięto regułę jakości.")
    return redirect("quality:dataset_rules", pk=dataset.pk)
