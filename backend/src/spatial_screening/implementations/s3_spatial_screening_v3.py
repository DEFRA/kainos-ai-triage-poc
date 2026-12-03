"""S3 spatial screening v3: v2 with answer_irz_category_v3.md, which also judges whether each strategic solution applies.

The strategic-solution rules were inferred with GitHub Copilot from the evaluation runs.
"""

import json
from pathlib import Path
from typing import Any, Optional, Union

from backend.src.utilities.llm_client import LLMClient
from backend.src.utilities.s3_utils import (
	create_s3_client,
	put_object_with_metadata,
	upload_json_to_s3,
)
from ..tools.geospatial import intersect_polygon_with_layer
from ..tools.internal_irz_client import InternalIRZClient
from ..tools.utilities import (
	_BEST_AND_MOST_VERSATILE_LAND_DATA_SOURCE,
	_BEST_AND_MOST_VERSATILE_LAND_LAYER,
	_BUILT_UP_AREAS_DATA_SOURCE,
	_BUILT_UP_AREAS_LAYER,
	_DEFAULT_IMPLEMENTATION_CONFIG,
	_PROTECTED_LANDSCAPE_DATA_SOURCE,
	_PROTECTED_LANDSCAPE_LAYER,
	apply_human_review_flags,
	check_strategic_irz_codes,
	load_spatial_screening_settings,
	map_internal_irz_codes,
	parse_internal_irz_codes,
)
from ..tools.strategic_solution_answers import parse_irz_answers_with_strategic_solutions


_ANSWER_IRZ_CATEGORY_PROMPT = (
	Path(__file__).parent.parent / "prompts" / "answer_irz_category_v3.md"
)
_RESULT_NAME = "spatial_screening.json"


