from django.urls import path

from . import views

app_name = "catalog"

urlpatterns = [
    path("zbiory/", views.dataset_list, name="dataset_list"),
    path("zbiory/<uuid:pk>/przypisania/", views.dataset_assignments, name="dataset_assignments"),
    path("zbiory/<uuid:pk>/przypisania/dodaj/", views.assignment_add, name="assignment_add"),
    path(
        "zbiory/<uuid:pk>/przypisania/<int:assignment_id>/usun/",
        views.assignment_remove,
        name="assignment_remove",
    ),
    path("zbiory/<uuid:pk>/aktywuj/", views.dataset_activate, name="dataset_activate"),
]
