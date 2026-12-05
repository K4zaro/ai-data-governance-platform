from django.contrib import admin

from .models import DatasetVersion


@admin.register(DatasetVersion)
class DatasetVersionAdmin(admin.ModelAdmin):
    """Wersje zbiorów w panelu admina: tylko podgląd (FR-1.2).

    Wersji nie da się tu dodać, zmienić ani usunąć. Model Dataset celowo nie jest
    zarejestrowany w adminie, bo jego usunięcie skasowałoby też wszystkie wersje.
    """

    list_display = ("dataset", "version_no", "uploaded_by", "uploaded_at", "processing_status")
    list_filter = ("processing_status", "uploaded_at")
    search_fields = ("dataset__name", "uploaded_by__username")
    ordering = ("dataset", "-version_no")
    actions = None

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