def run_s3_spatial_screening(
	polygon: list[list[float]],
	context: dict[str, object],
	model_config_path: Union[str, Path],
	*,
	bucket: str,
	prefix: str,
	s3_client: Optional[Any] = None,
	implementation_config_path: Optional[Union[str, Path]] = None,
) -> dict:
	"""Screen a BNG polygon, judge its strategic solutions and store the result under an S3 run prefix."""
	if not isinstance(bucket, str) or not bucket.strip():
		raise ValueError("bucket must be a non-empty string.")
	if not isinstance(prefix, str) or not prefix.strip().strip("/"):
		raise ValueError("prefix must be a non-empty S3 run prefix.")
	bucket = bucket.strip()
	prefix = prefix.strip().strip("/")

	implementation_config_path = (
		Path(implementation_config_path)
		if implementation_config_path is not None
		else _DEFAULT_IMPLEMENTATION_CONFIG
	)
	settings = load_spatial_screening_settings(implementation_config_path)
	human_review_threshold = settings["human_review_confidence_threshold"]
	urban_threshold = settings["urban_built_up_coverage_threshold_percent"]
	if s3_client is None:
		s3_client = create_s3_client()

	print("[spatial screening] Starting urban/rural check.")
	built_up_result = intersect_polygon_with_layer(
		_BUILT_UP_AREAS_DATA_SOURCE,
		_BUILT_UP_AREAS_LAYER,
		polygon,
		polygon_crs="EPSG:27700",
	)
	built_up_coverage = built_up_result["intersection_percentage"]
	urban_rural_check = {
		"classification": "urban" if built_up_coverage >= urban_threshold else "rural",
		"built_up_area_coverage_percentage": built_up_coverage,
		"threshold_percentage": urban_threshold,
		"source_layer": _BUILT_UP_AREAS_LAYER,
	}
	print(
		f"[spatial screening] Completed urban/rural check: "
		f"{urban_rural_check['classification']} "
		f"({built_up_coverage:.2f}% built-up coverage)."
	)

	print("[spatial screening] Starting Best and Most Versatile Land check.")
	best_and_most_versatile_land_result = intersect_polygon_with_layer(
		_BEST_AND_MOST_VERSATILE_LAND_DATA_SOURCE,
		_BEST_AND_MOST_VERSATILE_LAND_LAYER,
		polygon,
		polygon_crs="EPSG:27700",
		where="CAT2 IN (1, 2, 3)",
	)
	print(
		"[spatial screening] Completed Best and Most Versatile Land check: "
		f"intersects={best_and_most_versatile_land_result['intersects']}."
	)

	print("[spatial screening] Starting protected landscape check.")
	protected_landscape_result = intersect_polygon_with_layer(
		_PROTECTED_LANDSCAPE_DATA_SOURCE,
		_PROTECTED_LANDSCAPE_LAYER,
		polygon,
		polygon_crs="EPSG:27700",
	)
	print(
		"[spatial screening] Completed protected landscape check: "
		f"intersects={protected_landscape_result['intersects']}."
	)

	best_and_most_versatile_land_check = {
		"intersects": best_and_most_versatile_land_result["intersects"],
		"overlap_area_hectares": best_and_most_versatile_land_result["intersection_area_m2"] / 10000,
		"source_layer": _BEST_AND_MOST_VERSATILE_LAND_LAYER,
	}
	protected_landscape_check = {
		"intersects": protected_landscape_result["intersects"],
		"source_layer": _PROTECTED_LANDSCAPE_LAYER,
	}

	# Copy the context so the caller's consultation data is not changed by the spatial findings.
	model_context = dict(context)
	spatial_context = model_context.get("spatial_screening", {})
	if not isinstance(spatial_context, dict):
		raise ValueError("context['spatial_screening'] must be a mapping when provided.")
	model_context["spatial_screening"] = {
		**spatial_context,
		"settlement_type": urban_rural_check["classification"],
		"best_and_most_versatile_land": {
			"intersects": best_and_most_versatile_land_check["intersects"],
			"overlap_area_hectares": best_and_most_versatile_land_check["overlap_area_hectares"],
		},
	}

	print("[spatial screening] Starting internal IRZ link retrieval.")
	internal_link = InternalIRZClient(
		config_path=implementation_config_path
	).get_internal_link(polygon)
	print("[spatial screening] Completed internal IRZ link retrieval.")
	irz_codes = parse_internal_irz_codes(internal_link)
	categories = map_internal_irz_codes(irz_codes)
	strategic_solutions = check_strategic_irz_codes(irz_codes)
	print(
		f"[spatial screening] Completed IRZ code mapping: "
		f"{len(irz_codes)} records, {len(categories)} categories, "
		f"{len(strategic_solutions)} strategic solutions."
	)

	user_prompt = (
		"IRZ development categories and available options:\n"
		+ json.dumps(categories, ensure_ascii=False, indent=2)
		+ "\n\nStrategic solutions:\n"
		+ json.dumps([
			{"gis_ref": str(solution["gis_ref"]), "guidance": solution["guidance"]}
			for solution in strategic_solutions
		], ensure_ascii=False, indent=2)
		+ "\n\nConsultation context:\n"
		+ json.dumps(model_context, ensure_ascii=False, indent=2)
	)
	system_prompt = _ANSWER_IRZ_CATEGORY_PROMPT.read_text(encoding="utf-8")
	print("[spatial screening] Starting IRZ category answer generation.")
	with LLMClient(model_config_path) as intelligence:
		response = intelligence.generate(user_prompt, system_prompt=system_prompt)
		provider = intelligence.config.provider
		model = intelligence.config.model
	print("[spatial screening] Completed IRZ category answer generation.")

	print("[spatial screening] Starting IRZ answer validation.")
	try:
		answers, strategic_solution_answers = parse_irz_answers_with_strategic_solutions(
			response, categories, strategic_solutions
		)
	except ValueError as error:
		response_name = "spatial-screening-response.txt"
		response_key = f"{prefix}/{response_name}"
		try:
			put_object_with_metadata(
				s3_client, bucket, response_key, response.encode("utf-8"),
			)
		except Exception as upload_error:
			raise ExceptionGroup(
				"Spatial answer validation failed and its raw response could not be uploaded.",
				[error, upload_error],
			) from None
		raise ValueError(
			f"Could not use the spatial model response: {error} "
			f"Raw response artifact: s3://{bucket}/{response_key}."
		) from error
	human_review_required = apply_human_review_flags(answers, human_review_threshold)
	human_review_required = apply_human_review_flags(
		strategic_solution_answers, human_review_threshold
	) or human_review_required
	document_screening = context.get("document_screening")
	if isinstance(document_screening, dict):
		completeness = document_screening.get("screening_completeness")
		if isinstance(completeness, dict) and completeness.get("incomplete_development_fields"):
			human_review_required = True
	print(
		f"[spatial screening] Completed IRZ answer validation: "
		f"{len(answers)} answers, "
		f"{len(strategic_solution_answers)} strategic solution answers, "
		f"human review required={human_review_required}."
	)

	result = {
		"polygon": polygon,
		"internal_link": internal_link,
		"irz_codes": irz_codes,
		"categories": categories,
		"strategic_solutions": strategic_solutions,
		"is_strategic_consultation": bool(strategic_solutions),
		"geospatial_checks": {
			"urban_rural": urban_rural_check,
			"best_and_most_versatile_land": best_and_most_versatile_land_check,
			"protected_landscape_impact_risk_zones": protected_landscape_check,
		},
		"answers": answers,
		"strategic_solution_answers": strategic_solution_answers,
		"human_review_confidence_threshold": human_review_threshold,
		"human_review_required": human_review_required,
		"provider": provider,
		"model": model,
		"response": response,
	}

	# The stored file is the result without its storage location, which is added after upload.
	try:
		storage = upload_json_to_s3(
			s3_client, bucket, prefix, result, json_name=_RESULT_NAME
		)
	except Exception as error:
		raise RuntimeError(
			f"Could not upload spatial screening result to s3://{bucket}/{prefix}/{_RESULT_NAME}."
		) from error
	result["storage"] = storage
	return result
