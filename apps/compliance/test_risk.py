"""Testy kryteriów akceptacji klasyfikatora IAP-16 (IAP-131)."""

from unittest import TestCase

from apps.compliance.risk import RiskAnswersError, classify_risk


def answers(*, prohibited=None, product="regulated_safety_product_no", high=None, transparency=None):
    return {
        "prohibited_practices": prohibited or ["prohibited_none"],
        "regulated_safety_product": product,
        "high_risk_uses": high or ["high_use_none"],
        "transparency_uses": transparency or ["transparency_none"],
    }


class RiskClassificationTests(TestCase):
    def test_each_risk_level(self):
        cases = [
            (answers(prohibited=["prohibited_social_scoring"]), "UNACCEPTABLE"),
            (answers(high=["high_personal_credit_assessment"]), "HIGH"),
            (answers(product="regulated_safety_product_yes"), "HIGH"),
            (answers(transparency=["transparency_deepfake_disclosure"]), "LIMITED"),
            (answers(), "MINIMAL"),
        ]
        for selected, expected in cases:
            with self.subTest(expected=expected, selected=selected):
                self.assertEqual(classify_risk(selected), expected)

    def test_prohibited_use_wins_over_high_and_transparency(self):
        selected = answers(
            prohibited=["prohibited_social_scoring"],
            product="regulated_safety_product_yes",
            high=["high_recruitment_and_selection"],
            transparency=["transparency_nonobvious_ai_interaction"],
        )
        self.assertEqual(classify_risk(selected), "UNACCEPTABLE")

    def test_high_wins_over_transparency(self):
        selected = answers(
            high=["high_emotion_recognition"],
            transparency=["transparency_biometric_categorisation_or_emotion_recognition"],
        )
        self.assertEqual(classify_risk(selected), "HIGH")

    def test_missing_answer_is_rejected_even_with_prohibited_use(self):
        selected = answers(prohibited=["prohibited_social_scoring"])
        selected["transparency_uses"] = []
        with self.assertRaises(RiskAnswersError):
            classify_risk(selected)

    def test_conflicting_none_and_selected_answer_is_rejected(self):
        selected = answers(high=["high_use_none", "high_personal_credit_assessment"])
        with self.assertRaises(RiskAnswersError):
            classify_risk(selected)

    def test_duplicate_and_unknown_answers_are_rejected(self):
        for prohibited in (
            ["prohibited_social_scoring", "prohibited_social_scoring"],
            ["prohibited_unknown"],
        ):
            with self.subTest(prohibited=prohibited):
                with self.assertRaises(RiskAnswersError):
                    classify_risk(answers(prohibited=prohibited))

    def test_missing_and_unknown_blocks_are_rejected(self):
        selected = answers()
        del selected["high_risk_uses"]
        with self.assertRaises(RiskAnswersError):
            classify_risk(selected)
        selected = answers()
        selected["other"] = "value"
        with self.assertRaises(RiskAnswersError):
            classify_risk(selected)

    def test_wrong_answer_types_are_rejected(self):
        selected = answers()
        selected["regulated_safety_product"] = ["regulated_safety_product_yes"]
        with self.assertRaises(RiskAnswersError):
            classify_risk(selected)
        selected = answers()
        selected["prohibited_practices"] = "prohibited_none"
        with self.assertRaises(RiskAnswersError):
            classify_risk(selected)
