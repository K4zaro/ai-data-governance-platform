from django import forms
from django.contrib import admin

from apps.accounts.permissions import has_user_admin_access
from apps.audit.models import AuditAction
from apps.audit.services import log_audit_event

from .audit import settings_audit_state
from .models import QualitySettings, default_weights


class QualitySettingsForm(forms.ModelForm):
    weight_completeness = forms.FloatField(label="Waga kompletności", min_value=0)
    weight_uniqueness = forms.FloatField(label="Waga unikalności", min_value=0)
    weight_accuracy = forms.FloatField(label="Waga poprawności", min_value=0)
    weight_consistency = forms.FloatField(label="Waga spójności", min_value=0)
    weight_timeliness = forms.FloatField(label="Waga aktualności", min_value=0)

    class Meta:
        model = QualitySettings
        fields = ("dimension_threshold", "dqs_threshold")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        weights = self.instance.weights or default_weights()
        for dimension in default_weights():
            self.fields[f"weight_{dimension}"].initial = weights.get(dimension, 0)

    def clean(self):
        cleaned = super().clean()
        weights = [cleaned.get(f"weight_{dimension}") for dimension in default_weights()]
        if all(weight is not None for weight in weights) and not any(weights):
            raise forms.ValidationError("Co najmniej jedna waga musi być dodatnia.")
        return cleaned

    def save(self, commit=True):
        self.instance.weights = {
            dimension: self.cleaned_data[f"weight_{dimension}"]
            for dimension in default_weights()
        }
        return super().save(commit=commit)


@admin.register(QualitySettings)
class QualitySettingsAdmin(admin.ModelAdmin):
    form = QualitySettingsForm
    fields = (
        "dimension_threshold",
        "dqs_threshold",
        "weight_completeness",
        "weight_uniqueness",
        "weight_accuracy",
        "weight_consistency",
        "weight_timeliness",
    )
    list_display = ("dimension_threshold", "dqs_threshold")

    def has_module_permission(self, request):
        return has_user_admin_access(request.user)

    def has_view_permission(self, request, obj=None):
        return has_user_admin_access(request.user)

    def has_change_permission(self, request, obj=None):
        return has_user_admin_access(request.user)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        before = settings_audit_state(QualitySettings.objects.get(pk=obj.pk))
        super().save_model(request, obj, form, change)
        after = settings_audit_state(obj)
        if before != after:
            log_audit_event(
                action=AuditAction.QUALITY_SETTINGS_CHANGED,
                object_type="quality_settings",
                object_id=obj.pk,
                request=request,
                before=before,
                after=after,
            )
