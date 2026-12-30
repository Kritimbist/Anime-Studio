from __future__ import annotations

import re
from typing import Any, Protocol

from studio_engine.schemas.ekonte import CutShotSpec


class ScriptLLM(Protocol):
    def split_scenes(self, chapter_text: str, episode_title: str) -> list[dict[str, Any]]: ...

    def extract_settei(self, chapter_text: str, existing_codes: list[str]) -> list[dict[str, Any]]: ...

    def generate_ekonte(
        self,
        scene: dict[str, Any],
        bible: dict[str, Any],
        settei: list[dict[str, Any]],
        start_seq: int = 1,
    ) -> list[dict[str, Any]]: ...


def _next_code(prefix: str, existing_codes: set[str]) -> str:
    n = 1
    while f"{prefix}-{n:02d}" in existing_codes:
        n += 1
    code = f"{prefix}-{n:02d}"
    existing_codes.add(code)
    return code


class MockScriptLLM:
    """Deterministic $0 Text-LLM used when LLM_PROVIDER=mock or no API keys are configured."""

    def split_scenes(self, chapter_text: str, episode_title: str) -> list[dict[str, Any]]:
        paragraphs = [p.strip() for p in re.split(r"\n{2,}", chapter_text.strip()) if p.strip()]
        if not paragraphs:
            paragraphs = [f"Opening beat for {episode_title}."]

        # Group into 2–4 clean scenes
        target_count = min(max(1, (len(paragraphs) + 1) // 2), 4)
        bucket_size = max(1, (len(paragraphs) + target_count - 1) // target_count)
        scenes: list[dict[str, Any]] = []
        time_hints = ["Dusk", "Night", "Dawn", "Day"]
        loc_hints = ["INT. Classroom", "EXT. Rooftop", "EXT. Station", "INT. Hallway"]

        for idx in range(target_count):
            chunk = paragraphs[idx * bucket_size : (idx + 1) * bucket_size]
            if not chunk:
                continue
            excerpt = "\n\n".join(chunk)[:800]
            first_line = chunk[0].splitlines()[0][:60].strip(" #")
            scenes.append(
                {
                    "scene_code": f"S{idx + 1:02d}",
                    "seq_order": idx + 1,
                    "title": first_line or f"Scene {idx + 1}",
                    "summary_md": excerpt[:220] + ("..." if len(excerpt) > 220 else ""),
                    "source_excerpt_md": excerpt,
                    "location_hint": loc_hints[idx % len(loc_hints)],
                    "time_of_day": time_hints[idx % len(time_hints)],
                    "est_duration_sec": min(45, max(12, len(excerpt.split()) // 2)),
                }
            )
        return scenes

    def extract_settei(self, chapter_text: str, existing_codes: list[str]) -> list[dict[str, Any]]:
        used = set(existing_codes)
        lower = chapter_text.lower()
        candidates: list[dict[str, Any]] = [
            {
                "kind": "character",
                "entity_code": _next_code("CHR", used),
                "display_name": "Protagonist",
                "anchor_phrases": ["charcoal school blazer", "silver ear stud"],
                "voice_profile": {"speaker_tag": "CHR-01", "timbre": "calm baritone", "accent": "neutral"},
                "notes_md": "Extracted mock protagonist from script context.",
            },
            {
                "kind": "prop",
                "entity_code": _next_code("PRP", used),
                "display_name": "Pocket Watch" if "watch" in lower else "Key Prop",
                "anchor_phrases": ["rusted brass casing", "cracked glass face"],
                "voice_profile": None,
                "notes_md": "Recurring dramatic prop.",
            },
            {
                "kind": "environment",
                "entity_code": _next_code("ENV", used),
                "display_name": "Rainy Rooftop" if "rooftop" in lower else "Main Location",
                "anchor_phrases": ["wet concrete tiles", "chain-link fence"],
                "voice_profile": None,
                "notes_md": "Reusable painterly background plate.",
            },
        ]
        return candidates

    def generate_ekonte(
        self,
        scene: dict[str, Any],
        bible: dict[str, Any],
        settei: list[dict[str, Any]],
        start_seq: int = 1,
    ) -> list[dict[str, Any]]:
        scene_code = str(scene.get("scene_code") or "S01").upper()
        title = str(scene.get("title") or "Untitled Scene")
        summary = str(scene.get("summary_md") or title)
        visual_rules = (
            str(bible.get("visual_rules_md") or "").strip()
            or "2D hand-drawn anime cel shading, crisp ink linework, painterly textured background."
        )
        audio_rules = (
            str(bible.get("audio_rules_md") or "").strip()
            or "Natural ambient room tone, subtle score ducking under dialogue."
        )
        palette_mood = next(iter((bible.get("palette_json") or {}).keys()), "overcast_blue_dusk")
        style_plate_key = str(bible.get("style_plate_s3_key") or "bible/style_plate.png")

        chars = [e for e in settei if e.get("kind") == "character"][:2]
        props = [e for e in settei if e.get("kind") == "prop"][:2]
        envs = [e for e in settei if e.get("kind") == "environment"][:1]
        bg_code = envs[0]["entity_code"] if envs else None

        char_refs = []
        prop_refs = []
        anchor_lines: list[str] = []
        slot_idx = 2
        for c in chars:
            phrases = [str(p) for p in c.get("anchor_phrases", []) if str(p).strip()]
            char_refs.append(
                {
                    "entity_code": c["entity_code"],
                    "slot": f"@{slot_idx}",
                    "view_hint": "three_quarter",
                    "anchor_phrases": phrases,
                }
            )
            if phrases:
                anchor_lines.append(f"{c['display_name']}: " + ", ".join(phrases))
            slot_idx += 1
        for p in props:
            phrases = [str(ph) for ph in p.get("anchor_phrases", []) if str(ph).strip()]
            prop_refs.append(
                {
                    "entity_code": p["entity_code"],
                    "slot": f"@{slot_idx}",
                    "anchor_phrases": phrases,
                }
            )
            if phrases:
                anchor_lines.append(f"{p['display_name']}: " + ", ".join(phrases))
            slot_idx += 1

        anchor_text = "; ".join(anchor_lines) or "Keep character silhouette and costume consistent."
        required_anchors = [
            ph for r in [*char_refs, *prop_refs] for ph in r.get("anchor_phrases", [])
        ]

        raw_cuts = [
            {
                "scene_code": scene_code,
                "cut_code": f"C{start_seq:03d}",
                "seq_order": start_seq,
                "shot_category": "establishing",
                "duration_sec": 6,
                "continuity": {"mode": "independent", "depends_on_cut": None, "inherit_last_frame_as_start": False},
                "routing": {
                    "primary_model": "kling_4_5_preview",
                    "fallback_model": "kling_4_0",
                    "draft_resolution": "480p",
                    "final_resolution": "1080p",
                    "use_end_frame": False,
                    "render_mode": "still_ken_burns",
                    "motion_2d": {
                        "start_zoom": 1.0,
                        "end_zoom": 1.08,
                        "start_x": 0.5,
                        "start_y": 0.5,
                        "end_x": 0.5,
                        "end_y": 0.48,
                        "easing": "smoothstep",
                    },
                },
                "references": {
                    "style_plate_key": style_plate_key,
                    "palette_mood": palette_mood,
                    "bg_plate_code": bg_code,
                    "characters": char_refs[:1],
                    "props": [],
                },
                "keyframes": {
                    "aspect_ratio": "16:9",
                    "resolution": "2K",
                    "start_prompt": f"Wide establishing anime frame for {title}. {scene.get('location_hint', '')} at {scene.get('time_of_day', 'dusk')}.",
                    "end_prompt": None,
                },
                "kling_4_5_prompt_blocks": {
                    "medium_and_visual_rules": visual_rules,
                    "subject_and_prop_anchors": anchor_text,
                    "start_to_end_motion_and_camera": f"Slow push-in establishing {title}.",
                    "cut_timing_and_shot_order": "Single 6s locked establishing shot.",
                    "audio_dialogue_music_foley": f"{audio_rules} Ambient wind and distant city tone.",
                },
                "audio_and_dialogue": {"replace_audio_stem": False, "lines": [], "bgm_cue": "opening_theme_low", "foley_cues": ["wind"]},
                "post_process": {"target_size": "1920x1080", "container_fps": 24, "decimate_fps": 12, "hold_pattern": "on_twos", "target_lufs": -16.0},
                "qa_checklist": {"sample_timestamps_sec": [1.0, 3.0, 5.0], "required_anchors": required_anchors, "max_drift_score": 0.25, "forbidden_artifacts": ["extra limbs", "3D CGI sheen"]},
            },
            {
                "scene_code": scene_code,
                "cut_code": f"C{start_seq + 1:03d}",
                "seq_order": start_seq + 1,
                "shot_category": "dialogue",
                "duration_sec": 10,
                "continuity": {"mode": "independent", "depends_on_cut": None, "inherit_last_frame_as_start": False},
                "routing": {
                    "primary_model": "kling_4_5_preview",
                    "fallback_model": "kling_4_0",
                    "draft_resolution": "480p",
                    "final_resolution": "1080p",
                    "use_end_frame": True,
                    "render_mode": "kling_video",
                },
                "references": {
                    "style_plate_key": style_plate_key,
                    "palette_mood": palette_mood,
                    "bg_plate_code": bg_code,
                    "characters": char_refs,
                    "props": prop_refs,
                },
                "keyframes": {
                    "aspect_ratio": "16:9",
                    "resolution": "2K",
                    "start_prompt": f"Medium shot anime frame matching {title}: {summary[:160]}",
                    "end_prompt": f"Slight close-in at end of line for {title}, expressive eyes.",
                },
                "kling_4_5_prompt_blocks": {
                    "medium_and_visual_rules": visual_rules,
                    "subject_and_prop_anchors": anchor_text,
                    "start_to_end_motion_and_camera": "Locked medium shot, subtle breathing and gentle zoom-in.",
                    "cut_timing_and_shot_order": "0-2s beat, 2-8s line delivery, 8-10s held reaction.",
                    "audio_dialogue_music_foley": f"{audio_rules} Soft dialogue delivery.",
                },
                "audio_and_dialogue": {"replace_audio_stem": False, "lines": [], "bgm_cue": "opening_theme_low", "foley_cues": ["cloth rustle"]},
                "post_process": {"target_size": "1920x1080", "container_fps": 24, "decimate_fps": 8, "hold_pattern": "on_threes", "target_lufs": -16.0},
                "qa_checklist": {"sample_timestamps_sec": [2.0, 5.0, 8.5], "required_anchors": required_anchors, "max_drift_score": 0.25, "forbidden_artifacts": ["extra fingers", "face melt"]},
            },
        ]

        # Validate strictly against CutShotSpec before returning
        return [CutShotSpec.model_validate(c).model_dump(mode="json") for c in raw_cuts]

