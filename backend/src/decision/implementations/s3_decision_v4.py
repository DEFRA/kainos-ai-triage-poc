"""S3 decision v4: v3 rules plus an LLM-written reason and advisory opinion (review_decision_v1.md).

The classification still comes only from the v3 rules. The model receives the proposal summary and
the rule decision, and returns a short `reason` and an `opinion` ({agreement, commentary}).
"""

from pathlib import Path
from typing import Any, Optional, Union

from backend.src.utilities.llm_client import LLMClient
from backend.src.utilities.s3_utils import (
    create_s3_client,
    put_object_with_metadata,
    upload_json_to_s3,
)
from ..tools.decision_review import build_decision_review_prompt, parse_decision_review
from ..tools.strategic_solution_decision import run_decision_with_strategic_solutions


_RESULT_NAME = "decision.json"
_REVIEW_RESPONSE_NAME = "decision-review-response.txt"
_REVIEW_DECISION_PROMPT = Path(__file__).parent.parent / "prompts" / "review_decision_v1.md"


def run_s3_decision(
    stage_outputs: dict,
    *,
    proposal_summary: object,
    model_config_path: Optional[Union[str, Path]],
    bucket: str,
    prefix: str,
    s3_client: Optional[Any] = None,
) -> dict:
    """Make the v3 rule decision, add the model's reason and opinion, and store it under an S3 run prefix.

    A failed review does not stop the stage: `reason` and `opinion` are null and
    `review_error` records why, with the raw response uploaded when there is one.
    """
    if not isinstance(bucket, str) or not bucket.strip():
        raise ValueError("bucket must be a non-empty string.")
    if not isinstance(prefix, str) or not prefix.strip().strip("/"):
        raise ValueError("prefix must be a non-empty S3 run prefix.")
    bucket = bucket.strip()
    prefix = prefix.strip().strip("/")

    if s3_client is None:
        s3_client = create_s3_client()

    result = run_decision_with_strategic_solutions(stage_outputs)

    print("[decision] Starting decision review.")
    review_prompt = build_decision_review_prompt(result, proposal_summary)
    response = None
    try:
        with LLMClient(model_config_path) as client:
            result["review_model"] = {
                "provider": client.config.provider,
                "model": client.config.model,
            }
            response = client.generate(
                review_prompt,
                system_prompt=_REVIEW_DECISION_PROMPT.read_text(encoding="utf-8"),
            )
        result.update(parse_decision_review(response))
        print(f"[decision] Completed decision review: {result['opinion']['agreement']}.")
    except Exception as error:
        # The rule decision stands without a review, so the failure is recorded rather than raised.
        review_error = f"{type(error).__name__}: {error}"
        if response is not None:
            response_key = f"{prefix}/{_REVIEW_RESPONSE_NAME}"
            try:
                put_object_with_metadata(s3_client, bucket, response_key, response.encode("utf-8"))
                review_error += f" Raw response artifact: s3://{bucket}/{response_key}."
            except Exception as upload_error:
                review_error += (
                    f" The raw response could not be uploaded: "
                    f"{type(upload_error).__name__}: {upload_error}"
                )
        result.update(reason=None, opinion=None, review_error=review_error)
        print(f"[decision] WARNING: Decision review failed; reason and opinion are null. {review_error}")

    # The stored file is the result without its storage location, which is added after upload.
    try:
        storage = upload_json_to_s3(
            s3_client, bucket, prefix, result, json_name=_RESULT_NAME
        )
    except Exception as error:
        raise RuntimeError(
            f"Could not upload decision result to s3://{bucket}/{prefix}/{_RESULT_NAME}."
        ) from error
    result["storage"] = storage
    return result
