from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from studio_engine.providers.kling import (
    DraftExpiredError,
    KlingVideoProvider,
    MockKlingTransport,
    PromptTooLongError,
    ProviderConfig,
    ReferenceLimitError,
    TaskHandle,
    _collect_reference_keys,
    compile_kling_4_5_prompt,
    should_route_to_kling_4_0,
)
from studio_engine.storage.store import LocalFsObjectStore

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "examples" / "rainy_rooftop_ep01_ekonte.json"


def _load_cut(idx: int = 0) -> dict:
    return json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))["cuts"][idx]


def test_task_handle_encode_decode_with_pipe_in_remote_id() -> None:
    handle = TaskHandle(
        backend="fal",
        model="kling-4.5-preview",
        stage="draft_480p",
        project_slug="rainy_rooftop_drama",
        episode_slug="ep01",
        cut_key="S02-C014",
        remote_id="abc|def|123",
    )
    encoded = handle.encode()
    decoded = TaskHandle.decode(encoded)
    assert decoded == handle
    assert decoded.remote_id == "abc|def|123"


def test_kling_provider_mock_end_to_end(tmp_path: Path) -> None:
    spec = _load_cut(0)
    store = LocalFsObjectStore(tmp_path / "store")
    cfg = ProviderConfig(backend="mock")
    provider = KlingVideoProvider(
        cfg=cfg,
        store=store,
        transport=MockKlingTransport(polls_before_done=1),
        draft_expiry_lookup=lambda _d: datetime.now(timezone.utc) + timedelta(days=10),
    )

    refs = {"bible": {"entity_assets": {"CHR-01": ["settei/chr01.png"], "ENV-02": ["env/02.png"]}}}
    kf = provider.generate_keyframes(spec, refs, "")
    assert kf["start_s3_key"].endswith(".png")
    assert kf["end_s3_key"] is not None

    draft_sub = provider.submit_draft_480p("kling_4_5_preview", spec, {"start": kf["start_s3_key"], "end": kf["end_s3_key"]}, "")
    draft_res = provider.poll_until_done(draft_sub["task_id"], interval_sec=0)
    assert draft_res["draft_id"] is not None
    assert draft_res["draft_expires_at"] is not None

    final_sub = provider.submit_final_1080p(
        "kling_4_5_preview",
        draft_res["draft_id"],
        spec,
        {"start": kf["start_s3_key"], "end": kf["end_s3_key"]},
        "",
    )
    final_res = provider.poll_until_done(final_sub["task_id"], interval_sec=0)
    assert final_res["s3_key"].endswith(".mp4")

    # Fallback 4.0 path skips draft_id requirement
    fb_sub = provider.submit_draft_480p("kling_4_0", spec, {"start": kf["start_s3_key"], "end": None}, "")
    assert fb_sub["job_stage"] == "fallback_4_0"


def test_draft_expired_error_inside_6h_buffer(tmp_path: Path) -> None:
    spec = _load_cut(0)
    provider = KlingVideoProvider(
        cfg=ProviderConfig(backend="mock"),
        store=LocalFsObjectStore(tmp_path),
        draft_expiry_lookup=lambda _d: datetime.now(timezone.utc) + timedelta(hours=2),
    )
    with pytest.raises(DraftExpiredError):
        provider.submit_final_1080p(
            "kling_4_5_preview",
            "draft_abc",
            spec,
            {"start": "s.png", "end": None},
            "",
        )


def test_prompt_too_long_and_reference_limits() -> None:
    spec = _load_cut(0)
    spec["kling_4_5_prompt_blocks"]["medium_and_visual_rules"] = "a" * 10_500
    with pytest.raises(PromptTooLongError):
        compile_kling_4_5_prompt(spec, char_cap=10_000)

    spec2 = _load_cut(0)
    entity_assets = {}
    spec2["references"]["props"] = []
    for i in range(11):
        code = f"PRP-{i:02d}"
        spec2["references"]["props"].append({"entity_code": code, "slot": f"@{i+2}", "anchor_phrases": []})
        entity_assets[code] = [f"props/{code}.png"]
    with pytest.raises(ReferenceLimitError):
        _collect_reference_keys(spec2, {"bible": {"entity_assets": entity_assets}}, max_refs=10)


def test_should_route_to_kling_4_0() -> None:
    spec = _load_cut(0)
    assert should_route_to_kling_4_0(spec) is False
    spec["references"]["characters"] = [
        {"entity_code": f"CHR-0{i}", "slot": f"@{i+1}", "anchor_phrases": []} for i in range(1, 4)
    ]
    assert should_route_to_kling_4_0(spec) is True
    spec["duration_sec"] = 35
    assert should_route_to_kling_4_0(spec) is False

