import logging
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.vary import vary_on_headers

from apps.accounts.permissions import role_required
from apps.accounts.roles import Role
from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event
from apps.quality.models import QualityAssessment
from apps.quality.tasks import create_assessment

from .classification_review import can_classify, change_column_classification
from .evaluation_settings import (
    available_key_columns,
    can_edit_evaluation_settings,
    latest_processed_version,
    update_evaluation_settings,
)
from .forms import (
    AssignmentForm,
    ColumnClassificationForm,
    DatasetUploadForm,
    EvaluationSettingsForm,
    NewVersionForm,
)
from .profiling import DTYPE_LABELS
from .models import Dataset, DatasetAssignment, DatasetColumn, DatasetVersion
from .services import (
    ARCHIVED_MESSAGE,
    accepts_new_versions,
    can_upload_version,
    register_dataset,
    register_new_version,
)
from .assignments import (
    CatalogRuleError,
    activate_dataset,
    assign_user,
    can_manage_assignments,
    missing_roles,
    remove_assignment,
)

logger = logging.getLogger(__name__)


DATASET_PAGE_SIZE = 10


@login_required
@require_GET
@vary_on_headers("HX-Request")
def dataset_list(request):
    query = request.GET.get("q", "").strip()
    datasets = Dataset.objects.all()
    if query:
        datasets = datasets.filter(
            Q(name__icontains=query)
            | Q(description__icontains=query)
            | Q(tags__contains=[query.lower()])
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


def _selected_version(versions, requested):
    """Wersja wskazana parametrem ``wersja``; bez parametru najnowsza."""
    if requested is None:
        return versions[0] if versions else None
    try:
        version_no = int(requested)
    except ValueError:
        raise Http404("Nie ma takiej wersji zbioru.") from None
    for version in versions:
        if version.version_no == version_no:
            return version
    raise Http404("Nie ma takiej wersji zbioru.")


IN_PROGRESS_STATUSES = (
    DatasetVersion.ProcessingStatus.PENDING,
    DatasetVersion.ProcessingStatus.RUNNING,
)


def _versions_panel_context(request, dataset):
    """Wersje, wybrana wersja i jej kolumny; ``processing`` mówi, czy odpytywać dalej."""
    versions = list(dataset.versions.select_related("uploaded_by").order_by("-version_no"))
    selected = _selected_version(versions, request.GET.get("wersja"))
    columns = []
    if selected is not None and selected.processing_status == DatasetVersion.ProcessingStatus.DONE:
        columns = list(
            selected.columns.order_by("pk").only(
                "name", "dtype", "classification", "classified_by"
            )
        )
        for column in columns:
            column.dtype_label = DTYPE_LABELS.get(column.dtype, column.dtype)
    assessment = (
        selected.quality_assessments.order_by("-pk").first() if selected is not None else None
    )
    return {
        "dataset": dataset,
        "versions": versions,
        "selected": selected,
        "columns": columns,
        "assessment": assessment,
        "can_reassess": can_edit_evaluation_settings(request.user, dataset),
        "can_classify": can_classify(request.user, dataset),
        "classification_choices": DatasetColumn.Classification.choices,
        "processing": any(v.processing_status in IN_PROGRESS_STATUSES for v in versions)
        or (assessment is not None and assessment.status in ("PENDING", "RUNNING")),
        # Odcisk stanu wersji: odpytanie z tym samym odciskiem dostaje 204 i HTMX nie podmienia sekcji.
        "state": ",".join(f"{v.version_no}:{v.processing_status}" for v in versions)
        + (f";assessment:{assessment.pk}:{assessment.status}" if assessment else ""),
    }


@login_required
@require_GET
def dataset_detail(request, pk):
    """Karta zbioru (IAP-75): metadane, wersje i kolumny wybranej wersji.

    Karta pokazuje tylko metadane i profil kolumn (nazwa, typ), nigdy wartości z pliku.
    """
    dataset = get_object_or_404(Dataset, pk=pk)
    context = _versions_panel_context(request, dataset)
    context["can_upload_version"] = can_upload_version(request.user, dataset)
    context["accepts_new_versions"] = accepts_new_versions(dataset)
    context["can_edit_evaluation_settings"] = can_edit_evaluation_settings(request.user, dataset)
    return render(request, "catalog/dataset_detail.html", context)


@login_required
@require_POST
def dataset_reassess(request, pk, version_no):
    dataset = get_object_or_404(Dataset, pk=pk)
    if not can_edit_evaluation_settings(request.user, dataset):
        log_audit_event(
            action=AuditAction.ACCESS_DENIED,
            object_type="dataset",
            object_id=dataset.pk,
            request=request,
            after={"required": "ADMIN or dataset STEWARD"},
        )
        raise PermissionDenied("Ocenę może ponowić Administrator albo Steward tego zbioru.")
    version = get_object_or_404(DatasetVersion, dataset=dataset, version_no=version_no)
    if version.processing_status != DatasetVersion.ProcessingStatus.DONE:
        raise PermissionDenied("Można ocenić tylko przetworzoną wersję.")
    create_assessment(version)
    messages.success(request, "Zlecono ponowną ocenę wersji.")
    return redirect(f"{reverse('catalog:dataset_detail', args=[dataset.pk])}?wersja={version_no}")


@login_required
def dataset_evaluation_settings(request, pk):
    """SLA odświeżania i klucz unikalności zbioru (IAP-88). Dostęp: Administrator albo Steward zbioru."""
    dataset = get_object_or_404(Dataset, pk=pk)
    if not can_edit_evaluation_settings(request.user, dataset):
        log_audit_event(
            action=AuditAction.ACCESS_DENIED,
            object_type="dataset",
            object_id=dataset.pk,
            request=request,
            after={"required": "ADMIN or dataset STEWARD"},
        )
        raise PermissionDenied("Ustawienia oceny zmienia Administrator albo Steward tego zbioru.")

    version = latest_processed_version(dataset)
    columns = available_key_columns(version)
    missing_key_columns = [name for name in dataset.key_columns if name not in columns]
    initial = {"refresh_sla_days": dataset.refresh_sla_days, "key_columns": dataset.key_columns}
    data = request.POST if request.method == "POST" else None
    form = EvaluationSettingsForm(data, initial=initial, columns=columns)
    if request.method == "POST" and form.is_valid():
        changed = update_evaluation_settings(
            dataset,
            refresh_sla_days=form.cleaned_data["refresh_sla_days"],
            key_columns=form.cleaned_data["key_columns"] if columns else None,
            by=request.user,
            request=request,
        )
        if changed:
            messages.success(request, "Zapisano ustawienia oceny zbioru.")
        else:
            messages.info(request, "Ustawienia oceny się nie zmieniły.")
        return redirect("catalog:dataset_detail", pk=dataset.pk)
    context = {
        "dataset": dataset,
        "form": form,
        "version": version,
        "missing_key_columns": missing_key_columns,
    }
    return render(request, "catalog/dataset_evaluation_settings.html", context)


@require_GET
@vary_on_headers("HX-Request")
def dataset_processing(request, pk):
    """Fragment HTMX z wersjami i kolumnami, odpytywany w trakcie przetwarzania (IAP-76).

    Bez zmiany stanu odpowiada 204 (HTMX nic nie podmienia, fokus i zaznaczenie zostają).
    Zwykłe wejście na adres, bez HTMX, przekierowuje na kartę zbioru.
    Po wygaśnięciu sesji odpytanie HTMX dostaje HX-Redirect na logowanie (z powrotem na kartę),
    żeby HTMX nie wstawił strony logowania w sekcję wersji.
    """
    is_htmx = request.headers.get("HX-Request") == "true"
    if not request.user.is_authenticated:
        if not is_htmx:
            return redirect_to_login(request.get_full_path())
        # Po zalogowaniu wracamy do oglądanej wersji, nie do najnowszej.
        card_url = reverse("catalog:dataset_detail", args=[pk])
        version_no = request.GET.get("wersja")
        if version_no:
            card_url = f"{card_url}?{urlencode({'wersja': version_no})}"
        response = HttpResponse(status=200)
        response["HX-Redirect"] = redirect_to_login(card_url).url
        return response
    dataset = get_object_or_404(Dataset, pk=pk)
    if not is_htmx:
        url = reverse("catalog:dataset_detail", args=[dataset.pk])
        version_no = request.GET.get("wersja")
        return redirect(f"{url}?{urlencode({'wersja': version_no})}" if version_no else url)
    context = _versions_panel_context(request, dataset)
    if request.GET.get("stan") == context["state"]:
        return HttpResponse(status=204)
    return render(request, "catalog/_versions_panel.html", context)


@login_required
@require_POST
def column_classification(request, pk, version_no, column_id):
    """Ręczna zmiana klasyfikacji kolumny (IAP-83). Dostęp: Administrator albo Steward zbioru."""
    dataset = get_object_or_404(Dataset, pk=pk)
    if not can_classify(request.user, dataset):
        log_audit_event(
            action=AuditAction.ACCESS_DENIED,
            object_type="dataset",
            object_id=dataset.pk,
            request=request,
            after={"required": "ADMIN or dataset STEWARD"},
        )
        raise PermissionDenied("Klasyfikację zmienia Administrator albo Steward tego zbioru.")
    column = get_object_or_404(
        DatasetColumn, pk=column_id, version__dataset=dataset, version__version_no=version_no
    )
    form = ColumnClassificationForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Wybierz klasyfikację z listy.")
    else:
        try:
            changed = change_column_classification(
                column, form.cleaned_data["classification"], by=request.user, request=request
            )
        except CatalogRuleError as exc:
            messages.error(request, str(exc))
        else:
            if changed:
                messages.success(request, "Zmieniono klasyfikację kolumny.")
            else:
                messages.info(request, "Kolumna ma już taką klasyfikację ustawioną ręcznie.")
    return redirect(f"{reverse('catalog:dataset_detail', kwargs={'pk': dataset.pk})}?wersja={version_no}")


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
        "can_upload_version": can_upload_version(request.user, dataset),
        "accepts_new_versions": accepts_new_versions(dataset),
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


@role_required(Role.DATA_OWNER)
def dataset_upload(request):
    """Rejestracja nowego zbioru z plikiem CSV (FR-1.1). Dostęp: DATA_OWNER."""
    if request.method == "POST":
        form = DatasetUploadForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                version = register_dataset(
                    user=request.user,
                    name=form.cleaned_data["name"],
                    uploaded_file=form.cleaned_data["file"],
                    description=form.cleaned_data["description"],
                    tags=form.cleaned_data["tags"],
                    request=request,
                )
            except Exception:
                logger.exception("Rejestracja zbioru nie powiodła się.")
                form.add_error(
                    None, "Nie udało się zapisać zbioru. Spróbuj ponownie lub skontaktuj się z administratorem."
                )
            else:
                messages.success(
                    request,
                    f"Zbiór „{version.dataset.name}” został zarejestrowany (wersja 1). "
                    "Profilowanie kolumn zostało zlecone.",
                )
                return redirect("catalog:dataset_detail", pk=version.dataset.pk)
    else:
        form = DatasetUploadForm()
    return render(request, "catalog/dataset_upload.html", {"form": form})


def _require_version_uploader(request, dataset):
    if can_upload_version(request.user, dataset):
        return
    log_audit_event(
        action=AuditAction.ACCESS_DENIED,
        object_type="dataset",
        object_id=dataset.pk,
        request=request,
        after={"required": "dataset OWNER"},
    )
    raise PermissionDenied("Nową wersję może wgrać tylko Właściciel przypisany do tego zbioru.")


@login_required
def dataset_new_version(request, pk):
    """Wgranie nowej wersji istniejącego zbioru (FR-1.2). Dostęp: Owner przypisany do zbioru."""
    dataset = get_object_or_404(Dataset, pk=pk)
    _require_version_uploader(request, dataset)
    if not accepts_new_versions(dataset):
        messages.error(request, ARCHIVED_MESSAGE)
        return redirect("catalog:dataset_versions", pk=dataset.pk)
    if request.method == "POST":
        form = NewVersionForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                version = register_new_version(
                    user=request.user,
                    dataset=dataset,
                    uploaded_file=form.cleaned_data["file"],
                    request=request,
                )
            except CatalogRuleError as exc:
                messages.error(request, str(exc))
                return redirect("catalog:dataset_versions", pk=dataset.pk)
            except Exception:
                logger.exception("Wgranie nowej wersji zbioru nie powiodło się.")
                form.add_error(
                    None,
                    "Nie udało się zapisać wersji. Spróbuj ponownie lub skontaktuj się z administratorem.",
                )
            else:
                messages.success(
                    request,
                    f"Wgrano wersję {version.version_no} zbioru „{dataset.name}”. "
                    "Profilowanie kolumn zostało zlecone.",
                )
                return redirect("catalog:dataset_detail", pk=dataset.pk)
    else:
        form = NewVersionForm()
    current = dataset.versions.order_by("-version_no").first()
    context = {
        "dataset": dataset,
        "form": form,
        "current_version_no": current.version_no if current else None,
    }
    return render(request, "catalog/dataset_new_version.html", context)


@login_required
@require_GET
def dataset_versions(request, pk):
    """Historia wersji zbioru (FR-1.2): numer, autor i data. Tylko do odczytu."""
    dataset = get_object_or_404(Dataset, pk=pk)
    versions = list(dataset.versions.select_related("uploaded_by").order_by("-version_no"))
    context = {
        "dataset": dataset,
        "versions": versions,
        "latest_version_no": versions[0].version_no if versions else None,
        "can_upload_version": can_upload_version(request.user, dataset),
        "accepts_new_versions": accepts_new_versions(dataset),
    }
    return render(request, "catalog/dataset_versions.html", context)
