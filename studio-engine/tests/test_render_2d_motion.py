from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver

from studio_engine.critic.gemini import MockCritic
from studio_engine.graph.studio_graph import build_cut_graph, run_or_resume_cut
from studio_engine.postprocess.render_2d_motion import render_parallax_2_5d, render_still_ken_burns
from studio_engine.postprocess.worker import probe_media
from studio_engine.providers.mock import MockVideoProvider
from studio_engine.repo.memory import InMemoryStudioRepo
from tests.conftest import InMemoryAssetRegistrar, LocalObjectStore

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "examples" / "rainy_rooftop_ep01_ekonte.json"


def _make_png(dest: Path, *, color: str = "steelblue", size: str = "1920x1080", alpha: float = 1.0) -> Path:
    fmt = f"color=c={color}@{alpha}:s={size}:d=1,format=rgba" if alpha < 1.0 else f"testsrc2=size={size}:rate=1:duration=1"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", fmt,
            "-frames:v", "1", "-update", "1",
            str(dest),
        ],
        check=True,
    )
    return dest


@pytest.mark.ffmpeg
def test_render_still_ken_burns(
    require_ffmpeg, tmp_path: Path, local_store: LocalObjectStore
) -> None:
    png = _make_png(tmp_path / "still.png")
    local_store.upload_file(png, "keyframes/S01_C001_start.png", "image/png")

    reg = InMemoryAssetRegistrar()
    out = render_still_ken_burns(
        image_s3_key="keyframes/S01_C001_start.png",
        duration_sec=1.5,
        motion_cfg={
            "start_zoom": 1.0,
            "end_zoom": 1.08,
            "start_x": 0.4,
            "end_x": 0.6,
            "easing": "smoothstep",
            "decimate_fps": 24,
        },
        project_id="proj-1",
        project_slug="demo",
        episode_slug="ep01",
        cut_code_key="S01-C001",
        store=local_store,
        registrar=reg,
        supersample_width=1920,
        preset="ultrafast",
    )

    assert out["render_mode"] == "kb"
    assert out["last_frame_index"] == 35  # 1.5s @ 24 fps -> 36 frames
    comp = tmp_path / "kb.mp4"
    local_store.download_file(out["composited_s3_key"], comp)
    info = probe_media(comp, count_frames=True)
    assert (info["width"], info["height"], info["nb_read_frames"]) == (1920, 1080, 36)
    assert info["has_audio"] is True


@pytest.mark.ffmpeg
def test_render_parallax_2_5d(
    require_ffmpeg, tmp_path: Path, local_store: LocalObjectStore
) -> None:
    sky = _make_png(tmp_path / "sky.png", color="midnightblue", alpha=1.0)
    fg = _make_png(tmp_path / "fg.png", color="black", alpha=0.5)
    local_store.upload_file(sky, "env/sky.png", "image/png")
    local_store.upload_file(fg, "env/fg.png", "image/png")

    reg = InMemoryAssetRegistrar()
    out = render_parallax_2_5d(
        layers=[
            {"s3_key": "env/sky.png", "scale": 1.05, "start_x": 0.45, "end_x": 0.55},
            {"s3_key": "env/fg.png", "scale": 1.20, "start_x": 0.25, "end_x": 0.75},
        ],
        duration_sec=1.0,
        motion_cfg={"easing": "linear", "decimate_fps": 12},
        project_id="proj-1",
        project_slug="demo",
        episode_slug="ep01",
        cut_code_key="S01-C002",
        store=local_store,
        registrar=reg,
        preset="ultrafast",
    )

    assert out["render_mode"] == "px"
    assert out["last_frame_index"] == 23
    comp = tmp_path / "px.mp4"
    local_store.download_file(out["composited_s3_key"], comp)
    info = probe_media(comp, count_frames=True)
    assert (info["width"], info["height"], info["nb_read_frames"]) == (1920, 1080, 24)
    assert info["has_audio"] is True


@pytest.mark.unit
def test_studio_graph_2d_render_mode_skips_kling_video_calls() -> None:
    raw = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
    spec = raw["cuts"][0]
    spec["routing"]["render_mode"] = "still_ken_burns"
    spec["routing"]["motion_2d"] = {"start_zoom": 1.0, "end_zoom": 1.06}

    repo = InMemoryStudioRepo()
    repo.seed_episode(
        project_id="proj-1",
        project_slug="rainy_rooftop_drama",
        episode_id="ep-1",
        episode_slug="ep01",
        bible={"palette_json": {}, "visual_rules_md": "Flat cel"},
    )
    thread_id = repo.seed_cut(
        cut_id="cut-kb",
        project_id="proj-1",
        project_slug="rainy_rooftop_drama",
        episode_id="ep-1",
        episode_slug="ep01",
        shot_spec=spec,
    )

    provider = MockVideoProvider()
    calls_2d: list[str] = []

    def _mock_2d(**kwargs):
        calls_2d.append(kwargs["render_mode"])
        return {
            "composited_asset_id": "asset_kb_1",
            "last_frame_asset_id": "asset_kb_last_1",
            "composited_s3_key": "mock/kb.mp4",
            "last_frame_s3_key": "mock/kb_last.png",
        }

    graph = build_cut_graph(
        provider, repo, MockCritic(), lambda **_k: {}, render_2d_fn=_mock_2d
    ).compile(checkpointer=MemorySaver())

    out = run_or_resume_cut(graph, thread_id, {"project_slug": "rainy_rooftop_drama", "cut_id": "cut-kb"})
    assert "__interrupt__" in out  # keyframe_gate

    out = run_or_resume_cut(graph, thread_id, resume_payload={"decision": "approve", "reviewer_id": "dir"})
    assert "__interrupt__" not in out
    assert calls_2d == ["still_ken_burns"]
    assert repo.cuts["cut-kb"]["status"] == "approved"
    # ZERO paid video calls submitted
    assert not any(c["op"] in {"submit_draft_480p", "submit_final_1080p"} for c in provider.calls)

