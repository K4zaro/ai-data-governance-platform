from django.urls import path

from . import views

app_name = "catalog"

urlpatterns = [
    path("zbiory/", views.dataset_list, name="dataset_list"),
    path("zbiory/dodaj/", views.dataset_upload, name="dataset_upload"),
    path("zbiory/<uuid:pk>/", views.dataset_detail, name="dataset_detail"),
    path("zbiory/<uuid:pk>/wersje/<int:version_no>/ocen-ponownie/", views.dataset_reassess, name="dataset_reassess"),
    path("zbiory/<uuid:pk>/przetwarzanie/", views.dataset_processing, name="dataset_processing"),
    path("zbiory/<uuid:pk>/przypisania/", views.dataset_assignments, name="dataset_assignments"),
    path("zbiory/<uuid:pk>/przypisania/dodaj/", views.assignment_add, name="assignment_add"),
    path(
        "zbiory/<uuid:pk>/przypisania/<int:assignment_id>/usun/",
        views.assignment_remove,
        name="assignment_remove",
    ),
    path(
        "zbiory/<uuid:pk>/wersje/<int:version_no>/kolumny/<int:column_id>/klasyfikacja/",
        views.column_classification,
        name="column_classification",
    ),
    path("zbiory/<uuid:pk>/aktywuj/", views.dataset_activate, name="dataset_activate"),
    path(
        "zbiory/<uuid:pk>/ustawienia-oceny/",
        views.dataset_evaluation_settings,
        name="dataset_evaluation_settings",
    ),
    path("zbiory/<uuid:pk>/wersje/", views.dataset_versions, name="dataset_versions"),
    path(
        "zbiory/<uuid:pk>/wersje/nowa/",
        views.dataset_new_version,
        name="dataset_new_version",
    ),
]
