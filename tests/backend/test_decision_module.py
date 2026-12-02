import copy
import unittest

from backend.src.decision.implementations.decision_module import run_decision
from backend.src.decision.tools.flagged_decision import run_decision_with_flags
from backend.src.decision.tools.strategic_solution_decision import (
    run_decision_with_strategic_solutions,
)


class DecisionModuleTests(unittest.TestCase):
    def setUp(self):
        intake_signal = {
            "classification": "no_signal",
            "confidence": "high",
            "reason": "No positive signal identified.",
            "evidence": [{"source": "consultation email", "quote": "Proposal description"}],
        }
        document_signal = {
            "classification": "no_signal",
            "confidence": "high",
            "reason": "No positive signal identified in the documents.",
            "evidence": [{
                "document_id": "APP-1",
                "page": 2,
                "quote": "Proposal description",
            }],
        }
        self.inputs = {
            "case_intake": {
                field: copy.deepcopy(intake_signal) for field in (
                    "eia_screening", "eia_scoping", "conditions",
                    "pre_application", "prior_approval", "minerals_waste_existing",
                    "minerals_waste_new",
                )
            },
            "document_screening": {
                field: copy.deepcopy(document_signal)
                for field in ("amendment", "minerals_waste_existing", "minerals_waste_new")
            },
            "spatial_screening": {
                "best_and_most_versatile_land": {
                    "intersects": False, "overlap_area_hectares": 0,
                },
                "answers": [
                    {
                        "category": category, "value": 0, "text": "Not applicable",
                        "confidence": "High", "reason": "Development is not applicable.",
                        "evidence": [{"source": "planning statement", "quote": "Housing"}],
                    }
                    for category in ("All Consultations", "Residential")
                ],
            },
        }

    def test_all_no_returns_unnecessary_without_reasoning_or_mutation(self):
        original = copy.deepcopy(self.inputs)
        result = run_decision(self.inputs)
        self.assertEqual(set(result), {"classification", "confidence", "checklist"})
        self.assertEqual(result["classification"], "unnecessary")
        self.assertEqual(result["confidence"], "high")
        self.assertEqual([item["guidance_id"] for item in result["checklist"]], [
            "1b", "1c", "1d", "1e", "1f", "1g", "1h", "1i", "1j", "1k",
        ])
        self.assertTrue(all(item["answer"] is False for item in result["checklist"]))
        self.assertEqual(self.inputs, original)

    def test_each_signal_can_independently_trigger_its_rule(self):
        for stage in ("case_intake", "document_screening"):
            for field in self.inputs[stage]:
                with self.subTest(stage=stage, field=field):
                    inputs = copy.deepcopy(self.inputs)
                    inputs[stage][field]["classification"] = "yes"
                    result = run_decision(inputs)
                    self.assertEqual(result["classification"], "necessary")
                    self.assertEqual(sum(item["answer"] for item in result["checklist"]), 1)

    def test_land_threshold_and_intersection(self):
        for intersects, area, expected in (
            (True, 19.9, False), (True, 20, False), (True, 20.1, True), (False, 23.4, False),
        ):
            with self.subTest(intersects=intersects, area=area):
                self.inputs["spatial_screening"]["best_and_most_versatile_land"].update(
                    intersects=intersects, overlap_area_hectares=area
                )
                result = run_decision(self.inputs)
                self.assertEqual(result["checklist"][7]["answer"], expected)
                self.assertEqual(result["checklist"][7]["confidence"], "high")

    def test_irz_values_control_answers_not_text(self):
        for category_index, value, expected_designation in ((0, 1, True), (0, 2, False), (1, 6, False)):
            with self.subTest(category_index=category_index, value=value):
                inputs = copy.deepcopy(self.inputs)
                inputs["spatial_screening"]["answers"][category_index]["value"] = value
                result = run_decision(inputs)
                self.assertEqual(result["checklist"][8]["answer"], expected_designation)
                self.assertTrue(result["checklist"][9]["answer"])

    def test_metadata_is_preserved_and_irz_metadata_is_normalized(self):
        result = run_decision(self.inputs)
        signal_item = result["checklist"][0]
        self.assertIn("No positive signal identified.", signal_item["reason"])
        self.assertEqual(signal_item["confidence"], "high")
        self.assertEqual(signal_item["evidence"][0], {
            "stage": "case_intake",
            "evidence": {"source": "consultation email", "quote": "Proposal description"},
        })
        irz_item = result["checklist"][-1]
        self.assertEqual(irz_item["confidence"], "high")
        self.assertEqual(irz_item["evidence"][0], {
            "stage": "spatial_screening",
            "finding": "All Consultations",
            "evidence": {"source": "planning statement", "quote": "Housing"},
        })
        # Each IRZ answer keeps its category, value, option text and confidence in 1k.
        self.assertIn(
            "spatial_screening: Residential: value 0 (Not applicable), high confidence. "
            "Development is not applicable.",
            irz_item["reason"].splitlines(),
        )
        document_item = next(
            item for item in result["checklist"] if item["guidance_id"] == "1c"
        )
        self.assertEqual(document_item["evidence"][0], {
            "stage": "document_screening",
            "evidence": {
                "document_id": "APP-1",
                "page": 2,
                "quote": "Proposal description",
            },
        })

    def test_item_confidence_does_not_change_classification(self):
        self.inputs["case_intake"]["eia_screening"].update(classification="yes", confidence="low")
        result = run_decision(self.inputs)
        self.assertEqual(result["classification"], "necessary")
        self.assertEqual(result["checklist"][0]["confidence"], "low")

    def test_multi_signal_confidence_follows_or_logic(self):
        rules = (
            ("1b", ("case_intake", "eia_screening"), ("case_intake", "eia_scoping")),
            ("1g", ("case_intake", "minerals_waste_existing"), ("document_screening", "minerals_waste_existing")),
            ("1h", ("case_intake", "minerals_waste_new"), ("document_screening", "minerals_waste_new")),
        )
        cases = (
            (True, "high", False, "low", "high"),
            (False, "low", True, "high", "high"),
            (True, "low", False, "high", "low"),
            (True, "medium", True, "high", "high"),
            (False, "high", False, "low", "low"),
            (False, "high", False, "medium", "medium"),
            (True, "medium", False, None, "medium"),
            (True, None, True, "medium", "medium"),
            (True, None, False, "high", None),
            (False, None, False, "high", "high"),
        )
        for guidance_id, first, second in rules:
            for first_yes, first_confidence, second_yes, second_confidence, expected in cases:
                with self.subTest(guidance_id=guidance_id, case=(first_yes, first_confidence, second_yes, second_confidence)):
                    inputs = copy.deepcopy(self.inputs)
                    for (stage, field), positive, confidence in (
                        (first, first_yes, first_confidence),
                        (second, second_yes, second_confidence),
                    ):
                        inputs[stage][field].update(
                            classification="yes" if positive else "no_signal", confidence=confidence
                        )
                    result = run_decision(inputs)
                    item = next(item for item in result["checklist"] if item["guidance_id"] == guidance_id)
                    self.assertEqual(item["answer"], first_yes or second_yes)
                    self.assertEqual(item["confidence"], expected)
                    self.assertEqual(set(item), {"guidance_id", "answer", "confidence", "reason", "evidence"})

    def test_irz_confidence_follows_or_logic(self):
        cases = (
            (0, "High", 1, "Low", "low"),
            (1, "High", 0, "Low", "high"),
            (1, "Low", 2, "Medium", "medium"),
            (0, "High", 0, "Low", "low"),
            (0, "High", 0, None, "high"),
            (1, "High", 0, None, "high"),
            (1, None, 2, "Medium", "medium"),
            (0, "High", 2, None, None),
        )
        for first_value, first_confidence, second_value, second_confidence, expected in cases:
            with self.subTest(case=(first_value, first_confidence, second_value, second_confidence)):
                inputs = copy.deepcopy(self.inputs)
                answers = inputs["spatial_screening"]["answers"]
                answers[0].update(value=first_value, confidence=first_confidence)
                answers[1].update(value=second_value, confidence=second_confidence)
                result = run_decision(inputs)
                self.assertEqual(result["checklist"][-1]["confidence"], expected)
                self.assertEqual(result["checklist"][-2]["confidence"], first_confidence.lower() if first_confidence else None)

    def test_necessary_confidence_uses_strongest_positive_item(self):
        self.inputs["document_screening"]["amendment"].update(classification="yes", confidence="low")
        self.inputs["case_intake"]["conditions"].update(classification="yes", confidence="medium")
        self.inputs["spatial_screening"]["best_and_most_versatile_land"].update(
            intersects=True, overlap_area_hectares=23.4
        )
        result = run_decision(self.inputs)
        self.assertEqual(result["classification"], "necessary")
        self.assertEqual(result["confidence"], "high")
        self.inputs["case_intake"]["conditions"]["confidence"] = "high"
        self.assertEqual(run_decision(self.inputs)["confidence"], "high")

    def test_unnecessary_confidence_uses_weakest_negative_item(self):
        self.inputs["spatial_screening"]["best_and_most_versatile_land"]["confidence"] = "high"
        for confidence in ("high", "medium", "low", None):
            with self.subTest(confidence=confidence):
                self.inputs["case_intake"]["conditions"]["confidence"] = confidence
                result = run_decision(self.inputs)
                self.assertEqual(result["classification"], "unnecessary")
                self.assertEqual(result["confidence"], confidence or "high")

    def test_land_confidence_defaults_to_high_for_calculated_result(self):
        land = self.inputs["spatial_screening"]["best_and_most_versatile_land"]
        land.update(intersects=True, overlap_area_hectares=23.4)
        result = run_decision(self.inputs)
        self.assertEqual(result["classification"], "necessary")
        self.assertEqual(result["checklist"][7]["confidence"], "high")
        self.assertEqual(result["confidence"], "high")
        land["confidence"] = "medium"
        result = run_decision(self.inputs)
        self.assertEqual(result["checklist"][7]["confidence"], "medium")
        self.assertEqual(result["confidence"], "medium")

    def test_invalid_or_missing_signal_is_an_error(self):
        for invalid in (None, {}, {"classification": "unknown"}, {"classification": True}):
            with self.subTest(invalid=invalid):
                self.inputs["document_screening"]["amendment"] = invalid
                with self.assertRaises(ValueError):
                    run_decision(self.inputs)
        del self.inputs["document_screening"]["amendment"]
        with self.assertRaises(ValueError):
            run_decision(self.inputs)

    def test_invalid_area_is_an_error(self):
        for area in (None, "23", True, -1, float("nan"), float("inf")):
            with self.subTest(area=area):
                self.inputs["spatial_screening"]["best_and_most_versatile_land"]["overlap_area_hectares"] = area
                with self.assertRaises(ValueError):
                    run_decision(self.inputs)

    def test_invalid_irz_value_is_an_error(self):
        for value in (None, "unknown", "0", True, -1, 1.5):
            with self.subTest(value=value):
                self.inputs["spatial_screening"]["answers"][0]["value"] = value
                with self.assertRaises(ValueError):
                    run_decision(self.inputs)

    def test_empty_duplicate_or_missing_all_consultations_is_an_error(self):
        answers = self.inputs["spatial_screening"]["answers"]
        for invalid in (None, [], [answers[1]], [answers[0], answers[0]]):
            with self.subTest(invalid=invalid):
                self.inputs["spatial_screening"]["answers"] = invalid
                with self.assertRaises(ValueError):
                    run_decision(self.inputs)

    def test_invalid_metadata_is_an_error(self):
        for field, value in (("confidence", "certain"), ("reason", None), ("evidence", [None])):
            with self.subTest(field=field):
                inputs = copy.deepcopy(self.inputs)
                inputs["document_screening"]["amendment"][field] = value
                with self.assertRaises(ValueError):
                    run_decision(inputs)


