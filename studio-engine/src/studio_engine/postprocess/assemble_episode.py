from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from studio_engine.postprocess.worker import (
    ObjectStore,
    _is_finite_lufs,
    _run,
    build_audio_filter_pass2,
    measure_loudness_ebur128,
    probe_media,
    sha256_file,
)
from studio_engine.storage.store import S3AssetClient

logger = logging.getLogger("studio.assemble")

TARGET_FPS = 24
TARGET_WIDTH = 1920
TARGET_HEIGHT = 1080
SAMPLE_RATE = 48000
SAMPLES_PER_FRAME = SAMPLE_RATE // TARGET_FPS  # 2000 exact samples/frame at 24 fps
CHANNELS = 2
CHANNEL_LAYOUT = "stereo"


# ---------------------------------------------------------------------
# Data Structures & Timecode / Path Helpers
# ---------------------------------------------------------------------
@dataclass(frozen=True)
class AssembledCut:
    seq_order: int
    cut_id: str
    scene_code: str
    cut_code: str
    cut_key: str
    reel_name: str
    active_model: str
    continuity: str
    status: str
    source_s3_key: str
    expected_sha256: str
    local_mp4: Path
    local_base_wav: Path
    frame_count: int
    sample_count: int
    rec_in_frame: int
    rec_out_frame: int
    rec_in_sample: int
    rec_out_sample: int
    has_embedded_audio: bool
    keep_embedded_audio: bool
    dialogue_lines: list[dict[str, Any]]
    bgm_cue: str | None
    foley_cues: list[str]


def _sanitize_reel(scene_code: str, cut_code: str) -> str:
    cleaned = re.sub(r"[^A-Z0-9]", "", f"{scene_code}{cut_code}".upper())
    return (cleaned or "AX")[:8]


def _escape_concat_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "'\\''")


def frames_to_tc(frame_idx: int, fps: int = TARGET_FPS) -> str:
    """Converts a 0-based frame count to 24 fps non-drop-frame HH:MM:SS:FF."""
    if frame_idx < 0:
        raise ValueError(f"Negative frame index: {frame_idx}")
    total_sec, ff = divmod(frame_idx, fps)
    total_min, ss = divmod(total_sec, 60)
    hh, mm = divmod(total_min, 60)
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def tc_to_frames(tc: str, fps: int = TARGET_FPS) -> int:
    parts = tc.split(":")
    if len(parts) != 4:
        raise ValueError(f"Invalid timecode format (expected HH:MM:SS:FF): {tc!r}")
    hh, mm, ss, ff = (int(p) for p in parts)
    return ((hh * 3600) + (mm * 60) + ss) * fps + ff


def _get_ffmpeg_version() -> str:
    proc = _run(["ffmpeg", "-version"])
    return proc.stdout.splitlines()[0].strip() if proc.stdout else "unknown"


def _resolve_audio_source(entry: dict[str, Any], store: ObjectStore, dest: Path) -> str:
    """Downloads stem from S3/MinIO or copies local path, returning a stable source ref."""
    if entry.get("s3_key"):
        store.download_file(entry["s3_key"], dest)
        bucket = getattr(store, "bucket", "local")
        return f"s3://{bucket}/{entry['s3_key']}"
    if entry.get("local_path"):
        src = Path(entry["local_path"]).resolve()
        if not src.exists():
            raise FileNotFoundError(f"Local audio stem not found: {src}")
        dest.write_bytes(src.read_bytes())
        return str(src)
    raise ValueError(f"Audio stem entry requires 's3_key' or 'local_path': {entry}")


def _make_silence_wav(output_wav: Path, total_samples: int) -> None:
    _run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl={CHANNEL_LAYOUT}",
        "-af", f"atrim=end_sample={total_samples},asetpts=PTS-STARTPTS",
        "-c:a", "pcm_s24le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
        str(output_wav),
    ])


