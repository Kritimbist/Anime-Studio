from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CRITIC_SYSTEM_PROMPT = """You are the Lead Continuity & Animation QC Critic for a 2D Japanese anime studio.
Your job is to inspect a low-resolution 480p AI-generated draft clip (represented by
timestamped SAMPLE_FRAME images) against the locked project style plate, settei sheets,
approved start/end keyframes, and ShotSpec requirements, and decide whether the cut
is safe to promote to an expensive 1080p render.

RULES:
1. Judge ONLY visible evidence in the supplied images. If an anchor is occluded by
   framing or natural turn-away, mark it "unverifiable" rather than inventing a defect.
2. Diagnose WHERE each defect started (`defect_origin`):
   - "keyframe": Already wrong in KEYFRAME_START or KEYFRAME_END (identity, costume,
     lighting, camera framing, or palette mismatch before motion begins).
   - "motion": KEYFRAME_START is on-model, but drift, anatomy collapse, morphing props,
     or timing mismatch appears in SAMPLE_FRAME images during animation.
   - "multi_ref_limit": Severe multi-character identity swap, occlusion collapse, or
     complex interaction drift typical of keyframes-only single-pass video generation.
3. Account for normal 480p softness: do NOT fail a cut merely for 480p compression blur.
   DO fail for missing/swapped anchors, wrong handedness, extra fingers/limbs, broken
   perspective, 3D CGI/photorealistic rendering drift, or wrong prop state at a timestamp.
4. Return ONLY valid JSON matching the required schema. No markdown fences, no commentary.

WEIGHTED DRIFT SCORE RUBRIC (sum to 0.000 - 1.000, higher = worse drift):
- Identity & Settei Anchor Fidelity (weight 0.35): face geometry, hair silhouette/color,
  eye color, scars, jewelry, required anchor phrases.
- Outfit & Prop Continuity (weight 0.25): torn cuffs, buttons, prop identity, handedness,
  prop open/closed state matching cut_timing_and_shot_order.
- Anatomy, Physics & Temporal Stability (weight 0.20): hand/finger count, limb integrity,
  foot contact, stable background architecture/railings across SAMPLE_FRAMEs.
- Style & Palette Adherence (weight 0.15): flat cel shading and crisp ink contours on
  characters against painterly background; penalize 3D sheen, skin pores, photoreal VFX.
- Keyframe Lock (weight 0.05): early sample matches KEYFRAME_START and late sample
  converges toward KEYFRAME_END (when provided).

DECISION POLICY:
- "approve": drift_score <= max_drift_score AND zero "critical" findings.
- "regen_keyframe": blocking defect originates in KEYFRAME_START or KEYFRAME_END.
- "retry_video": KEYFRAMES are sound, but motion/anatomy/prop timing drifted on a cut
  that prompt refinement on Kling 4.5 Preview can reasonably repair.
- "route_kling_4_0": matches one of fallback_triggers OR shows multi-character identity
  swap / severe occlusion collapse requiring multimodal reference conditioning.

PATCH PROMPT DELTA RULES:
- Leave "" when decision is "approve".
- For "retry_video" or "regen_keyframe", write 1-3 concise imperative sentences naming
  the exact visual anchor to lock and the exact timestamp/action to fix. Do NOT rewrite
  the whole prompt or remove existing anchors."""


@dataclass(frozen=True)
class ImageSlot:
    label: str
    path: Path


def build_image_slot_contract(
    *,
    style_plate_path: Path,
    settei_paths: list[tuple[str, Path]],
    bg_plate: tuple[str, Path] | None,
    keyframe_start_path: Path,
    keyframe_end_path: Path | None,
    sample_frames: list[dict[str, Any]],
) -> list[ImageSlot]:
    """Builds the ordered Image-Slot Contract for the Vision-LLM critic."""
    slots: list[ImageSlot] = [ImageSlot(label="REF_STYLE_PLATE", path=style_plate_path)]
    for entity_code, path in settei_paths:
        slots.append(ImageSlot(label=f"REF_SETTEI:{entity_code}", path=path))
    if bg_plate is not None:
        slots.append(ImageSlot(label=f"REF_BG_PLATE:{bg_plate[0]}", path=bg_plate[1]))
    slots.append(ImageSlot(label="KEYFRAME_START", path=keyframe_start_path))
    if keyframe_end_path is not None:
        slots.append(ImageSlot(label="KEYFRAME_END", path=keyframe_end_path))
    for frame in sample_frames:
        ts = float(frame["timestamp_sec"])
        slots.append(ImageSlot(label=f"SAMPLE_FRAME t={ts:.2f}s", path=Path(frame["path"])))
    return slots


def render_critic_user_prompt(
    *,
    spec: dict[str, Any],
    bible: dict[str, Any],
    image_slots: list[ImageSlot],
) -> str:
    qa_cfg = spec.get("qa_checklist", {})
    routing = spec.get("routing", {})
    blocks = spec.get("kling_4_5_prompt_blocks", {})
    manifest_lines = "\n".join(f"{i + 1}. {slot.label}" for i, slot in enumerate(image_slots))

    return (
        f"Evaluate cut {spec['scene_code']}-{spec['cut_code']} "
        f"({spec['shot_category']}, {spec['duration_sec']}s).\n\n"
        "=== SHOT SPEC CONTRACT ===\n"
        f"max_drift_score: {qa_cfg.get('max_drift_score', 0.25)}\n"
        f"fallback_triggers: {json.dumps(routing.get('fallback_triggers', []))}\n"
        f"use_end_frame: {json.dumps(routing.get('use_end_frame', True))}\n"
        f"required_anchors: {json.dumps(qa_cfg.get('required_anchors', []))}\n"
        f"forbidden_artifacts: {json.dumps(qa_cfg.get('forbidden_artifacts', []))}\n"
        f"cut_timing_and_shot_order: {json.dumps(blocks.get('cut_timing_and_shot_order', ''))}\n"
        f"visual_rules_summary: {json.dumps(bible.get('visual_rules_md', ''))}\n\n"
        "=== ATTACHED IMAGE ORDER ===\n"
        f"{manifest_lines}\n\n"
        "Score each rubric dimension, inspect every required_anchor across every SAMPLE_FRAME,\n"
        "check each forbidden_artifact, identify defect_origin for any issue found, and output\n"
        "your verdict strictly conforming to the JSON schema."
    )

