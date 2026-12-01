from __future__ import annotations

import logging

from django.contrib import messages
from django.shortcuts import redirect, render

from apps.accounts.permissions import role_required
from apps.accounts.roles import Role

from .forms import DatasetUploadForm
from .services import register_dataset

logger = logging.getLogger(__name__)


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
                return redirect("home")
    else:
        form = DatasetUploadForm()
    return render(request, "catalog/dataset_upload.html", {"form": form})