# ---------------------------------------------------------------------
# Database Queries & Registration
# ---------------------------------------------------------------------
def fetch_episode_and_cuts(
    conn: Any,
    project_slug: str,
    episode_slug: str,
    *,
    allow_partial: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from psycopg.rows import dict_row

    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT
              e.id AS episode_id,
              e.project_id,
              e.ep_number,
              e.slug AS episode_slug,
              e.title AS episode_title,
              e.status AS episode_status,
              p.slug AS project_slug,
              p.title AS project_title,
              p.target_fps,
              b.version AS bible_version
            FROM studio.episodes e
            JOIN studio.projects p ON p.id = e.project_id
            JOIN studio.project_bibles b ON b.id = e.bible_id
            WHERE p.slug = %s AND e.slug = %s
            """,
            (project_slug, episode_slug),
        )
        episode = cur.fetchone()
        if not episode:
            raise RuntimeError(f"Episode not found: {project_slug}/{episode_slug}")

        if int(episode["target_fps"]) != TARGET_FPS:
            raise RuntimeError(
                f"Project target_fps={episode['target_fps']} does not match assembler fps={TARGET_FPS}."
            )

        cur.execute(
            """
            SELECT
              c.id AS cut_id,
              c.seq_order,
              c.scene_code,
              c.cut_code,
              c.status,
              c.active_model,
              c.continuity,
              c.shot_spec_json,
              a.s3_key AS composited_s3_key,
              a.sha256_hex AS composited_sha256,
              a.width_px,
              a.height_px
            FROM studio.cuts c
            LEFT JOIN studio.assets a
              ON a.project_id = c.project_id AND a.id = c.composited_asset_id
            WHERE c.episode_id = %s
            ORDER BY c.seq_order ASC, c.scene_code ASC, c.cut_code ASC
            """,
            (episode["episode_id"],),
        )
        rows = list(cur.fetchall())

    if not rows:
        raise RuntimeError(f"No cuts found for {project_slug}/{episode_slug}")

    not_ready = [
        f"{r['scene_code']}-{r['cut_code']}({r['status']})"
        for r in rows
        if r["status"] != "approved" or not r["composited_s3_key"]
    ]
    if not_ready and not allow_partial:
        raise RuntimeError(
            "Episode has unapproved or uncomposited cuts (pass --allow-partial for rough cuts): "
            + ", ".join(not_ready)
        )

    approved = [r for r in rows if r["status"] == "approved" and r["composited_s3_key"]]
    if not approved:
        raise RuntimeError("Zero approved cuts with composited assets are available to assemble.")

    if not_ready and allow_partial:
        logger.warning(
            "Partial assembly: skipping %d unapproved cut(s): %s",
            len(not_ready),
            ", ".join(not_ready),
        )

    return episode, approved


def register_deliverable(
    conn: Any,
    *,
    project_id: str,
    bucket: str,
    kind: str,
    s3_key: str,
    sha256_hex: str,
    mime_type: str,
    width_px: int | None = None,
    height_px: int | None = None,
    duration_sec: float | None = None,
    fps: float | None = None,
    loudness_lufs: float | None = None,
) -> str:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO studio.assets (
              project_id, kind, s3_bucket, s3_key, sha256_hex, mime_type,
              width_px, height_px, duration_sec, fps, loudness_lufs
            )
            VALUES (%s, %s::studio.asset_type, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (project_id, s3_key)
            DO UPDATE SET mime_type = EXCLUDED.mime_type
            RETURNING id
            """,
            (
                project_id, kind, bucket, s3_key, sha256_hex, mime_type,
                width_px, height_px, duration_sec, fps, loudness_lufs,
            ),
        )
        return str(cur.fetchone()[0])


# ---------------------------------------------------------------------
# Stage A: Download, Verify & Build Exact-Sample Base Audio per Cut
# ---------------------------------------------------------------------
def stage_and_verify_cuts(
    rows: list[dict[str, Any]],
    store: ObjectStore,
    tmp_dir: Path,
    *,
    boundary_fade_ms: float = 8.0,
) -> tuple[list[AssembledCut], int]:
    cuts_dir = tmp_dir / "cuts"
    base_audio_dir = tmp_dir / "base_audio"
    cuts_dir.mkdir(parents=True, exist_ok=True)
    base_audio_dir.mkdir(parents=True, exist_ok=True)

    fade_sec = max(0.0, boundary_fade_ms / 1000.0)
    assembled: list[AssembledCut] = []
    cursor_frame = 0

    for idx, row in enumerate(rows):
        cut_key = f"{row['scene_code']}-{row['cut_code']}"
        local_mp4 = cuts_dir / f"cut_{idx:04d}.mp4"
        local_wav = base_audio_dir / f"cut_{idx:04d}.wav"

        store.download_file(row["composited_s3_key"], local_mp4)
        actual_sha = sha256_file(local_mp4)
        if row["composited_sha256"] and actual_sha != row["composited_sha256"]:
            raise RuntimeError(
                f"SHA-256 mismatch on {cut_key}: DB={row['composited_sha256']} actual={actual_sha}"
            )

        info = probe_media(local_mp4, count_frames=True)
        if info["width"] != TARGET_WIDTH or info["height"] != TARGET_HEIGHT:
            raise RuntimeError(
                f"Geometry mismatch on {cut_key}: expected {TARGET_WIDTH}x{TARGET_HEIGHT}, "
                f"got {info['width']}x{info['height']}"
            )
        if abs(info["fps"] - TARGET_FPS) > 0.05:
            raise RuntimeError(
                f"FPS mismatch on {cut_key}: expected {TARGET_FPS}, got {info['fps']:.3f}"
            )
        frame_count = int(info["nb_read_frames"] or 0)
        if frame_count < 1:
            raise RuntimeError(f"Zero decoded frames on {cut_key}")

        sample_count = frame_count * SAMPLES_PER_FRAME
        dur_sec = frame_count / TARGET_FPS
        spec = row["shot_spec_json"] or {}
        audio_cfg = spec.get("audio_and_dialogue") or {}
        replace_stem = bool(audio_cfg.get("replace_audio_stem", False))
        keep_embedded = bool(info["has_audio"]) and not replace_stem

        if keep_embedded:
            eff_fade = min(fade_sec, max(0.0, dur_sec / 4.0))
            fade_out_st = max(0.0, dur_sec - eff_fade)
            af = (
                f"aresample={SAMPLE_RATE},aformat=channel_layouts={CHANNEL_LAYOUT},"
                f"afade=t=in:st=0:d={eff_fade:.4f},"
                f"afade=t=out:st={fade_out_st:.4f}:d={eff_fade:.4f},"
                f"apad=whole_len={sample_count},atrim=end_sample={sample_count},"
                f"asetpts=PTS-STARTPTS"
            )
            _run([
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(local_mp4), "-vn", "-af", af,
                "-c:a", "pcm_s24le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
                str(local_wav),
            ])
        else:
            _make_silence_wav(local_wav, sample_count)

        rec_in_frame = cursor_frame
        rec_out_frame = cursor_frame + frame_count
        assembled.append(
            AssembledCut(
                seq_order=int(row["seq_order"]),
                cut_id=str(row["cut_id"]),
                scene_code=row["scene_code"],
                cut_code=row["cut_code"],
                cut_key=cut_key,
                reel_name=_sanitize_reel(row["scene_code"], row["cut_code"]),
                active_model=row["active_model"],
                continuity=row["continuity"],
                status=row["status"],
                source_s3_key=row["composited_s3_key"],
                expected_sha256=actual_sha,
                local_mp4=local_mp4,
                local_base_wav=local_wav,
                frame_count=frame_count,
                sample_count=sample_count,
                rec_in_frame=rec_in_frame,
                rec_out_frame=rec_out_frame,
                rec_in_sample=rec_in_frame * SAMPLES_PER_FRAME,
                rec_out_sample=rec_out_frame * SAMPLES_PER_FRAME,
                has_embedded_audio=bool(info["has_audio"]),
                keep_embedded_audio=keep_embedded,
                dialogue_lines=list(audio_cfg.get("lines") or []),
                bgm_cue=audio_cfg.get("bgm_cue"),
                foley_cues=list(audio_cfg.get("foley_cues") or []),
            )
        )
        cursor_frame = rec_out_frame

    return assembled, cursor_frame


