from __future__ import annotations

import json
import logging
import re
from typing import Any

from studio_engine.config import Settings
from studio_engine.ingest.documents import chunk_text_for_llm, count_words, dedupe_settei_candidates
from studio_engine.llm.base import MockScriptLLM, ScriptLLM
from studio_engine.schemas.ekonte import CutShotSpec

logger = logging.getLogger("studio.llm")

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _extract_json_array(raw_text: str, key: str) -> list[dict[str, Any]]:
    cleaned = _FENCE_RE.sub("", raw_text.strip()).strip()
    data = json.loads(cleaned)
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict) and isinstance(data.get(key), list):
        return [x for x in data[key] if isinstance(x, dict)]
    raise ValueError(f"LLM response did not contain a JSON list or {key!r} array.")


def _scene_prompt(chapter_text: str, episode_title: str) -> str:
    return (
        "You are an anime episode director breaking a chapter into ordered scenes.\n"
        f"Episode: {episode_title}\n"
        'Return JSON object: {"scenes": [{"scene_code":"S01","seq_order":1,"title":"...",'
        '"summary_md":"...","source_excerpt_md":"...","location_hint":"INT/EXT ...",'
        '"time_of_day":"Day|Dusk|Night|Dawn","est_duration_sec":20}]}.\n\n'
        f"Chapter text:\n{chapter_text}"
    )


def _settei_prompt(chapter_text: str, existing_codes: list[str]) -> str:
    return (
        "Extract recurring anime Characters (CHR-XX), Props (PRP-XX), and Environments (ENV-XX).\n"
        f"Avoid colliding with existing codes: {existing_codes}\n"
        'Return JSON object: {"entities": [{"kind":"character|prop|environment",'
        '"entity_code":"CHR-01","display_name":"...","anchor_phrases":["...","..."],'
        '"voice_profile":null,"notes_md":"..."}]}.\n\n'
        f"Script text:\n{chapter_text}"
    )


def _ekonte_prompt(
    scene: dict[str, Any],
    bible: dict[str, Any],
    settei: list[dict[str, Any]],
    start_seq: int,
) -> str:
    return (
        "Generate anime e-konte cuts matching the CutShotSpec schema.\n"
        f"Start seq_order at {start_seq}, cut_code starting at C{start_seq:03d}.\n"
        f"Scene: {json.dumps(scene, ensure_ascii=False)}\n"
        f"Bible: {json.dumps({k: bible.get(k) for k in ('palette_json','visual_rules_md','audio_rules_md','style_plate_s3_key')}, ensure_ascii=False)}\n"
        f"Settei: {json.dumps(settei, ensure_ascii=False)}\n"
        'Return JSON object: {"cuts": [<CutShotSpec JSON objects>]} with all 5 '
        "kling_4_5_prompt_blocks and verbatim anchor_phrases inside subject_and_prop_anchors."
    )


class _ChunkedScriptLLMBase:
    def _complete_json(self, prompt: str) -> str:
        raise NotImplementedError

    def split_scenes(self, chapter_text: str, episode_title: str) -> list[dict[str, Any]]:
        chunks = chunk_text_for_llm(chapter_text) if count_words(chapter_text) > 8000 else [chapter_text]
        all_scenes: list[dict[str, Any]] = []
        seq = 1
        for chunk in chunks:
            raw = self._complete_json(_scene_prompt(chunk, episode_title))
            for scene in _extract_json_array(raw, "scenes"):
                scene["scene_code"] = f"S{seq:02d}"
                scene["seq_order"] = seq
                seq += 1
                all_scenes.append(scene)
        return all_scenes

    def extract_settei(self, chapter_text: str, existing_codes: list[str]) -> list[dict[str, Any]]:
        chunks = chunk_text_for_llm(chapter_text) if count_words(chapter_text) > 8000 else [chapter_text]
        found: list[dict[str, Any]] = []
        for chunk in chunks:
            raw = self._complete_json(_settei_prompt(chunk, existing_codes))
            found.extend(_extract_json_array(raw, "entities"))
        return dedupe_settei_candidates(found)

    def generate_ekonte(
        self,
        scene: dict[str, Any],
        bible: dict[str, Any],
        settei: list[dict[str, Any]],
        start_seq: int = 1,
    ) -> list[dict[str, Any]]:
        raw = self._complete_json(_ekonte_prompt(scene, bible, settei, start_seq))
        cuts = _extract_json_array(raw, "cuts")
        return [CutShotSpec.model_validate(c).model_dump(mode="json") for c in cuts]


class GeminiScriptLLM(_ChunkedScriptLLMBase):
    def __init__(self, *, api_key: str, model_name: str = "gemini-2.5-flash") -> None:
        from google import genai

        self._client = genai.Client(api_key=api_key)
        self._model = model_name

    def _complete_json(self, prompt: str) -> str:
        from google.genai import types

        resp = self._client.models.generate_content(
            model=self._model,
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        return resp.text or "{}"


class OpenAIScriptLLM(_ChunkedScriptLLMBase):
    def __init__(self, *, api_key: str, model_name: str = "gpt-4o-mini") -> None:
        from openai import OpenAI

        self._client = OpenAI(api_key=api_key)
        self._model = model_name

    def _complete_json(self, prompt: str) -> str:
        resp = self._client.chat.completions.create(
            model=self._model,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": "Respond strictly with valid JSON."},
                {"role": "user", "content": prompt},
            ],
        )
        return resp.choices[0].message.content or "{}"


class AnthropicScriptLLM(_ChunkedScriptLLMBase):
    def __init__(self, *, api_key: str, model_name: str = "claude-3-5-sonnet-latest") -> None:
        from anthropic import Anthropic

        self._client = Anthropic(api_key=api_key)
        self._model = model_name

    def _complete_json(self, prompt: str) -> str:
        resp = self._client.messages.create(
            model=self._model,
            max_tokens=4096,
            system="Respond strictly with a single valid JSON object. No prose or markdown.",
            messages=[{"role": "user", "content": prompt}],
        )
        text_blocks = [b.text for b in resp.content if getattr(b, "type", None) == "text"]
        return "".join(text_blocks).strip() or "{}"


def build_script_llm(settings: Settings) -> ScriptLLM:
    provider = settings.llm_provider.strip().lower()
    if provider == "mock":
        return MockScriptLLM()
    if provider == "gemini" and settings.gemini_api_key:
        return GeminiScriptLLM(api_key=settings.gemini_api_key, model_name=settings.gemini_text_model)
    if provider == "openai" and settings.openai_api_key:
        return OpenAIScriptLLM(api_key=settings.openai_api_key, model_name=settings.openai_model)
    if provider == "anthropic" and settings.anthropic_api_key:
        return AnthropicScriptLLM(api_key=settings.anthropic_api_key, model_name=settings.anthropic_model)

    logger.warning(
        "LLM_PROVIDER=%r lacks matching API key; falling back to MockScriptLLM ($0).",
        provider,
    )
    return MockScriptLLM()

