from django.urls import path

from . import views

app_name = "catalog"

urlpatterns = [
    path("upload/", views.dataset_upload, name="dataset_upload"),
]
