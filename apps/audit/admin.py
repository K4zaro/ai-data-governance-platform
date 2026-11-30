from datetime import timezone as dt_timezone

from django.contrib import admin

from apps.audit.models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("display_ts_utc", "action", "actor", "object_type", "object_id", "ip")
    list_filter = ("action", "object_type", "ts_utc")
    search_fields = ("object_id", "object_type", "action", "ip", "actor__username")
    readonly_fields = (
        "id",
        "display_ts_utc",
        "actor",
        "ip",
        "action",
        "object_type",
        "object_id",
        "before",
        "after",
    )
    ordering = ("-ts_utc", "-id")
    date_hierarchy = "ts_utc"
    actions = None

    @admin.display(description="Czas (UTC)", ordering="ts_utc")
    def display_ts_utc(self, obj):
        return obj.ts_utc.astimezone(dt_timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