class FlaggedDecisionTests(unittest.TestCase):
    setUp = DecisionModuleTests.setUp

    def test_flags_do_not_change_classification(self):
        self.inputs["document_screening"]["amendment"]["classification"] = "yes"
        self.inputs["case_intake"]["conditions"]["classification"] = "yes"
        self.inputs["case_intake"]["pre_application"]["classification"] = "yes"
        original = copy.deepcopy(self.inputs)

        result = run_decision_with_flags(self.inputs)

        self.assertEqual(result["classification"], "unnecessary")
        self.assertEqual([item["guidance_id"] for item in result["checklist"]], [
            "1b", "1f", "1g", "1h", "1i", "1j", "1k",
        ])
        self.assertEqual([(item["guidance_id"], item["answer"]) for item in result["flags"]], [
            ("1c", True), ("1d", True), ("1e", True),
        ])
        self.assertEqual(result["flags"][0]["evidence"][0]["stage"], "document_screening")
        self.assertEqual(self.inputs, original)

    def test_deciding_items_still_make_it_necessary(self):
        self.inputs["case_intake"]["prior_approval"]["classification"] = "yes"
        self.inputs["case_intake"]["conditions"]["classification"] = "yes"

        result = run_decision_with_flags(self.inputs)

        self.assertEqual(result["classification"], "necessary")
        self.assertEqual(result["confidence"], "high")

    def test_unclear_flag_is_recorded(self):
        self.inputs["case_intake"]["conditions"]["classification"] = "unclear"

        result = run_decision_with_flags(self.inputs)

        conditions = result["flags"][1]
        self.assertEqual(conditions["guidance_id"], "1d")
        self.assertFalse(conditions["answer"])
        self.assertTrue(conditions["unclear"])
        self.assertEqual(result["classification"], "unnecessary")

    def test_unclear_deciding_signal_is_still_rejected(self):
        self.inputs["case_intake"]["prior_approval"]["classification"] = "unclear"

        with self.assertRaisesRegex(ValueError, "prior_approval"):
            run_decision_with_flags(self.inputs)


