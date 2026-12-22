from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.vary import vary_on_headers

from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event
from apps.catalog.assignments import CatalogRuleError
from apps.catalog.models import Dataset

from .dashboard import dashboard_context
from .forms import RULE_FORMS
from .models import QualityRule
from .rules import (
    ARCHIVED_RULES_MESSAGE,
    accepts_new_rules,
    available_columns,
    can_manage_rules,
    create_rule,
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
        "rule_forms": [(slug, form.kind.label) for slug, form in RULE_FORMS.items()],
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


@login_required
def rule_add(request, pk, kind):
    """Dodanie reguły danego rodzaju (IAP-108, IAP-109). Steward zbioru albo Administrator.

    Kolumny pochodzą z najnowszej przetworzonej wersji; bez niej formularza nie ma.
    """
    form_class = RULE_FORMS.get(kind)
    if form_class is None:
        raise Http404("Nieznany rodzaj reguły.")
    dataset = get_object_or_404(Dataset, pk=pk)
    _require_rule_manager(request, dataset)
    if not accepts_new_rules(dataset):
        messages.error(request, ARCHIVED_RULES_MESSAGE)
        return redirect("quality:dataset_rules", pk=dataset.pk)

    version = rules_version(dataset)
    columns = list(version.columns.order_by("pk").values_list("name", "dtype")) if version else []
    data = request.POST if request.method == "POST" else None
    form = form_class(data, columns=columns)
    if request.method == "POST" and version is not None and form.is_valid():
        try:
            create_rule(
                dataset,
                kind=form.kind,
                columns=form.rule_columns(),
                params=form.rule_params(),
                by=request.user,
                request=request,
            )
        except CatalogRuleError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Dodano regułę jakości.")
        return redirect("quality:dataset_rules", pk=dataset.pk)
    context = {"dataset": dataset, "form": form, "version": version, "kind_label": form.kind.label}
    return render(request, "quality/rule_form.html", context)


@login_required
@require_GET
def dataset_dashboard(request, pk):
    """Dashboard jakości zbioru (IAP-15): najnowsza ocena wybranej wersji. Dostęp: każdy zalogowany."""
    dataset = get_object_or_404(Dataset, pk=pk)
    context = dashboard_context(dataset, request.GET.get("wersja"))
    return render(request, "quality/dataset_dashboard.html", context)


def _dashboard_url(pk, version_no: str | None) -> str:
    url = reverse("quality:dataset_dashboard", args=[pk])
    return f"{url}?{urlencode({'wersja': version_no})}" if version_no else url


@require_GET
@vary_on_headers("HX-Request")
def dashboard_panel(request, pk):
    """Fragment HTMX dashboardu odpytywany, gdy trwa profilowanie albo ocena (IAP-15).

    Bez zmiany stanu odpowiada 204. Po wygaśnięciu sesji odpytanie HTMX dostaje HX-Redirect
    na logowanie z powrotem na dashboard; zwykłe wejście bez HTMX przekierowuje na dashboard.
    """
    is_htmx = request.headers.get("HX-Request") == "true"
    if not request.user.is_authenticated:
        if not is_htmx:
            return redirect_to_login(request.get_full_path())
        # Po zalogowaniu wracamy do oglądanej wersji, nie do najnowszej.
        response = HttpResponse(status=200)
        response["HX-Redirect"] = redirect_to_login(_dashboard_url(pk, request.GET.get("wersja"))).url
        return response
    dataset = get_object_or_404(Dataset, pk=pk)
    version_no = request.GET.get("wersja")
    if not is_htmx:
        return redirect(_dashboard_url(dataset.pk, version_no))
    context = dashboard_context(dataset, version_no)
    if request.GET.get("stan") == context["state"]:
        return HttpResponse(status=204)
    return render(request, "quality/_dashboard_panel.html", context)
