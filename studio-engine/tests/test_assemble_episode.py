from __future__ import annotations

import json
import subprocess
from pathlib import Path

import psycopg
import pytest

from studio_engine.postprocess.assemble_episode import (
    _sanitize_reel,
    assemble_episode,
    build_cmx3600_edl,
    build_master_audio,
    frames_to_tc,
    render_episode_master,
    stage_and_verify_cuts,
    tc_to_frames,
)
from studio_engine.postprocess.worker import make_post_process_fn, probe_media, sha256_file
from studio_engine.repo.postgres import PostgresStudioRepo
from tests.conftest import (
    LocalObjectStore,
    generate_synthetic_kling_clip,
    generate_synthetic_wav,
    seed_minimal_project,
)


def _make_1080p_cut(dest: Path, *, color: str = "blue", freq: int = 440, duration: int = 2) -> None:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=1920x1080:r=24:d={duration}",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={duration},volume=0.08",
        "-shortest",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
        str(dest),
    ]
    subprocess.run(cmd, check=True)


@pytest.mark.unit
def test_timecode_and_reel_helpers() -> None:
    assert frames_to_tc(0) == "00:00:00:00"
    assert frames_to_tc(24 * 3600 + 24 * 2 + 12) == "01:00:02:12"
    assert tc_to_frames("01:00:04:00") == 86496
    assert frames_to_tc(tc_to_frames("01:02:03:04")) == "01:02:03:04"
    assert _sanitize_reel("S02", "C014") == "S02C014"


@pytest.mark.ffmpeg
def test_live_multicut_assembly_sidechain_and_edl(tmp_path: Path, local_store: LocalObjectStore) -> None:
    c1 = tmp_path / "c1.mp4"
    c2 = tmp_path / "c2.mp4"
    bgm = generate_synthetic_wav(tmp_path / "bgm.wav", duration_sec=4.0, freq_hz=180, volume_db=-12.0)
    dlg = generate_synthetic_wav(tmp_path / "dlg.wav", duration_sec=1.0, freq_hz=600, volume_db=-8.0)

    _make_1080p_cut(c1, color="navy", freq=330, duration=2)
    _make_1080p_cut(c2, color="maroon", freq=440, duration=2)

    local_store.upload_file(c1, "cuts/S02-C014.mp4", "video/mp4")
    local_store.upload_file(c2, "cuts/S02-C015.mp4", "video/mp4")
    local_store.upload_file(bgm, "audio/bgm.wav", "audio/wav")
    local_store.upload_file(dlg, "audio/dlg.wav", "audio/wav")

    rows = [
        {
            "cut_id": "id-14",
            "seq_order": 14,
            "scene_code": "S02",
            "cut_code": "C014",
            "status": "approved",
            "active_model": "kling_4_5_preview",
            "continuity": "independent",
            "composited_s3_key": "cuts/S02-C014.mp4",
            "composited_sha256": sha256_file(c1),
            "shot_spec_json": {
                "audio_and_dialogue": {
                    "replace_audio_stem": False,
                    "lines": [{"speaker_code": "CHR-01", "start_sec": 0.4, "end_sec": 1.4}],
                    "bgm_cue": "dusk_piano",
                    "foley_cues": ["rain"],
                }
            },
        },
        {
            "cut_id": "id-15",
            "seq_order": 15,
            "scene_code": "S02",
            "cut_code": "C015",
            "status": "approved",
            "active_model": "kling_4_5_preview",
            "continuity": "match_last_frame",
            "composited_s3_key": "cuts/S02-C015.mp4",
            "composited_sha256": sha256_file(c2),
            "shot_spec_json": {
                "audio_and_dialogue": {
                    "replace_audio_stem": True,
                    "lines": [],
                    "bgm_cue": "dusk_piano",
                    "foley_cues": ["splash"],
                }
            },
        },
    ]

    work_dir = tmp_path / "work"
    cuts, total_frames = stage_and_verify_cuts(rows, local_store, work_dir, boundary_fade_ms=8.0)
    assert total_frames == 96
    assert cuts[0].keep_embedded_audio is True
    assert cuts[1].keep_embedded_audio is False

    audio_plan = {
        "mix_settings": {
            "target_lufs": -16.0,
            "target_tp": -1.5,
            "target_lra": 11.0,
            "duck_threshold": 0.03,
            "duck_ratio": 6.0,
            "duck_attack_ms": 25.0,
            "duck_release_ms": 350.0,
            "duck_knee": 4.0,
        },
        "bgm_stems": [{
            "cue_id": "dusk_piano",
            "s3_key": "audio/bgm.wav",
            "start_cut": "S02-C014",
            "end_cut": "S02-C015",
            "gain_db": -6.0,
            "fade_in_sec": 0.2,
            "fade_out_sec": 0.2,
            "loop": True,
        }],
        "dialogue_stems": [{
            "stem_id": "CHR01_L1",
            "speaker_code": "CHR-01",
            "s3_key": "audio/dlg.wav",
            "anchor_cut": "S02-C015",
            "offset_sec": 0.5,
            "gain_db": 0.0,
        }],
    }

    master_wav, summary = build_master_audio(
        cuts=cuts, total_frames=total_frames, audio_plan=audio_plan,
        store=local_store, tmp_dir=work_dir,
    )
    assert master_wav.exists()
    assert summary["measured_lufs"] is not None
    assert abs(summary["measured_lufs"] - (-16.0)) <= 1.5

    out_mp4 = tmp_path / "ep01_master.mp4"
    out_info = render_episode_master(
        cuts=cuts, total_frames=total_frames, master_wav=master_wav,
        output_mp4=out_mp4, tmp_dir=work_dir, x264_threads=1,
    )
    assert out_info["width"] == 1920
    assert out_info["height"] == 1080
    assert out_info["nb_read_frames"] == 96
    assert out_info["has_audio"] is True

    wav_info = probe_media(master_wav, count_frames=False, require_video=False)
    assert wav_info["has_audio"] is True
    assert abs(wav_info["duration_sec"] - 4.0) <= 0.05

    edl = build_cmx3600_edl(title="rainy_rooftop_drama_ep01", cuts=cuts, record_tc_start="01:00:00:00")
    assert "FCM: NON-DROP FRAME" in edl
    assert "001  S02C014  AA/V" in edl
    assert "002  S02C015  V    " in edl
    assert "01:00:00:00 01:00:02:00" in edl
    assert "01:00:02:00 01:00:04:00" in edl


