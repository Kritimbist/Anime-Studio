from __future__ import annotations

import math
import tempfile
from pathlib import Path
from typing import Any, Literal

from studio_engine.postprocess.worker import (
    AssetRegistrar,
    ObjectStore,
    _run,
    extract_exact_last_frame,
    probe_media,
    sha256_file,
)

EasingName = Literal["linear", "smoothstep"]


def _progress_expr(var_expr: str, easing: EasingName) -> str:
    p = f"clip({var_expr},0,1)"
    if easing == "smoothstep":
        return f"({p}*{p}*(3-2*{p}))"
    return p


def _lerp_expr(start: float, end: float, prog_expr: str) -> str:
    if abs(end - start) < 1e-6:
        return f"{start:.5f}"
    return f"({start:.5f}+({end - start:.5f})*{prog_expr})"


def _encode_motion_and_register(
    *,
    ffmpeg_cmd: list[str],
    out_mp4: Path,
    last_png: Path,
    total_frames: int,
    fps: int,
    project_id: str,
    project_slug: str,
    episode_slug: str,
    cut_code_key: str,
    mode_tag: str,
    store: ObjectStore,
    registrar: AssetRegistrar,
) -> dict[str, Any]:
    _run(ffmpeg_cmd)
    out_info = probe_media(out_mp4, count_frames=True)
    if int(out_info["nb_read_frames"] or 0) != total_frames:
        raise RuntimeError(
            f"{mode_tag} frame mismatch on {cut_code_key}: expected {total_frames}, got {out_info['nb_read_frames']}"
        )

    last_idx = extract_exact_last_frame(out_mp4, last_png, total_frames=total_frames)
    vid_sha = sha256_file(out_mp4)
    png_sha = sha256_file(last_png)
    prefix = f"projects/{project_slug}/episodes/{episode_slug}/composited/{cut_code_key}_{mode_tag}"
    comp_key = f"{prefix}_{vid_sha[:12]}.mp4"
    last_key = f"{prefix}_last_{png_sha[:12]}.png"

    store.upload_file(out_mp4, comp_key, "video/mp4")
    store.upload_file(last_png, last_key, "image/png")

    comp_asset_id = registrar.register_asset(
        project_id=project_id,
        kind="composited_cut",
        s3_key=comp_key,
        sha256_hex=vid_sha,
        mime_type="video/mp4",
        width_px=out_info["width"],
        height_px=out_info["height"],
        duration_sec=round(total_frames / fps, 2),
        fps=float(fps),
        loudness_lufs=None,
    )
    last_asset_id = registrar.register_asset(
        project_id=project_id,
        kind="last_frame_extract",
        s3_key=last_key,
        sha256_hex=png_sha,
        mime_type="image/png",
        width_px=out_info["width"],
        height_px=out_info["height"],
        duration_sec=None,
        fps=None,
        loudness_lufs=None,
    )
    return {
        "composited_asset_id": comp_asset_id,
        "last_frame_asset_id": last_asset_id,
        "composited_s3_key": comp_key,
        "last_frame_s3_key": last_key,
        "last_frame_index": last_idx,
        "render_mode": mode_tag,
    }


def render_still_ken_burns(
    *,
    image_s3_key: str,
    duration_sec: float,
    motion_cfg: dict[str, Any],
    project_id: str,
    project_slug: str,
    episode_slug: str,
    cut_code_key: str,
    store: ObjectStore,
    registrar: AssetRegistrar,
    width: int = 1920,
    height: int = 1080,
    fps: int = 24,
    supersample_width: int = 3840,
    x264_threads: int = 1,
    preset: str = "fast",
) -> dict[str, Any]:
    """
    Renders a single still image into a 1920x1080 24 fps MP4 using FFmpeg zoompan.
    motion_cfg keys: start_zoom, end_zoom, start_x, end_x, start_y, end_y, easing, decimate_fps.
    """
    total_frames = max(1, int(round(duration_sec * fps)))
    dur_exact = total_frames / fps
    denom = max(1, total_frames - 1)
    easing: EasingName = motion_cfg.get("easing", "smoothstep")
    decimate_fps = int(motion_cfg.get("decimate_fps", fps))

    prog = _progress_expr(f"(on-1)/{denom}", easing)
    z_expr = _lerp_expr(float(motion_cfg.get("start_zoom", 1.0)), float(motion_cfg.get("end_zoom", 1.08)), prog)
    px_expr = _lerp_expr(float(motion_cfg.get("start_x", 0.5)), float(motion_cfg.get("end_x", 0.5)), prog)
    py_expr = _lerp_expr(float(motion_cfg.get("start_y", 0.5)), float(motion_cfg.get("end_y", 0.5)), prog)

    vf_parts = [
        "format=rgb24",
        f"scale={supersample_width}:-2:flags=lanczos",
        f"zoompan=z='{z_expr}':x='(iw-iw/zoom)*{px_expr}':y='(ih-ih/zoom)*{py_expr}':d={total_frames}:s={width}x{height}:fps={fps}",
        "setsar=1",
    ]
    if 0 < decimate_fps < fps:
        vf_parts.append(f"fps={decimate_fps}:start_time=0:round=near")
        vf_parts.append(f"fps={fps}:start_time=0:round=near")
    vf_parts.append("format=yuv420p")

    with tempfile.TemporaryDirectory(prefix="studio_kb_") as tmp:
        tmp_dir = Path(tmp)
        src_img = tmp_dir / "still.png"
        out_mp4 = tmp_dir / "ken_burns.mp4"
        last_png = tmp_dir / "last_frame.png"
        store.download_file(image_s3_key, src_img)

        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-fflags", "+bitexact",
            "-i", str(src_img),
            "-f", "lavfi", "-t", f"{dur_exact:.6f}", "-i", "anullsrc=r=48000:cl=stereo",
            "-map", "0:v:0", "-map", "1:a:0",
            "-vf", ",".join(vf_parts),
            "-frames:v", str(total_frames), "-r", str(fps), "-fps_mode", "cfr",
            "-c:v", "libx264", "-preset", preset, "-crf", "14",
            "-pix_fmt", "yuv420p", "-x264-params", f"threads={x264_threads}:deblock=-1,-1",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-flags", "+bitexact", "-map_metadata", "-1", "-movflags", "+faststart",
            str(out_mp4),
        ]
        return _encode_motion_and_register(
            ffmpeg_cmd=cmd, out_mp4=out_mp4, last_png=last_png,
            total_frames=total_frames, fps=fps,
            project_id=project_id, project_slug=project_slug,
            episode_slug=episode_slug, cut_code_key=cut_code_key,
            mode_tag="kb", store=store, registrar=registrar,
        )