# ---------------------------------------------------------------------
# Stage B: Sample-Exact Audio Buses, Sidechain Ducking & Two-Pass R128
# ---------------------------------------------------------------------
def _mix_delayed_stems(
    *,
    base_silence_wav: Path,
    stems: list[tuple[Path, int, float, int, float, float, bool]],
    total_samples: int,
    output_wav: Path,
    tmp_dir: Path,
    script_name: str,
) -> None:
    if not stems:
        output_wav.write_bytes(base_silence_wav.read_bytes())
        return

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(base_silence_wav)]
    filter_lines = [f"[0:a]aformat=sample_rates={SAMPLE_RATE}:channel_layouts={CHANNEL_LAYOUT}[sil]"]
    mix_labels = ["[sil]"]

    for i, (src_path, start_sample, gain_db, seg_samples, fade_in_s, fade_out_s, loop) in enumerate(stems, start=1):
        if loop:
            cmd += ["-stream_loop", "-1"]
        cmd += ["-i", str(src_path)]

        seg_dur = seg_samples / SAMPLE_RATE
        fi = min(max(0.0, fade_in_s), seg_dur / 2.0)
        fo = min(max(0.0, fade_out_s), seg_dur / 2.0)
        fo_st = max(0.0, seg_dur - fo)
        chain = [
            f"aresample={SAMPLE_RATE}",
            f"aformat=channel_layouts={CHANNEL_LAYOUT}",
            f"atrim=end_sample={seg_samples}",
            "asetpts=PTS-STARTPTS",
            f"volume={gain_db:.2f}dB",
        ]
        if fi > 0.0:
            chain.append(f"afade=t=in:st=0:d={fi:.4f}")
        if fo > 0.0:
            chain.append(f"afade=t=out:st={fo_st:.4f}:d={fo:.4f}")
        if start_sample > 0:
            chain.append(f"adelay={start_sample}S|{start_sample}S")

        lbl = f"[s{i}]"
        filter_lines.append(f"[{i}:a]{','.join(chain)}{lbl}")
        mix_labels.append(lbl)

    filter_lines.append(
        f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0:dropout_transition=0,"
        f"atrim=end_sample={total_samples},asetpts=PTS-STARTPTS[out]"
    )
    script_path = tmp_dir / script_name
    script_path.write_text(";\n".join(filter_lines), encoding="utf-8")

    cmd += [
        "-filter_complex_script", str(script_path),
        "-map", "[out]",
        "-c:a", "pcm_s24le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
        str(output_wav),
    ]
    _run(cmd)


