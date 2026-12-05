from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.views.decorators.vary import vary_on_headers

from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event

from .forms import AssignmentForm
from .models import Dataset, DatasetAssignment
from .assignments import (
    CatalogRuleError,
    activate_dataset,
    assign_user,
    can_manage_assignments,
    missing_roles,
    remove_assignment,
)


DATASET_PAGE_SIZE = 10


@login_required
@vary_on_headers("HX-Request")
def dataset_list(request):
    query = request.GET.get("q", "").strip()
    datasets = Dataset.objects.all()
    if query:
        datasets = datasets.filter(
            Q(name__icontains=query)
            | Q(description__icontains=query)
            | Q(tags__icontains=query)
        )
    datasets = datasets.order_by("name", "pk")
    page_obj = Paginator(datasets, DATASET_PAGE_SIZE).get_page(request.GET.get("page"))
    context = {"page_obj": page_obj, "query": query}
    template = (
        "catalog/_dataset_results.html"
        if request.headers.get("HX-Request") == "true"
        else "catalog/dataset_list.html"
    )
    return render(request, template, context)


def _require_manager(request, dataset):
    if can_manage_assignments(request.user, dataset):
        return
    log_audit_event(
        action=AuditAction.ACCESS_DENIED,
        object_type="dataset",
        object_id=dataset.pk,
        request=request,
        after={"required": "ADMIN or dataset OWNER"},
    )
    raise PermissionDenied("Przypisaniami zarządza Administrator albo Właściciel tego zbioru.")


@login_required
def dataset_assignments(request, pk):
    dataset = get_object_or_404(Dataset, pk=pk)
    assignments = dataset.assignments.select_related("user").order_by("role", "user__username")
    can_manage = can_manage_assignments(request.user, dataset)
    context = {
        "dataset": dataset,
        "owners": [a for a in assignments if a.role == DatasetAssignment.Role.OWNER],
        "stewards": [a for a in assignments if a.role == DatasetAssignment.Role.STEWARD],
        "missing": [DatasetAssignment.Role(r).label for r in missing_roles(dataset)],
        "can_manage": can_manage,
        "form": AssignmentForm() if can_manage else None,
    }
    return render(request, "catalog/dataset_assignments.html", context)


@login_required
@require_POST
def assignment_add(request, pk):
    dataset = get_object_or_404(Dataset, pk=pk)
    _require_manager(request, dataset)
    form = AssignmentForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Wybierz osobę i rolę z listy.")
    else:
        try:
            assign_user(
                dataset,
                form.cleaned_data["user"],
                form.cleaned_data["role"],
                by=request.user,
                request=request,
            )
        except CatalogRuleError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Dodano przypisanie.")
    return redirect("catalog:dataset_assignments", pk=dataset.pk)


@login_required
@require_POST
def assignment_remove(request, pk, assignment_id):
    dataset = get_object_or_404(Dataset, pk=pk)
    _require_manager(request, dataset)
    assignment = get_object_or_404(DatasetAssignment, pk=assignment_id, dataset=dataset)
    try:
        remove_assignment(assignment, by=request.user, request=request)
    except CatalogRuleError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Usunięto przypisanie.")
    return redirect("catalog:dataset_assignments", pk=dataset.pk)


@login_required
@require_POST
def dataset_activate(request, pk):
    dataset = get_object_or_404(Dataset, pk=pk)
    _require_manager(request, dataset)
    try:
        activate_dataset(dataset, by=request.user, request=request)
    except CatalogRuleError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Zbiór jest aktywny.")
    return redirect("catalog:dataset_assignments", pk=dataset.pk)
