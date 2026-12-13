from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.accounts.roles import Role
from apps.audit.models import AuditAction, AuditLog

from .admin import QualitySettingsForm
from .models import QualitySettings, default_weights


class QualitySettingsAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_user(username="quality_admin", is_staff=True)
        cls.admin.groups.add(Group.objects.get(name=Role.ADMIN.value))
        cls.other_staff = User.objects.create_user(username="quality_staff", is_staff=True)
        cls.superuser = User.objects.create_superuser(username="quality_root")
        cls.url = reverse("admin:quality_qualitysettings_change", args=[1])
        cls.list_url = reverse("admin:quality_qualitysettings_changelist")

    def payload(self, **overrides):
        data = {
            "dimension_threshold": "95",
            "dqs_threshold": "80",
            **{f"weight_{name}": "1" for name in default_weights()},
            "_save": "Zapisz",
        }
        data.update(overrides)
        return data

    def test_defaults_are_visible_and_admin_can_edit_singleton(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["adminform"].form["dimension_threshold"].value(), 95.0)
        self.assertEqual(response.context["adminform"].form["dqs_threshold"].value(), 80.0)
        for name in default_weights():
            self.assertEqual(response.context["adminform"].form[f"weight_{name}"].value(), 1)

        response = self.client.post(
            self.url,
            self.payload(dimension_threshold="90", dqs_threshold="75", weight_accuracy="3"),
        )
        self.assertEqual(response.status_code, 302)
        settings = QualitySettings.load()
        self.assertEqual(QualitySettings.objects.count(), 1)
        self.assertEqual(settings.dimension_threshold, 90.0)
        self.assertEqual(settings.dqs_threshold, 75.0)
        self.assertEqual(settings.weights, {**default_weights(), "accuracy": 3.0})
        log = AuditLog.objects.get(action=AuditAction.QUALITY_SETTINGS_CHANGED)
        self.assertEqual(log.actor_id, self.admin.pk)
        self.assertEqual(log.object_type, "quality_settings")
        self.assertEqual(log.object_id, "1")
        self.assertEqual(log.before["weights"], default_weights())
        self.assertEqual(log.after["weights"], settings.weights)
        self.assertEqual(log.after["dimension_threshold"], 90.0)
        self.assertEqual(log.after["dqs_threshold"], 75.0)

    def test_changed_weights_are_read_on_next_load(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(self.url, self.payload(weight_timeliness="0")).status_code, 302)
        self.assertEqual(QualitySettings.load().weights["timeliness"], 0.0)
        self.assertEqual(QualitySettings.load().weights["accuracy"], 1.0)

    def test_form_validates_new_weights_before_save(self):
        form = QualitySettingsForm(
            self.payload(weight_accuracy="3"), instance=QualitySettings.load()
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.instance.weights["accuracy"], 3.0)
        self.assertEqual(QualitySettings.load().weights["accuracy"], 1)

    def test_invalid_weights_and_thresholds_do_not_change_settings(self):
        self.client.force_login(self.admin)
        invalid = (
            {"weight_accuracy": "-1"},
            {f"weight_{name}": "0" for name in default_weights()},
            {"weight_accuracy": "invalid"},
            {"weight_accuracy": "inf"},
            {"dimension_threshold": "101"},
            {"dqs_threshold": "-1"},
        )
        for overrides in invalid:
            with self.subTest(overrides=overrides):
                response = self.client.post(self.url, self.payload(**overrides))
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["adminform"].form.errors)
                settings = QualitySettings.load()
                self.assertEqual(settings.weights, default_weights())
                self.assertEqual(settings.dimension_threshold, 95.0)
                self.assertEqual(settings.dqs_threshold, 80.0)
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.QUALITY_SETTINGS_CHANGED).exists())

    def test_model_rejects_invalid_weights_outside_admin(self):
        invalid = (
            {**default_weights(), "accuracy": -1},
            dict.fromkeys(default_weights(), 0),
            {**default_weights(), "accuracy": float("inf")},
            {"accuracy": 1},
        )
        for weights in invalid:
            with self.subTest(weights=weights):
                settings = QualitySettings.load()
                settings.weights = weights
                with self.assertRaises(ValidationError):
                    settings.save()
                self.assertEqual(QualitySettings.load().weights, default_weights())

    def test_only_admin_role_can_access_or_change_settings(self):
        self.client.force_login(self.other_staff)
        self.assertEqual(self.client.get(self.list_url).status_code, 403)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(
            self.client.post(self.url, self.payload(weight_accuracy="5")).status_code, 403
        )
        self.assertEqual(QualitySettings.load().weights, default_weights())
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.QUALITY_SETTINGS_CHANGED).exists())

    def test_superuser_can_edit_but_nobody_can_add_or_delete(self):
        self.client.force_login(self.superuser)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(
            self.client.post(self.url, self.payload(weight_accuracy="2")).status_code, 302
        )
        self.assertEqual(QualitySettings.load().weights["accuracy"], 2.0)
        self.assertEqual(self.client.get(reverse("admin:quality_qualitysettings_add")).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("admin:quality_qualitysettings_delete", args=[1])).status_code,
            403,
        )
        self.assertEqual(QualitySettings.objects.count(), 1)

    def test_unchanged_save_has_no_audit_entry(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(self.url, self.payload()).status_code, 302)
        self.assertFalse(AuditLog.objects.filter(action=AuditAction.QUALITY_SETTINGS_CHANGED).exists())

    def test_failed_audit_rolls_back_settings_change(self):
        self.client.force_login(self.admin)
        with patch("apps.quality.admin.log_audit_event", side_effect=RuntimeError("audit failed")):
            with self.assertRaisesMessage(RuntimeError, "audit failed"):
                self.client.post(self.url, self.payload(weight_accuracy="3"))
        self.assertEqual(QualitySettings.load().weights, default_weights())