def _extract_embedded_speech_windows(cut: AssembledCut, out_wav: Path) -> bool:
    """
    If a cut keeps embedded Kling audio and specifies dialogue line windows,
    extracts a voice-band-filtered copy masked to those timestamps for ducking.
    """
    if not cut.keep_embedded_audio or not cut.dialogue_lines:
        return False

    dur_sec = cut.frame_count / TARGET_FPS
    windows: list[str] = []
    for line in cut.dialogue_lines:
        st = max(0.0, float(line.get("start_sec", 0.0)))
        en = min(dur_sec, float(line.get("end_sec", 0.0)))
        if en > st:
            windows.append(f"between(t\\,{st:.3f}\\,{en:.3f})")
    if not windows:
        return False

    gate_expr = "+".join(windows)
    af = (
        f"highpass=f=180,lowpass=f=3800,"
        f"volume='if({gate_expr}\\,1\\,0)':eval=frame,"
        f"apad=whole_len={cut.sample_count},atrim=end_sample={cut.sample_count},"
        f"asetpts=PTS-STARTPTS"
    )
    _run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(cut.local_base_wav), "-af", af,
        "-c:a", "pcm_s24le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
        str(out_wav),
    ])
    return True


def build_master_audio(
    *,
    cuts: list[AssembledCut],
    total_frames: int,
    audio_plan: dict[str, Any],
    store: ObjectStore,
    tmp_dir: Path,
) -> tuple[Path, dict[str, Any]]:
    total_samples = total_frames * SAMPLES_PER_FRAME
    mix_cfg = audio_plan.get("mix_settings") or {}
    # Default to -14.0 LUFS per project policy; overridable per audio_plan.json (e.g., -16.0 or -23.0)
    target_lufs = float(mix_cfg.get("target_lufs", -14.0))
    target_tp = float(mix_cfg.get("target_tp", -1.5))
    target_lra = float(mix_cfg.get("target_lra", 11.0))
    duck_threshold = float(mix_cfg.get("duck_threshold", 0.03))
    duck_ratio = float(mix_cfg.get("duck_ratio", 6.0))
    duck_attack_ms = float(mix_cfg.get("duck_attack_ms", 25.0))
    duck_release_ms = float(mix_cfg.get("duck_release_ms", 350.0))
    duck_knee = float(mix_cfg.get("duck_knee", 4.0))

    audio_dir = tmp_dir / "audio_buses"
    stems_dir = tmp_dir / "stems"
    audio_dir.mkdir(parents=True, exist_ok=True)
    stems_dir.mkdir(parents=True, exist_ok=True)

    cut_map = {c.cut_key: c for c in cuts}
    silence_wav = audio_dir / "silence_full.wav"
    _make_silence_wav(silence_wav, total_samples)

    # 1. Concatenate per-cut base audio WAVs
    base_list = audio_dir / "base_concat.txt"
    base_list.write_text(
        "\n".join(f"file '{_escape_concat_path(c.local_base_wav)}'" for c in cuts) + "\n",
        encoding="utf-8",
    )
    base_bus = audio_dir / "base_bus.wav"
    _run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", str(base_list),
        "-af", f"apad=whole_len={total_samples},atrim=end_sample={total_samples},asetpts=PTS-STARTPTS",
        "-c:a", "pcm_s24le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
        str(base_bus),
    ])

    # 2. Build custom dialogue bus & ducking key entries
    dlg_stems_spec: list[tuple[Path, int, float, int, float, float, bool]] = []
    duck_stems_spec: list[tuple[Path, int, float, int, float, float, bool]] = []
    dlg_manifest: list[dict[str, Any]] = []

    for idx, entry in enumerate(audio_plan.get("dialogue_stems") or []):
        anchor = cut_map.get(entry.get("anchor_cut", ""))
        if not anchor:
            logger.warning(
                "Skipping dialogue stem %s: anchor_cut %s not in assembly",
                entry.get("stem_id"),
                entry.get("anchor_cut"),
            )
            continue
        dst = stems_dir / f"dlg_{idx:03d}.wav"
        src_ref = _resolve_audio_source(entry, store, dst)
        info = probe_media(dst, count_frames=False, require_video=False)
        if not info["has_audio"]:
            raise RuntimeError(f"Dialogue stem has no audio stream: {src_ref}")

        offset_samples = int(round(float(entry.get("offset_sec", 0.0)) * SAMPLE_RATE))
        start_sample = max(0, anchor.rec_in_sample + offset_samples)
        if start_sample >= total_samples:
            logger.warning("Skipping dialogue stem %s: starts past episode end", entry.get("stem_id"))
            continue

        raw_samples = max(1, int(round(info["duration_sec"] * SAMPLE_RATE)))
        seg_samples = min(raw_samples, total_samples - start_sample)
        gain_db = float(entry.get("gain_db", 0.0))
        stem_tuple = (dst, start_sample, gain_db, seg_samples, 0.01, 0.02, False)
        dlg_stems_spec.append(stem_tuple)
        duck_stems_spec.append(stem_tuple)
        dlg_manifest.append({
            "stem_id": entry.get("stem_id", f"dlg_{idx:03d}"),
            "speaker_code": entry.get("speaker_code"),
            "anchor_cut": anchor.cut_key,
            "source_ref": src_ref,
            "sha256": sha256_file(dst),
            "start_sample": start_sample,
            "duration_samples": seg_samples,
            "gain_db": gain_db,
        })

    # Include embedded Kling dialogue line windows in duck_key only (not re-mixed!)
    for idx, cut in enumerate(cuts):
        emb_key = stems_dir / f"emb_key_{idx:04d}.wav"
        if _extract_embedded_speech_windows(cut, emb_key):
            duck_stems_spec.append((emb_key, cut.rec_in_sample, 0.0, cut.sample_count, 0.0, 0.0, False))

    dlg_bus = audio_dir / "dlg_bus.wav"
    duck_key_bus = audio_dir / "duck_key_bus.wav"
    _mix_delayed_stems(
        base_silence_wav=silence_wav,
        stems=dlg_stems_spec,
        total_samples=total_samples,
        output_wav=dlg_bus,
        tmp_dir=audio_dir,
        script_name="dlg_bus.ffscript",
    )
    _mix_delayed_stems(
        base_silence_wav=silence_wav,
        stems=duck_stems_spec,
        total_samples=total_samples,
        output_wav=duck_key_bus,
        tmp_dir=audio_dir,
        script_name="duck_key_bus.ffscript",
    )

    # 3. Build BGM bus
    bgm_stems_spec: list[tuple[Path, int, float, int, float, float, bool]] = []
    bgm_manifest: list[dict[str, Any]] = []

    for idx, entry in enumerate(audio_plan.get("bgm_stems") or []):
        start_cut = cut_map.get(entry.get("start_cut", ""))
        end_cut = cut_map.get(entry.get("end_cut", entry.get("start_cut", "")))
        if not start_cut or not end_cut:
            logger.warning("Skipping BGM cue %s: start/end cut not in assembly", entry.get("cue_id"))
            continue
        dst = stems_dir / f"bgm_{idx:03d}.wav"
        src_ref = _resolve_audio_source(entry, store, dst)
        info = probe_media(dst, count_frames=False, require_video=False)
        if not info["has_audio"]:
            raise RuntimeError(f"BGM stem has no audio stream: {src_ref}")

        start_sample = max(0, start_cut.rec_in_sample + int(round(float(entry.get("start_offset_sec", 0.0)) * SAMPLE_RATE)))
        end_sample = min(total_samples, end_cut.rec_out_sample + int(round(float(entry.get("end_pad_sec", 0.0)) * SAMPLE_RATE)))
        seg_samples = end_sample - start_sample
        if seg_samples <= 0:
            continue

        loop = bool(entry.get("loop", False))
        if not loop:
            raw_samples = max(1, int(round(info["duration_sec"] * SAMPLE_RATE)))
            seg_samples = min(seg_samples, raw_samples)

        gain_db = float(entry.get("gain_db", -8.0))
        fi = float(entry.get("fade_in_sec", 0.5))
        fo = float(entry.get("fade_out_sec", 1.0))
        bgm_stems_spec.append((dst, start_sample, gain_db, seg_samples, fi, fo, loop))
        bgm_manifest.append({
            "cue_id": entry.get("cue_id", f"bgm_{idx:03d}"),
            "start_cut": start_cut.cut_key,
            "end_cut": end_cut.cut_key,
            "source_ref": src_ref,
            "sha256": sha256_file(dst),
            "start_sample": start_sample,
            "duration_samples": seg_samples,
            "gain_db": gain_db,
            "loop": loop,
        })

    bgm_bus = audio_dir / "bgm_bus.wav"
    _mix_delayed_stems(
        base_silence_wav=silence_wav,
        stems=bgm_stems_spec,
        total_samples=total_samples,
        output_wav=bgm_bus,
        tmp_dir=audio_dir,
        script_name="bgm_bus.ffscript",
    )

    # 4. Sidechain-duck BGM against duck_key_bus & sum all three buses
    premaster_wav = audio_dir / "premaster_mix.wav"
    mix_script = audio_dir / "final_duck_mix.ffscript"
    mix_script.write_text(
        ";\n".join([
            f"[0:a]aformat=sample_rates={SAMPLE_RATE}:channel_layouts={CHANNEL_LAYOUT}[base]",
            f"[1:a]aformat=sample_rates={SAMPLE_RATE}:channel_layouts={CHANNEL_LAYOUT}[dlg]",
            f"[2:a]aformat=sample_rates={SAMPLE_RATE}:channel_layouts={CHANNEL_LAYOUT}[bgm]",
            f"[3:a]aformat=sample_rates={SAMPLE_RATE}:channel_layouts={CHANNEL_LAYOUT}[key]",
            (
                f"[bgm][key]sidechaincompress="
                f"threshold={duck_threshold:.5f}:ratio={duck_ratio:.2f}:"
                f"attack={duck_attack_ms:.1f}:release={duck_release_ms:.1f}:"
                f"knee={duck_knee:.2f}:detection=rms:level_sc=1:makeup=1[bgm_ducked]"
            ),
            (
                f"[base][dlg][bgm_ducked]amix=inputs=3:duration=first:normalize=0:dropout_transition=0,"
                f"alimiter=limit=-1.0dB,atrim=end_sample={total_samples},asetpts=PTS-STARTPTS[mix]"
            ),
        ]),
        encoding="utf-8",
    )
    _run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(base_bus), "-i", str(dlg_bus), "-i", str(bgm_bus), "-i", str(duck_key_bus),
        "-filter_complex_script", str(mix_script),
        "-map", "[mix]",
        "-c:a", "pcm_s24le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
        str(premaster_wav),
    ])

    # 5. Two-pass EBU R128 / BS.1770 normalization on summed episode audio
    stats = measure_loudness_ebur128(
        premaster_wav, target_lufs=target_lufs, target_tp=target_tp, target_lra=target_lra
    )
    af_pass2, norm_applied = build_audio_filter_pass2(
        stats, target_lufs=target_lufs, target_tp=target_tp, target_lra=target_lra
    )
    af_pass2 += f",apad=whole_len={total_samples},atrim=end_sample={total_samples},asetpts=PTS-STARTPTS"

    master_wav = audio_dir / "master_mix.wav"
    _run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(premaster_wav), "-af", af_pass2,
        "-c:a", "pcm_s24le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
        str(master_wav),
    ])

    verify = measure_loudness_ebur128(
        master_wav, target_lufs=target_lufs, target_tp=target_tp, target_lra=target_lra
    )
    raw_tp = verify.get("input_tp")
    raw_lra = verify.get("input_lra")
    audio_summary = {
        "target_lufs": target_lufs,
        "target_tp_dbtp": target_tp,
        "target_lra_lu": target_lra,
        "normalization_applied": norm_applied,
        "measured_lufs": round(float(verify["input_i"]), 2) if _is_finite_lufs(verify.get("input_i", "-inf")) else None,
        "measured_true_peak_dbtp": round(float(raw_tp), 2) if raw_tp not in ("-inf", None) else None,
        "measured_lra_lu": round(float(raw_lra), 2) if raw_lra not in ("-inf", None) else None,
        "ducking": {
            "threshold": duck_threshold,
            "ratio": duck_ratio,
            "attack_ms": duck_attack_ms,
            "release_ms": duck_release_ms,
            "knee": duck_knee,
        },
        "bgm_stems": bgm_manifest,
        "dialogue_stems": dlg_manifest,
    }
    return master_wav, audio_summary


