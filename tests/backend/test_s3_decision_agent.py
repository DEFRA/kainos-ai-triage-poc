import json
import unittest
from unittest.mock import Mock, patch

from backend.src.decision.implementations.s3_decision_v2 import run_s3_decision
from backend.src.decision.implementations.s3_decision_v4 import run_s3_decision as run_s3_decision_v4
from backend.src.decision.tools.decision_review import parse_decision_review


DECISION_MODULE = "backend.src.decision.implementations.s3_decision_v2"
RESULT = {"outcome": "no_objection", "confidence": "High"}


class S3DecisionAgentTests(unittest.TestCase):
    def setUp(self):
        self.s3 = Mock()
        self.s3.put_object.return_value = {"VersionId": "version-1"}

    def test_stores_decision_under_prefix_and_returns_storage(self):
        with patch(f"{DECISION_MODULE}.run_decision_with_flags", return_value=dict(RESULT)) as decision:
            result = run_s3_decision(
                {"case_intake": {}},
                bucket="bucket",
                prefix="run-1/decision/",
                s3_client=self.s3,
            )

        decision.assert_called_once_with({"case_intake": {}})
        self.assertEqual(result["outcome"], "no_objection")
        self.assertEqual(result["storage"]["bucket"], "bucket")
        self.assertEqual(result["storage"]["key"], "run-1/decision/decision.json")
        self.s3.put_object.assert_called_once()

    def test_rejects_empty_bucket(self):
        with self.assertRaisesRegex(ValueError, "bucket"):
            run_s3_decision({}, bucket=" ", prefix="run-1/decision", s3_client=self.s3)

    def test_rejects_empty_prefix(self):
        with self.assertRaisesRegex(ValueError, "prefix"):
            run_s3_decision({}, bucket="bucket", prefix="/", s3_client=self.s3)

    def test_upload_failure_raises_runtime_error(self):
        self.s3.put_object.side_effect = RuntimeError("denied")
        with patch(f"{DECISION_MODULE}.run_decision_with_flags", return_value=dict(RESULT)):
            with self.assertRaisesRegex(RuntimeError, "decision result"):
                run_s3_decision({}, bucket="bucket", prefix="run-1/decision", s3_client=self.s3)


V4_MODULE = "backend.src.decision.implementations.s3_decision_v4"
RULE_RESULT = {"classification": "necessary", "confidence": "high", "checklist": [], "flags": []}
REVIEW = {
    "reason": "1k is met because Discharge was answered 1.",
    "opinion": {"agreement": "Disagree", "commentary": "The Discharge reason cites a mains sewer."},
}


class S3DecisionV4Tests(unittest.TestCase):
    def setUp(self):
        self.s3 = Mock()
        self.s3.put_object.return_value = {"VersionId": "version-1"}
        self.enterContext(patch(
            f"{V4_MODULE}.run_decision_with_strategic_solutions",
            side_effect=lambda stage_outputs: dict(RULE_RESULT),
        ))
        llm_class = self.enterContext(patch(f"{V4_MODULE}.LLMClient"))
        self.llm = llm_class.return_value.__enter__.return_value
        self.llm.config.provider = "bedrock"
        self.llm.config.model = "amazon.nova-pro-v1:0"

    def run_decision(self):
        return run_s3_decision_v4(
            {"case_intake": {}},
            proposal_summary={"value": "Change of use to a wedding venue"},
            model_config_path="nova.yaml",
            bucket="bucket",
            prefix="run-1/decision",
            s3_client=self.s3,
        )

    def test_review_is_added_without_changing_the_rule_decision(self):
        self.llm.generate.return_value = json.dumps(REVIEW)

        result = self.run_decision()

        self.assertEqual(
            {key: result[key] for key in RULE_RESULT}, RULE_RESULT,
        )
        self.assertEqual(result["reason"], REVIEW["reason"])
        self.assertEqual(result["opinion"], {
            "agreement": "disagree", "commentary": REVIEW["opinion"]["commentary"],
        })
        self.assertEqual(result["review_model"], {"provider": "bedrock", "model": "amazon.nova-pro-v1:0"})
        prompt = self.llm.generate.call_args.args[0]
        self.assertIn("Change of use to a wedding venue", prompt)
        self.assertIn('"classification": "necessary"', prompt)
        self.assertNotIn("review_model", prompt)
        self.assertEqual(
            self.s3.put_object.call_args.kwargs["Key"], "run-1/decision/decision.json"
        )

    def test_invalid_review_keeps_decision_and_uploads_raw_response(self):
        self.llm.generate.return_value = '{"reason": "Only a reason."}'

        result = self.run_decision()

        self.assertEqual(result["classification"], "necessary")
        self.assertIsNone(result["reason"])
        self.assertIsNone(result["opinion"])
        self.assertIn("must contain only 'reason' and 'opinion'", result["review_error"])
        self.assertIn(
            "s3://bucket/run-1/decision/decision-review-response.txt", result["review_error"]
        )
        uploaded_keys = [call.kwargs["Key"] for call in self.s3.put_object.call_args_list]
        self.assertEqual(uploaded_keys, [
            "run-1/decision/decision-review-response.txt", "run-1/decision/decision.json",
        ])

    def test_failed_model_call_keeps_decision_without_raw_response(self):
        self.llm.generate.side_effect = RuntimeError("Bedrock unavailable")

        result = self.run_decision()

        self.assertEqual(result["classification"], "necessary")
        self.assertIsNone(result["reason"])
        self.assertEqual(result["review_error"], "RuntimeError: Bedrock unavailable")
        self.assertEqual(self.s3.put_object.call_count, 1)


class DecisionReviewParsingTests(unittest.TestCase):
    def test_rejects_unknown_agreement_and_extra_keys(self):
        for review, message in (
            ({**REVIEW, "opinion": {**REVIEW["opinion"], "agreement": "partly"}}, "agreement"),
            ({**REVIEW, "classification": "unnecessary"}, "only 'reason' and 'opinion'"),
            ({**REVIEW, "reason": " "}, "reason"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    parse_decision_review(json.dumps(review))


if __name__ == "__main__":
    unittest.main()