@pytest.mark.smoke
@pytest.mark.ffmpeg
@pytest.mark.db
def test_assemble_episode_determinism_edl_and_guards(
    require_ffmpeg,
    clean_db: str,
    tmp_path: Path,
    local_store: LocalObjectStore,
) -> None:
    raw1 = generate_synthetic_kling_clip(tmp_path / "c1.mp4", duration_sec=2.0, sine_freq_hz=440, volume_db=-26.0)
    raw2 = generate_synthetic_kling_clip(tmp_path / "c2.mp4", duration_sec=2.0, sine_freq_hz=660, volume_db=-26.0)
    bgm_wav = generate_synthetic_wav(tmp_path / "bgm.wav", duration_sec=4.0, freq_hz=220, volume_db=-12.0)
    dlg_wav = generate_synthetic_wav(tmp_path / "dlg.wav", duration_sec=0.8, freq_hz=880, volume_db=-6.0)

    local_store.upload_file(raw1, "raw/c1.mp4", "video/mp4")
    local_store.upload_file(raw2, "raw/c2.mp4", "video/mp4")
    local_store.upload_file(bgm_wav, "audio/bgm/main.wav", "audio/wav")
    local_store.upload_file(dlg_wav, "audio/dlg/c2_line.wav", "audio/wav")

    with psycopg.connect(clean_db, autocommit=False) as conn:
        ids = seed_minimal_project(conn)
        repo = PostgresStudioRepo(conn, s3_bucket=local_store.bucket)
        pp = make_post_process_fn(store=local_store, registrar=repo, x264_threads=1)
        with conn.transaction():
            pp1 = pp(
                project_id=ids["project_id"],
                project_slug="rainy_rooftop_drama",
                episode_slug="ep01",
                cut_code_key="S02-C014",
                input_s3_key="raw/c1.mp4",
                post_cfg={"target_size": "1920x1080", "container_fps": 24, "decimate_fps": 8, "target_lufs": -16.0},
            )
            pp2 = pp(
                project_id=ids["project_id"],
                project_slug="rainy_rooftop_drama",
                episode_slug="ep01",
                cut_code_key="S02-C015",
                input_s3_key="raw/c2.mp4",
                post_cfg={"target_size": "1920x1080", "container_fps": 24, "decimate_fps": 12, "target_lufs": -16.0},
            )

            spec1 = {
                "duration_sec": 2,
                "audio_and_dialogue": {
                    "replace_audio_stem": False,
                    "lines": [{"speaker_code": "CHR-01", "start_sec": 0.4, "end_sec": 1.4, "text": "Hold."}],
                    "bgm_cue": "main_cue",
                    "foley_cues": ["rain"],
                },
            }
            spec2 = {
                "duration_sec": 2,
                "audio_and_dialogue": {
                    "replace_audio_stem": True,
                    "lines": [],
                    "bgm_cue": "main_cue",
                    "foley_cues": ["splash"],
                },
            }
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO studio.cuts (
                      project_id, episode_id, scene_code, cut_code, seq_order, continuity,
                      shot_spec_json, status, composited_asset_id, extracted_last_frame, langgraph_thread_id
                    )
                    VALUES
                      (%s, %s, 'S02', 'C014', 1, 'independent', %s::jsonb, 'approved', %s, %s, 't:ep01:S02-C014'),
                      (%s, %s, 'S02', 'C015', 2, 'match_last_frame', %s::jsonb, 'approved', %s, %s, 't:ep01:S02-C015')
                    """,
                    (
                        ids["project_id"], ids["episode_id"], json.dumps(spec1), pp1["composited_asset_id"], pp1["last_frame_asset_id"],
                        ids["project_id"], ids["episode_id"], json.dumps(spec2), pp2["composited_asset_id"], pp2["last_frame_asset_id"],
                    ),
                )

    audio_plan = {
        "schema_version": "1.0.0",
        "mix_settings": {"target_lufs": -16.0, "target_tp": -1.5, "record_tc_start": "01:00:00:00"},
        "bgm_stems": [{
            "cue_id": "main_cue",
            "s3_key": "audio/bgm/main.wav",
            "start_cut": "S02-C014",
            "end_cut": "S02-C015",
            "gain_db": -10.0,
            "fade_in_sec": 0.2,
            "fade_out_sec": 0.3,
            "loop": False,
        }],
        "dialogue_stems": [{
            "stem_id": "c2_line",
            "speaker_code": "CHR-01",
            "s3_key": "audio/dlg/c2_line.wav",
            "anchor_cut": "S02-C015",
            "offset_sec": 0.5,
            "gain_db": 0.0,
        }],
    }

    with pytest.raises(ValueError, match="Cannot pass --lock-episode"):
        assemble_episode(
            db_uri=clean_db, store=local_store, project_slug="rainy_rooftop_drama",
            episode_slug="ep01", audio_plan=audio_plan, allow_partial=True, lock_episode=True,
        )

    res1 = assemble_episode(
        db_uri=clean_db, store=local_store, project_slug="rainy_rooftop_drama",
        episode_slug="ep01", audio_plan=audio_plan, x264_threads=1, lock_episode=False,
    )
    res2 = assemble_episode(
        db_uri=clean_db, store=local_store, project_slug="rainy_rooftop_drama",
        episode_slug="ep01", audio_plan=audio_plan, x264_threads=1, lock_episode=True,
    )

    assert res1["master_s3_key"] == res2["master_s3_key"]
    assert res1["edl_s3_key"] == res2["edl_s3_key"]
    assert res1["recipe_sha256"] == res2["recipe_sha256"]
    assert res1["total_frames"] == 96
    assert res1["measured_lufs"] is not None
    assert -17.5 <= res1["measured_lufs"] <= -14.5

    master_local = tmp_path / "master.mp4"
    edl_local = tmp_path / "master.edl"
    manifest_local = tmp_path / "manifest.json"
    local_store.download_file(res1["master_s3_key"], master_local)
    local_store.download_file(res1["edl_s3_key"], edl_local)
    local_store.download_file(res1["manifest_s3_key"], manifest_local)

    master_info = probe_media(master_local, count_frames=True)
    assert (master_info["width"], master_info["height"], master_info["nb_read_frames"]) == (1920, 1080, 96)

    edl_text = edl_local.read_text(encoding="utf-8")
    assert "FCM: NON-DROP FRAME" in edl_text
    assert "S02C014  AA/V" in edl_text
    assert "S02C015  V    " in edl_text
    assert "01:00:00:00 01:00:02:00" in edl_text
    assert "01:00:02:00 01:00:04:00" in edl_text

    manifest = json.loads(manifest_local.read_text(encoding="utf-8"))
    assert manifest["record_tc_end"] == "01:00:04:00"
    assert manifest["cuts"][0]["embedded_audio_kept"] is True
    assert manifest["cuts"][1]["embedded_audio_kept"] is False

    with psycopg.connect(clean_db) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM studio.episodes WHERE id = %s", (ids["episode_id"],))
            assert cur.fetchone()[0] == "locked"
            cur.execute(
                "UPDATE studio.assets SET sha256_hex = repeat('0', 64) WHERE id = %s",
                (pp1["composited_asset_id"],),
            )
        conn.commit()

    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        assemble_episode(
            db_uri=clean_db, store=local_store, project_slug="rainy_rooftop_drama",
            episode_slug="ep01", audio_plan=audio_plan, x264_threads=1,
        )
