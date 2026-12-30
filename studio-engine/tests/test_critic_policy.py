from __future__ import annotations

import copy

from studio_engine.critic.schema import enforce_critic_policy, validate_verdict_json

SAMPLE_VERDICT = {
    "decision": "retry_video",
    "defect_origin": "motion",
    "drift_score": 0.312,
    "dimension_scores": {
        "identity_settei": 0.35,
        "outfit_prop": 0.42,
        "anatomy_temporal": 0.12,
        "style_palette": 0.18,
        "keyframe_lock": 0.20,
    },
    "anchor_checks": [
        {
            "anchor": "torn left cuff",
            "status": "pass",
            "observed_timestamps": [1.5, 4.2, 7.5, 9.6],
            "note": "Visible and consistent across all sampled frames.",
        },
        {
            "anchor": "silver ear stud",
            "status": "missing",
            "observed_timestamps": [7.5, 9.6],
            "note": "Present in KEYFRAME_START and t=1.5s, disappears after character lifts gaze.",
        },
    ],
    "findings": [
        {
            "category": "prop",
            "severity": "major",
            "timestamp_sec": 1.5,
            "origin": "motion",
            "description": "Pocket watch lid starts open prematurely at 1.5s.",
        },
        {
            "category": "identity",
            "severity": "critical",
            "timestamp_sec": 7.5,
            "origin": "motion",
            "description": "Matte silver ear stud vanishes on head tilt.",
        },
    ],
    "triggered_fallbacks": [],
    "patch_prompt_delta": "Keep the matte silver ear stud visible throughout the head lift.",
    "summary": "Keyframes are on-model, but mid-clip motion drops the ear stud and opens the watch early.",
}


def test_sample_verdict_matches_draft_2020_12_schema() -> None:
    validate_verdict_json(SAMPLE_VERDICT)


def test_policy_overrides_optimistic_approve_on_high_drift() -> None:
    raw = copy.deepcopy(SAMPLE_VERDICT)
    raw["decision"] = "approve"
    raw["defect_origin"] = "keyframe"
    raw["findings"] = [raw["findings"][0]]  # major only, no critical

    out = enforce_critic_policy(
        raw,
        qa_cfg={"max_drift_score": 0.25},
        fallback_triggers=["multi_char_occlusion"],
        model_name="test-critic",
    )
    # 0.35*0.35 + 0.42*0.25 + 0.12*0.20 + 0.18*0.15 + 0.20*0.05 = 0.2885 -> round(..., 3) = 0.288
    assert out["drift_score"] == 0.288
    assert out["decision"] == "regen_keyframe"
    assert len(out["findings"]) == 1
    assert len(out["findings_structured"]) == 1


def test_policy_overrides_approve_on_critical_finding() -> None:
    raw = copy.deepcopy(SAMPLE_VERDICT)
    raw["decision"] = "approve"
    raw["defect_origin"] = "motion"
    raw["dimension_scores"] = {k: 0.05 for k in raw["dimension_scores"]}

    out = enforce_critic_policy(
        raw,
        qa_cfg={"max_drift_score": 0.25},
        fallback_triggers=[],
        model_name="test-critic",
    )
    assert out["drift_score"] == 0.05
    assert out["decision"] == "retry_video"


def test_policy_routes_to_kling_4_0_on_matching_fallback_trigger() -> None:
    raw = copy.deepcopy(SAMPLE_VERDICT)
    raw["decision"] = "approve"
    raw["triggered_fallbacks"] = ["multi_char_occlusion"]

    out = enforce_critic_policy(
        raw,
        qa_cfg={"max_drift_score": 0.90},
        fallback_triggers=["multi_char_occlusion", "repeated_hand_prop_drift"],
        model_name="test-critic",
    )
    assert out["decision"] == "route_kling_4_0"

