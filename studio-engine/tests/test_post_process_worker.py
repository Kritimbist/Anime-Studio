from __future__ import annotations

from pathlib import Path

import pytest

from studio_engine.postprocess.worker import (
    build_audio_filter_pass2,
    build_scale_filter,
    extract_critic_sample_frames,
    make_post_process_fn,
    probe_media,
)
from tests.conftest import (
    InMemoryAssetRegistrar,
    LocalObjectStore,
    generate_synthetic_kling_clip,
    mean_abs_diff,
    read_gray_frames,
)


@pytest.mark.unit
def test_scale_filter_selects_crop_vs_pad() -> None:
    vf_crop = build_scale_filter(1888, 1072, 1920, 1080, scale_mode="lanczos_crop_or_pad")
    assert "crop=1920:1080" in vf_crop
    assert "setsar=1" in vf_crop

    vf_pad = build_scale_filter(1024, 768, 1920, 1080, scale_mode="lanczos_crop_or_pad")
    assert "pad=1920:1080" in vf_pad


@pytest.mark.ffmpeg
@pytest.mark.parametrize("decimate_fps,hold_len", [(8, 3), (12, 2)])
def test_post_process_geometry_cadence_loudness_and_last_frame(
    require_ffmpeg,
    tmp_path: Path,
    local_store: LocalObjectStore,
    decimate_fps: int,
    hold_len: int,
) -> None:
    raw_mp4 = generate_synthetic_kling_clip(
        tmp_path / f"kling_raw_{decimate_fps}.mp4",
        width=1888,
        height=1072,
        fps=24,
        duration_sec=3.0,
        sine_freq_hz=440,
        volume_db=-26.0,
    )
    in_key = f"raw/kling_{decimate_fps}.mp4"
    local_store.upload_file(raw_mp4, in_key, "video/mp4")

    registrar = InMemoryAssetRegistrar()
    pp = make_post_process_fn(store=local_store, registrar=registrar, x264_threads=1)
    out = pp(
        project_id="proj-1",
        project_slug="rainy_rooftop_drama",
        episode_slug="ep01",
        cut_code_key=f"S02-C0{decimate_fps}",
        input_s3_key=in_key,
        post_cfg={
            "target_size": "1920x1080",
            "scale_mode": "lanczos_crop_or_pad",
            "container_fps": 24,
            "decimate_fps": decimate_fps,
            "target_lufs": -16.0,
            "target_tp": -1.5,
            "target_lra": 11.0,
        },
    )

    assert out["resolution"] == "1920x1080"
    assert out["last_frame_index"] == 71  # 3.0s @ 24 fps -> 72 frames (0..71)
    assert out["loudness_lufs"] is not None
    assert -17.5 <= out["loudness_lufs"] <= -14.5

    comp_local = tmp_path / f"comp_{decimate_fps}.mp4"
    last_local = tmp_path / f"last_{decimate_fps}.png"
    local_store.download_file(out["composited_s3_key"], comp_local)
    local_store.download_file(out["last_frame_s3_key"], last_local)

    assert last_local.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    info = probe_media(comp_local, count_frames=True)
    assert (info["width"], info["height"], info["nb_read_frames"]) == (1920, 1080, 72)

    # Verify anime hold cadence (each drawing held for hold_len frames -> ~total/hold_len jumps)
    frames = read_gray_frames(comp_local, width=160, height=90)
    diffs = [mean_abs_diff(frames[i], frames[i + 1]) for i in range(len(frames) - 1)]
    change_steps = sum(1 for d in diffs if d > 0.5)
    expected_changes = (72 // hold_len) - 1
    assert abs(change_steps - expected_changes) <= 2, (
        f"Expected ~{expected_changes} jumps, got {change_steps}"
    )

    # Verify extracted last-frame PNG matches final decoded frame of composited MP4
    png_gray = read_gray_frames(last_local, width=160, height=90)[0]
    assert mean_abs_diff(frames[-1], png_gray) < 1.0

    # Verify critic sample extraction helper
    samples = extract_critic_sample_frames(comp_local, [0.2, 1.5, 2.8], tmp_path / f"samples_{decimate_fps}")
    assert len(samples) == 3
    assert all(s["path"].exists() and s["path"].stat().st_size > 0 for s in samples)


@pytest.mark.ffmpeg
def test_post_process_bypasses_loudnorm_on_silence(
    require_ffmpeg, tmp_path: Path, local_store: LocalObjectStore
) -> None:
    af, applied = build_audio_filter_pass2({"input_i": "-inf"})
    assert applied is False
    assert "alimiter" in af

    silent_mp4 = generate_synthetic_kling_clip(
        tmp_path / "silent.mp4", duration_sec=1.5, silent_audio=True
    )
    local_store.upload_file(silent_mp4, "raw/silent.mp4", "video/mp4")
    pp = make_post_process_fn(store=local_store, registrar=InMemoryAssetRegistrar(), x264_threads=1)
    out = pp(
        project_id="proj-1",
        project_slug="demo",
        episode_slug="ep01",
        cut_code_key="S01-C001",
        input_s3_key="raw/silent.mp4",
        post_cfg={"target_size": "1920x1080", "container_fps": 24, "decimate_fps": 12},
    )
    assert out["loudness_lufs"] is None


@pytest.mark.ffmpeg
def test_post_process_bit_exact_determinism(
    require_ffmpeg, tmp_path: Path, local_store: LocalObjectStore
) -> None:
    raw_mp4 = generate_synthetic_kling_clip(tmp_path / "det.mp4", duration_sec=2.0, sine_freq_hz=520)
    local_store.upload_file(raw_mp4, "raw/det.mp4", "video/mp4")

    cfg = {"target_size": "1920x1080", "container_fps": 24, "decimate_fps": 12, "target_lufs": -16.0}
    reg1, reg2 = InMemoryAssetRegistrar(), InMemoryAssetRegistrar()
    pp1 = make_post_process_fn(store=local_store, registrar=reg1, x264_threads=1)
    pp2 = make_post_process_fn(store=local_store, registrar=reg2, x264_threads=1)

    out1 = pp1(
        project_id="p", project_slug="s", episode_slug="ep01",
        cut_code_key="S01-C002", input_s3_key="raw/det.mp4", post_cfg=cfg,
    )
    out2 = pp2(
        project_id="p", project_slug="s", episode_slug="ep01",
        cut_code_key="S01-C002", input_s3_key="raw/det.mp4", post_cfg=cfg,
    )

    assert out1["composited_s3_key"] == out2["composited_s3_key"]
    assert out1["last_frame_s3_key"] == out2["last_frame_s3_key"]
    assert reg1.records[0]["sha256_hex"] == reg2.records[0]["sha256_hex"]
