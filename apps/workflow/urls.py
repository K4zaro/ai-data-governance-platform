from django.urls import path

from . import views

app_name = "workflow"

urlpatterns = [
    path("nowy/", views.request_create, name="request_create"),
    path("<int:pk>/", views.request_detail, name="request_detail"),
    path("<int:pk>/decyzja/", views.request_decide, name="request_decide"),
    path("<int:pk>/popraw/", views.request_resubmit, name="request_resubmit"),
]