# ---------------------------------------------------------------------
# Stage C: Master Mux, CMX 3600 EDL & Manifest JSON
# ---------------------------------------------------------------------
def render_episode_master(
    *,
    cuts: list[AssembledCut],
    total_frames: int,
    master_wav: Path,
    output_mp4: Path,
    tmp_dir: Path,
    x264_threads: int = 4,
) -> dict[str, Any]:
    concat_txt = tmp_dir / "video_concat.txt"
    concat_txt.write_text(
        "\n".join(f"file '{_escape_concat_path(c.local_mp4)}'" for c in cuts) + "\n",
        encoding="utf-8",
    )
    _run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-fflags", "+bitexact",
        "-f", "concat", "-safe", "0", "-i", str(concat_txt),
        "-i", str(master_wav),
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", f"setpts=N/({TARGET_FPS}*TB),format=yuv420p",
        "-r", str(TARGET_FPS),
        "-fps_mode", "cfr",
        "-frames:v", str(total_frames),
        "-c:v", "libx264", "-preset", "slow", "-crf", "15",
        "-pix_fmt", "yuv420p",
        "-x264-params", f"threads={x264_threads}:deblock=-1,-1",
        "-colorspace", "bt709", "-color_primaries", "bt709",
        "-color_trc", "bt709", "-color_range", "tv",
        "-c:a", "aac", "-b:a", "256k", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
        "-flags", "+bitexact", "-map_metadata", "-1",
        "-movflags", "+faststart",
        str(output_mp4),
    ])

    out_info = probe_media(output_mp4, count_frames=True)
    if int(out_info["nb_read_frames"] or 0) != total_frames:
        raise RuntimeError(
            f"Final master frame count mismatch: expected {total_frames}, got {out_info['nb_read_frames']}"
        )
    return out_info