class StrategicSolutionDecisionTests(unittest.TestCase):
    setUp = DecisionModuleTests.setUp

    def _strategic_solution(self, applies, confidence="High"):
        return {
            "gis_ref": "21401", "applies": applies, "confidence": confidence,
            "reason": "One new dwelling is proposed.",
            "evidence": [{"source": "case_data.proposal_description", "quote": "Erection of dwelling"}],
        }

    def test_applying_strategic_solution_makes_1k_yes(self):
        self.inputs["spatial_screening"]["strategic_solution_answers"] = [
            self._strategic_solution(True, "Medium"),
        ]

        result = run_decision_with_strategic_solutions(self.inputs)

        irz_item = result["checklist"][-1]
        self.assertEqual(irz_item["guidance_id"], "1k")
        self.assertTrue(irz_item["answer"])
        self.assertEqual(irz_item["confidence"], "medium")
        self.assertIn(
            "spatial_screening: Strategic solution 21401: applies yes, medium confidence. "
            "One new dwelling is proposed.",
            irz_item["reason"].splitlines(),
        )
        self.assertEqual(irz_item["evidence"][-1]["finding"], "Strategic solution 21401")
        self.assertEqual(irz_item["evidence"][-1]["evidence"]["quote"], "Erection of dwelling")
        self.assertEqual(result["classification"], "necessary")
        self.assertEqual(result["confidence"], "medium")
        self.assertEqual([item["guidance_id"] for item in result["flags"]], ["1c", "1d", "1e"])

    def test_strategic_solution_that_does_not_apply_keeps_unnecessary(self):
        self.inputs["spatial_screening"]["strategic_solution_answers"] = [
            self._strategic_solution(False, "Low"),
        ]

        result = run_decision_with_strategic_solutions(self.inputs)

        self.assertEqual(result["classification"], "unnecessary")
        self.assertFalse(result["checklist"][-1]["answer"])
        self.assertEqual(result["checklist"][-1]["confidence"], "low")

    def test_no_strategic_solutions_matches_flagged_decision(self):
        self.inputs["spatial_screening"]["strategic_solution_answers"] = []

        self.assertEqual(
            run_decision_with_strategic_solutions(self.inputs), run_decision_with_flags(self.inputs)
        )

    def test_missing_strategic_solution_answers_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "strategic_solution_answers"):
            run_decision_with_strategic_solutions(self.inputs)


if __name__ == "__main__":
    unittest.main()