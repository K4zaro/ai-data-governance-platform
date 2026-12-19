"""Walidacja i połączenie formularza IAP-132 z klasyfikatorem."""

from unittest import TestCase

import django
from django.conf import settings

if not settings.configured:
    settings.configure(SECRET_KEY="test", USE_I18N=False, INSTALLED_APPS=[])
    django.setup()

from apps.compliance.forms import RiskQuestionnaireForm  # noqa: E402


def answers(**overrides):
    data = {
        "prohibited_practices": ["prohibited_none"],
        "regulated_safety_product": "regulated_safety_product_no",
        "high_risk_uses": ["high_use_none"],
        "transparency_uses": ["transparency_none"],
    }
    data.update(overrides)
    return data


class RiskQuestionnaireFormTests(TestCase):
    def test_form_classifies_all_four_risk_levels(self):
        cases = (
            (answers(prohibited_practices=["prohibited_social_scoring"]), "UNACCEPTABLE"),
            (answers(regulated_safety_product="regulated_safety_product_yes"), "HIGH"),
            (answers(transparency_uses=["transparency_deepfake_disclosure"]), "LIMITED"),
            (answers(), "MINIMAL"),
        )
        for selected, expected in cases:
            with self.subTest(expected=expected):
                form = RiskQuestionnaireForm(selected)
                self.assertTrue(form.is_valid(), form.errors.as_data())
                self.assertEqual(form.risk_level, expected)

    def test_valid_answers_are_available_for_application_and_classification(self):
        selected = answers(
            high_risk_uses=["high_recruitment_and_selection"],
            transparency_uses=["transparency_deepfake_disclosure"],
        )
        form = RiskQuestionnaireForm(selected)

        self.assertTrue(form.is_valid(), form.errors.as_data())
        self.assertEqual(form.risk_level, "HIGH")
        self.assertEqual(form.get_answers(), selected)

    def test_each_block_is_required_even_for_prohibited_use(self):
        for field in RiskQuestionnaireForm.answer_fields:
            with self.subTest(field=field):
                selected = answers(prohibited_practices=["prohibited_social_scoring"])
                del selected[field]
                form = RiskQuestionnaireForm(selected)

                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)
                self.assertFalse(hasattr(form, "risk_level"))
                with self.assertRaises(ValueError):
                    form.get_answers()

    def test_none_cannot_be_combined_with_another_answer(self):
        cases = (
            ("prohibited_practices", ["prohibited_none", "prohibited_social_scoring"]),
            ("high_risk_uses", ["high_use_none", "high_personal_credit_assessment"]),
            ("transparency_uses", ["transparency_none", "transparency_deepfake_disclosure"]),
        )
        for field, selected in cases:
            with self.subTest(field=field):
                form = RiskQuestionnaireForm(answers(**{field: selected}))
                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)

    def test_unknown_and_duplicate_choices_are_rejected(self):
        for selected in (["unknown"], ["prohibited_social_scoring"] * 2):
            with self.subTest(selected=selected):
                form = RiskQuestionnaireForm(answers(prohibited_practices=selected))
                self.assertFalse(form.is_valid())
                self.assertIn("prohibited_practices", form.errors)