def build_cmx3600_edl(
    *,
    title: str,
    cuts: list[AssembledCut],
    record_tc_start: str = "01:00:00:00",
) -> str:
    rec_base = tc_to_frames(record_tc_start, TARGET_FPS)
    lines = [
        f"TITLE: {re.sub(r'[^A-Z0-9_]', '_', title.upper())[:60]}",
        "FCM: NON-DROP FRAME",
        "",
    ]
    for event_idx, cut in enumerate(cuts, start=1):
        channels = "AA/V " if cut.keep_embedded_audio else "V    "
        src_in = frames_to_tc(0, TARGET_FPS)
        src_out = frames_to_tc(cut.frame_count, TARGET_FPS)
        rec_in = frames_to_tc(rec_base + cut.rec_in_frame, TARGET_FPS)
        rec_out = frames_to_tc(rec_base + cut.rec_out_frame, TARGET_FPS)
        lines.append(
            f"{event_idx:03d}  {cut.reel_name:<8s} {channels} C        "
            f"{src_in} {src_out} {rec_in} {rec_out}"
        )
        lines.append(f"* FROM CLIP NAME: {cut.cut_key}_{cut.expected_sha256[:12]}.mp4")
        lines.append(
            f"* COMMENT: MODEL={cut.active_model} SHA256={cut.expected_sha256} "
            f"EMBED_AUDIO={'KEEP' if cut.keep_embedded_audio else 'REPLACED'}"
        )
        lines.append("")
    return "\n".join(lines)


