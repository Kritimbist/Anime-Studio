from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator

RUBRIC_WEIGHTS = {
    "identity_settei": 0.35,
    "outfit_prop": 0.25,
    "anatomy_temporal": 0.20,
    "style_palette": 0.15,
    "keyframe_lock": 0.05,
}

CONTINUITY_CRITIC_VERDICT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "ContinuityCriticVerdict",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "decision",
        "defect_origin",
        "drift_score",
        "dimension_scores",
        "anchor_checks",
        "findings",
        "triggered_fallbacks",
        "patch_prompt_delta",
        "summary",
    ],
    "properties": {
        "decision": {
            "type": "string",
            "enum": ["approve", "retry_video", "regen_keyframe", "route_kling_4_0"],
        },
        "defect_origin": {
            "type": "string",
            "enum": ["none", "keyframe", "motion", "multi_ref_limit"],
        },
        "drift_score": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "dimension_scores": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "identity_settei",
                "outfit_prop",
                "anatomy_temporal",
                "style_palette",
                "keyframe_lock",
            ],
            "properties": {
                "identity_settei": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "outfit_prop": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "anatomy_temporal": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "style_palette": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "keyframe_lock": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            },
        },
        "anchor_checks": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["anchor", "status", "observed_timestamps", "note"],
                "properties": {
                    "anchor": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["pass", "drift", "missing", "unverifiable"],
                    },
                    "observed_timestamps": {
                        "type": "array",
                        "items": {"type": "number", "minimum": 0.0},
                    },
                    "note": {"type": "string"},
                },
            },
        },
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["category", "severity", "timestamp_sec", "origin", "description"],
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": [
                            "identity",
                            "outfit",
                            "prop",
                            "anatomy",
                            "timing",
                            "architecture",
                            "style",
                            "keyframe_lock",
                        ],
                    },
                    "severity": {
                        "type": "string",
                        "enum": ["info", "minor", "major", "critical"],
                    },
                    "timestamp_sec": {"type": ["number", "null"], "minimum": 0.0},
                    "origin": {
                        "type": "string",
                        "enum": ["keyframe", "motion", "multi_ref_limit"],
                    },
                    "description": {"type": "string"},
                },
            },
        },
        "triggered_fallbacks": {"type": "array", "items": {"type": "string"}},
        "patch_prompt_delta": {"type": "string", "maxLength": 600},
        "summary": {"type": "string", "maxLength": 300},
    },
}

_VALIDATOR = Draft202012Validator(CONTINUITY_CRITIC_VERDICT_SCHEMA)


def validate_verdict_json(raw_verdict: dict[str, Any]) -> None:
    _VALIDATOR.validate(raw_verdict)


def enforce_critic_policy(
    raw_verdict: dict[str, Any],
    *,
    qa_cfg: dict[str, Any],
    fallback_triggers: list[str],
    model_name: str,
) -> dict[str, Any]:
    validate_verdict_json(raw_verdict)
    dims = raw_verdict["dimension_scores"]
    computed_drift = round(
        sum(float(dims[k]) * w for k, w in RUBRIC_WEIGHTS.items()),
        3,
    )
    max_drift = float(qa_cfg.get("max_drift_score", 0.25))
    findings = raw_verdict.get("findings", [])
    has_critical = any(f.get("severity") == "critical" for f in findings)
    matched_triggers = [
        t for t in raw_verdict.get("triggered_fallbacks", []) if t in set(fallback_triggers)
    ]

    decision = raw_verdict["decision"]
    origin = raw_verdict.get("defect_origin", "none")

    # Enforce hard routing overrides regardless of LLM label
    if matched_triggers:
        decision = "route_kling_4_0"
    elif (computed_drift > max_drift or has_critical) and decision == "approve":
        if origin == "keyframe":
            decision = "regen_keyframe"
        elif origin == "multi_ref_limit":
            decision = "route_kling_4_0"
        else:
            decision = "retry_video"

    return {
        "model": model_name,
        "decision": decision,
        "drift_score": computed_drift,
        "findings": [
            f"[{f['severity'].upper()}][t={f['timestamp_sec']}s] {f['description']}"
            for f in findings
        ],
        "findings_structured": findings,
        "patch_prompt_delta": (
            "" if decision == "approve" else raw_verdict.get("patch_prompt_delta", "").strip()
        ),
    }