def render_parallax_2_5d(
    *,
    layers: list[dict[str, Any]],
    duration_sec: float,
    motion_cfg: dict[str, Any],
    project_id: str,
    project_slug: str,
    episode_slug: str,
    cut_code_key: str,
    store: ObjectStore,
    registrar: AssetRegistrar,
    width: int = 1920,
    height: int = 1080,
    fps: int = 24,
    x264_threads: int = 1,
    preset: str = "fast",
) -> dict[str, Any]:
    """
    Composites ordered back-to-front PNG/RGBA layers with independent horizontal/vertical drift.
    Each layer dict: {s3_key, scale (>=1.0), start_x, end_x, start_y, end_y}.
    """
    if not layers:
        raise ValueError("parallax_2_5d requires at least one layer.")

    total_frames = max(1, int(round(duration_sec * fps)))
    dur_exact = total_frames / fps
    easing: EasingName = motion_cfg.get("easing", "smoothstep")
    decimate_fps = int(motion_cfg.get("decimate_fps", fps))
    prog = _progress_expr(f"t/{max(dur_exact, 1e-4):.6f}", easing)

    with tempfile.TemporaryDirectory(prefix="studio_px_") as tmp:
        tmp_dir = Path(tmp)
        out_mp4 = tmp_dir / "parallax.mp4"
        last_png = tmp_dir / "last_frame.png"

        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-fflags", "+bitexact",
            "-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r={fps}:d={dur_exact:.6f}",
            "-f", "lavfi", "-t", f"{dur_exact:.6f}", "-i", "anullsrc=r=48000:cl=stereo",
        ]
        filter_lines = ["[0:v]format=rgba[base0]"]
        prev_label = "base0"

        for idx, layer in enumerate(layers):
            local_png = tmp_dir / f"layer_{idx:02d}.png"
            store.download_file(layer["s3_key"], local_png)
            cmd += ["-loop", "1", "-t", f"{dur_exact:.6f}", "-i", str(local_png)]

            in_idx = idx + 2
            scale = max(1.0, float(layer.get("scale", 1.12)))
            lw = math.ceil(width * scale / 2) * 2
            lh = math.ceil(height * scale / 2) * 2
            px = _lerp_expr(float(layer.get("start_x", 0.5)), float(layer.get("end_x", 0.5)), prog)
            py = _lerp_expr(float(layer.get("start_y", 0.5)), float(layer.get("end_y", 0.5)), prog)

            scaled_lbl = f"L{idx}"
            next_lbl = f"base{idx + 1}"
            filter_lines.append(
                f"[{in_idx}:v]format=rgba,scale={lw}:{lh}:flags=lanczos:force_original_aspect_ratio=increase[{scaled_lbl}]"
            )
            filter_lines.append(
                f"[{prev_label}][{scaled_lbl}]overlay=x='(W-w)*{px}':y='(H-h)*{py}':eval=frame:shortest=1[{next_lbl}]"
            )
            prev_label = next_lbl

        tail = ["setsar=1"]
        if 0 < decimate_fps < fps:
            tail.append(f"fps={decimate_fps}:start_time=0:round=near")
            tail.append(f"fps={fps}:start_time=0:round=near")
        tail.append("format=yuv420p")
        filter_lines.append(f"[{prev_label}]{','.join(tail)}[vout]")

        script_path = tmp_dir / "parallax.ffscript"
        script_path.write_text(";\n".join(filter_lines), encoding="utf-8")

        cmd += [
            "-filter_complex_script", str(script_path),
            "-map", "[vout]", "-map", "1:a:0",
            "-frames:v", str(total_frames), "-r", str(fps), "-fps_mode", "cfr",
            "-c:v", "libx264", "-preset", preset, "-crf", "14",
            "-pix_fmt", "yuv420p", "-x264-params", f"threads={x264_threads}:deblock=-1,-1",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-flags", "+bitexact", "-map_metadata", "-1", "-movflags", "+faststart",
            str(out_mp4),
        ]
        return _encode_motion_and_register(
            ffmpeg_cmd=cmd, out_mp4=out_mp4, last_png=last_png,
            total_frames=total_frames, fps=fps,
            project_id=project_id, project_slug=project_slug,
            episode_slug=episode_slug, cut_code_key=cut_code_key,
            mode_tag="px", store=store, registrar=registrar,
        )