def assemble_episode(
    *,
    db_uri: str,
    store: S3AssetClient,
    project_slug: str,
    episode_slug: str,
    audio_plan: dict[str, Any],
    x264_threads: int = 4,
    allow_partial: bool = False,
    lock_episode: bool = False,
    local_out_dir: Path | None = None,
) -> dict[str, Any]:
    import psycopg

    if lock_episode and allow_partial:
        raise ValueError("Cannot pass --lock-episode together with --allow-partial.")

    mix_cfg = audio_plan.get("mix_settings") or {}
    record_tc_start = str(mix_cfg.get("record_tc_start", "01:00:00:00"))
    boundary_fade_ms = float(mix_cfg.get("boundary_fade_ms", 8.0))
    rec_base = tc_to_frames(record_tc_start, TARGET_FPS)
    ffmpeg_ver = _get_ffmpeg_version()

    with psycopg.connect(db_uri, autocommit=False) as conn:
        episode, rows = fetch_episode_and_cuts(
            conn, project_slug, episode_slug, allow_partial=allow_partial
        )

        with tempfile.TemporaryDirectory(prefix="studio_asm_") as tmp:
            tmp_dir = Path(tmp)
            cuts, total_frames = stage_and_verify_cuts(
                rows, store, tmp_dir, boundary_fade_ms=boundary_fade_ms
            )
            master_wav, audio_summary = build_master_audio(
                cuts=cuts,
                total_frames=total_frames,
                audio_plan=audio_plan,
                store=store,
                tmp_dir=tmp_dir,
            )

            master_mp4 = tmp_dir / f"{project_slug}_{episode_slug}_master.mp4"
            out_info = render_episode_master(
                cuts=cuts,
                total_frames=total_frames,
                master_wav=master_wav,
                output_mp4=master_mp4,
                tmp_dir=tmp_dir,
                x264_threads=x264_threads,
            )

            edl_text = build_cmx3600_edl(
                title=f"{project_slug}_{episode_slug}",
                cuts=cuts,
                record_tc_start=record_tc_start,
            )
            edl_path = tmp_dir / f"{project_slug}_{episode_slug}.edl"
            edl_path.write_text(edl_text, encoding="utf-8")

            master_sha = sha256_file(master_mp4)
            edl_sha = sha256_file(edl_path)
            plan_sha = hashlib.sha256(
                json.dumps(audio_plan, sort_keys=True).encode("utf-8")
            ).hexdigest()
            recipe_sha = hashlib.sha256(
                json.dumps(
                    {
                        "cuts": [
                            (c.cut_id, c.expected_sha256, c.frame_count, c.keep_embedded_audio)
                            for c in cuts
                        ],
                        "audio_plan_sha256": plan_sha,
                        "x264_threads": x264_threads,
                        "ffmpeg": ffmpeg_ver,
                    },
                    sort_keys=True,
                ).encode("utf-8")
            ).hexdigest()

            prefix = f"projects/{project_slug}/episodes/{episode_slug}/masters"
            suffix = "partial" if allow_partial else "master"
            master_key = f"{prefix}/{episode_slug}_{suffix}_{master_sha[:12]}.mp4"
            edl_key = f"{prefix}/{episode_slug}_{suffix}_{edl_sha[:12]}.edl"

            manifest: dict[str, Any] = {
                "schema_version": "1.0.0",
                "assembled_at": datetime.now(timezone.utc).isoformat(),
                "partial_assembly": allow_partial,
                "project_slug": project_slug,
                "episode_slug": episode_slug,
                "episode_id": str(episode["episode_id"]),
                "bible_version": int(episode["bible_version"]),
                "resolution": f"{TARGET_WIDTH}x{TARGET_HEIGHT}",
                "fps": TARGET_FPS,
                "total_frames": total_frames,
                "total_duration_sec": round(total_frames / TARGET_FPS, 3),
                "record_tc_start": record_tc_start,
                "record_tc_end": frames_to_tc(rec_base + total_frames, TARGET_FPS),
                "determinism": {
                    "ffmpeg_version": ffmpeg_ver,
                    "x264_threads": x264_threads,
                    "audio_plan_sha256": plan_sha,
                    "recipe_sha256": recipe_sha,
                },
                "output": {
                    "master_s3_key": master_key,
                    "master_sha256": master_sha,
                    "edl_s3_key": edl_key,
                    "edl_sha256": edl_sha,
                    "master_lufs": audio_summary["measured_lufs"],
                    "master_true_peak_dbtp": audio_summary["measured_true_peak_dbtp"],
                },
                "audio_mix": audio_summary,
                "cuts": [
                    {
                        "seq_order": c.seq_order,
                        "cut_id": c.cut_id,
                        "cut_key": c.cut_key,
                        "reel_name": c.reel_name,
                        "active_model": c.active_model,
                        "continuity": c.continuity,
                        "source_s3_key": c.source_s3_key,
                        "source_sha256": c.expected_sha256,
                        "frame_count": c.frame_count,
                        "src_in_tc": frames_to_tc(0, TARGET_FPS),
                        "src_out_tc": frames_to_tc(c.frame_count, TARGET_FPS),
                        "rec_in_frame": c.rec_in_frame,
                        "rec_out_frame": c.rec_out_frame,
                        "rec_in_tc": frames_to_tc(rec_base + c.rec_in_frame, TARGET_FPS),
                        "rec_out_tc": frames_to_tc(rec_base + c.rec_out_frame, TARGET_FPS),
                        "embedded_audio_kept": c.keep_embedded_audio,
                        "bgm_cue": c.bgm_cue,
                        "foley_cues": c.foley_cues,
                    }
                    for c in cuts
                ],
            }

            manifest_path = tmp_dir / f"{project_slug}_{episode_slug}_manifest.json"
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            manifest_sha = sha256_file(manifest_path)
            manifest_key = f"{prefix}/{episode_slug}_{suffix}_{manifest_sha[:12]}_manifest.json"

            store.upload_file(master_mp4, master_key, "video/mp4")
            store.upload_file(edl_path, edl_key, "text/plain; charset=utf-8")
            store.upload_file(manifest_path, manifest_key, "application/json")

            if local_out_dir is not None:
                local_out_dir.mkdir(parents=True, exist_ok=True)
                for src in (master_mp4, edl_path, manifest_path):
                    (local_out_dir / src.name).write_bytes(src.read_bytes())

            with conn.transaction():
                master_asset_id = register_deliverable(
                    conn,
                    project_id=str(episode["project_id"]),
                    bucket=store.bucket,
                    kind="episode_master",
                    s3_key=master_key,
                    sha256_hex=master_sha,
                    mime_type="video/mp4",
                    width_px=out_info["width"],
                    height_px=out_info["height"],
                    duration_sec=round(total_frames / TARGET_FPS, 2),
                    fps=float(TARGET_FPS),
                    loudness_lufs=audio_summary["measured_lufs"],
                )
                edl_asset_id = register_deliverable(
                    conn,
                    project_id=str(episode["project_id"]),
                    bucket=store.bucket,
                    kind="episode_edl",
                    s3_key=edl_key,
                    sha256_hex=edl_sha,
                    mime_type="text/plain",
                )
                manifest_asset_id = register_deliverable(
                    conn,
                    project_id=str(episode["project_id"]),
                    bucket=store.bucket,
                    kind="episode_manifest",
                    s3_key=manifest_key,
                    sha256_hex=manifest_sha,
                    mime_type="application/json",
                )
                if lock_episode:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE studio.episodes SET status = 'locked' WHERE id = %s",
                            (episode["episode_id"],),
                        )

            return {
                "master_asset_id": master_asset_id,
                "edl_asset_id": edl_asset_id,
                "manifest_asset_id": manifest_asset_id,
                "master_s3_key": master_key,
                "edl_s3_key": edl_key,
                "manifest_s3_key": manifest_key,
                "total_frames": total_frames,
                "measured_lufs": audio_summary["measured_lufs"],
                "recipe_sha256": recipe_sha,
            }


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Deterministic FFmpeg episode assembler")
    parser.add_argument("--project", required=True, help="project slug")
    parser.add_argument("--episode", required=True, help="episode slug")
    parser.add_argument("--audio-plan", type=Path, help="optional path to audio_plan.json")
    parser.add_argument("--out-dir", type=Path, help="optional local directory to copy exports")
    parser.add_argument("--x264-threads", type=int, default=4, help="use 1 for strict cross-host bit-exact output")
    parser.add_argument("--allow-partial", action="store_true", help="assemble only approved cuts")
    parser.add_argument("--lock-episode", action="store_true", help="set studio.episodes.status='locked'")
    args = parser.parse_args()

    audio_plan: dict[str, Any] = {}
    if args.audio_plan:
        audio_plan = json.loads(args.audio_plan.read_text(encoding="utf-8"))

    store = S3AssetClient.from_env()
    db_uri = os.environ.get("STUDIO_DATABASE_URL") or os.environ["STUDIO_DB_URI"]
    result = assemble_episode(
        db_uri=db_uri,
        store=store,
        project_slug=args.project,
        episode_slug=args.episode,
        audio_plan=audio_plan,
        x264_threads=args.x264_threads,
        allow_partial=args.allow_partial,
        lock_episode=args.lock_episode,
        local_out_dir=args.out_dir,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

