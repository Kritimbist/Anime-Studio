from __future__ import annotations

import pytest

from studio_engine.config import Settings
from studio_engine.llm import MockScriptLLM, build_script_llm
from studio_engine.schemas.ekonte import CutShotSpec


@pytest.mark.unit
def test_mock_script_llm_contracts() -> None:
    llm = MockScriptLLM()
    scenes = llm.split_scenes("Para one about a bell.\n\nPara two on the rainy rooftop.\n\nPara three.", "EP01")
    assert len(scenes) >= 1
    assert scenes[0]["scene_code"] == "S01"

    settei = llm.extract_settei("He glanced at the cracked brass watch on the rooftop.", existing_codes=["CHR-01"])
    codes = {e["entity_code"] for e in settei}
    assert "CHR-01" not in codes
    assert len(settei) == 3

    bible = {
        "style_plate_s3_key": "projects/demo/bible/style_plate.png",
        "palette_json": {"overcast_blue_dusk": ["#1e293b"]},
        "visual_rules_md": "Flat 2-tone cel shading.",
        "audio_rules_md": "BGM ducks under dialogue.",
    }
    raw_cuts = llm.generate_ekonte(scenes[0], bible, settei, start_seq=5)
    assert len(raw_cuts) == 2
    for idx, rc in enumerate(raw_cuts):
        spec = CutShotSpec.model_validate(rc)
        assert spec.seq_order == 5 + idx
        assert spec.kling_4_5_prompt_blocks.subject_and_prop_anchors


@pytest.mark.unit
def test_build_script_llm_falls_back_to_mock_without_keys() -> None:
    settings = Settings(
        studio_db_uri="postgresql://x",
        langgraph_db_uri="postgresql://x",
        storage_mode="local",
        local_storage_dir=Settings.from_env().local_storage_dir,
        s3_endpoint_url=None,
        s3_bucket="b",
        s3_access_key=None,
        s3_secret_key=None,
        fal_api_key=None,
        gemini_api_key=None,
        gemini_critic_model="gemini-2.5-flash",
        llm_provider="openai",
        gemini_text_model="gemini-2.5-flash",
        openai_api_key=None,
        openai_model="gpt-4o-mini",
        anthropic_api_key=None,
        anthropic_model="claude-3-5-sonnet-latest",
        auto_retry_draft=False,
        default_target_lufs=-14.0,
        x264_threads=4,
    )
    assert isinstance(build_script_llm(settings), MockScriptLLM)

