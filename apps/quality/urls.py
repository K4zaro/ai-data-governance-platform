from django.urls import path

from . import views

app_name = "quality"

urlpatterns = [
    path("zbiory/<uuid:pk>/jakosc/", views.dataset_dashboard, name="dataset_dashboard"),
    path("zbiory/<uuid:pk>/jakosc/stan/", views.dashboard_panel, name="dashboard_panel"),
    path("zbiory/<uuid:pk>/reguly/", views.dataset_rules, name="dataset_rules"),
    path("zbiory/<uuid:pk>/reguly/dodaj/<slug:kind>/", views.rule_add, name="rule_add"),
    path(
        "zbiory/<uuid:pk>/reguly/<int:rule_id>/usun/",
        views.rule_delete,
        name="rule_delete",
    ),
]
