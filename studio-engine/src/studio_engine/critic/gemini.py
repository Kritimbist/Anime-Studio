from __future__ import annotations

import json
import os
from typing import Any, Protocol

from .prompts import CRITIC_SYSTEM_PROMPT, ImageSlot, render_critic_user_prompt
from .schema import CONTINUITY_CRITIC_VERDICT_SCHEMA, enforce_critic_policy


class CriticProtocol(Protocol):
    def __call__(
        self,
        *,
        draft_s3_key: str,
        spec: dict[str, Any],
        bible: dict[str, Any],
        start_frame_s3: str,
        image_slots: list[ImageSlot] | None = None,
    ) -> dict[str, Any]: ...


def _default_approve_verdict() -> dict[str, Any]:
    return {
        "decision": "approve",
        "defect_origin": "none",
        "drift_score": 0.05,
        "dimension_scores": {
            "identity_settei": 0.05,
            "outfit_prop": 0.05,
            "anatomy_temporal": 0.05,
            "style_palette": 0.05,
            "keyframe_lock": 0.05,
        },
        "anchor_checks": [],
        "findings": [],
        "triggered_fallbacks": [],
        "patch_prompt_delta": "",
        "summary": "Mock critic approved draft cleanly.",
    }


class MockCritic:
    """Deterministic critic for 0-credit tests; always passes verdicts through enforce_critic_policy."""

    def __init__(self, scripted_verdicts: list[dict[str, Any]] | None = None, model_name: str = "mock-critic") -> None:
        self.scripted_verdicts = list(scripted_verdicts or [])
        self.model_name = model_name
        self.call_count = 0

    def __call__(
        self,
        *,
        draft_s3_key: str,
        spec: dict[str, Any],
        bible: dict[str, Any],
        start_frame_s3: str,
        image_slots: list[ImageSlot] | None = None,
    ) -> dict[str, Any]:
        _ = (draft_s3_key, bible, start_frame_s3, image_slots)
        raw = self.scripted_verdicts.pop(0) if self.scripted_verdicts else _default_approve_verdict()
        self.call_count += 1
        return enforce_critic_policy(
            raw,
            qa_cfg=spec.get("qa_checklist", {}),
            fallback_triggers=spec.get("routing", {}).get("fallback_triggers", []),
            model_name=self.model_name,
        )


class GeminiVisionCritic:
    """Gemini Vision API Continuity Critic using google-genai + ordered PNG Image-Slot Contract."""

    def __init__(self, api_key: str | None = None, model_name: str = "gemini-2.5-flash") -> None:
        self.api_key = api_key or os.getenv("GEMINI_API_KEY")
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY is required to initialize GeminiVisionCritic")
        self.model_name = model_name

    def __call__(
        self,
        *,
        draft_s3_key: str,
        spec: dict[str, Any],
        bible: dict[str, Any],
        start_frame_s3: str,
        image_slots: list[ImageSlot] | None = None,
    ) -> dict[str, Any]:
        _ = (draft_s3_key, start_frame_s3)
        if not image_slots:
            raise ValueError("GeminiVisionCritic requires ordered PNG image_slots")

        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self.api_key)
        prompt_text = render_critic_user_prompt(spec=spec, bible=bible, image_slots=image_slots)

        parts: list[Any] = [types.Part.from_text(text=prompt_text)]
        for slot in image_slots:
            parts.append(types.Part.from_text(text=f"IMAGE SLOT: {slot.label}"))
            parts.append(
                types.Part.from_bytes(
                    data=slot.path.read_bytes(),
                    mime_type="image/png",
                )
            )

        response = client.models.generate_content(
            model=self.model_name,
            contents=parts,
            config=types.GenerateContentConfig(
                system_instruction=CRITIC_SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_json_schema=CONTINUITY_CRITIC_VERDICT_SCHEMA,
                temperature=0.1,
            ),
        )
        raw_verdict = json.loads(response.text)
        return enforce_critic_policy(
            raw_verdict,
            qa_cfg=spec.get("qa_checklist", {}),
            fallback_triggers=spec.get("routing", {}).get("fallback_triggers", []),
            model_name=self.model_name,
        )

