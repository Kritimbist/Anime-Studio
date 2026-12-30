from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Protocol


# ---------------------------------------------------------------------
# Storage & Asset-Registration Protocols (MinIO / S3 + PostgreSQL)
# ---------------------------------------------------------------------
class ObjectStore(Protocol):
    def download_file(self, s3_key: str, dest: Path) -> None: ...
    def upload_file(self, src: Path, s3_key: str, content_type: str) -> None: ...


class AssetRegistrar(Protocol):
    def register_asset(
        self,
        *,
        project_id: str,
        kind: str,
        s3_key: str,
        sha256_hex: str,
        mime_type: str,
        width_px: int,
        height_px: int,
        duration_sec: float | None,
        fps: float | None,
        loudness_lufs: float | None,
    ) -> str: ...


# ---------------------------------------------------------------------
# Low-Level Deterministic Helpers
# ---------------------------------------------------------------------
_JSON_BLOCK_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout)[-1200:]
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{tail}")
    return proc


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_target_size(size_str: str) -> tuple[int, int]:
    w_s, h_s = size_str.lower().split("x", maxsplit=1)
    w, h = int(w_s), int(h_s)
    if w % 2 != 0 or h % 2 != 0:
        raise ValueError(f"Target dimensions must be even for yuv420p: {size_str}")
    return w, h


def _parse_fps(rate_str: str) -> float:
    if "/" in rate_str:
        num, den = rate_str.split("/", maxsplit=1)
        return float(num) / float(den) if float(den) else 0.0
    return float(rate_str)


def probe_media(
    path: Path,
    *,
    count_frames: bool = False,
    require_video: bool = True,
) -> dict[str, Any]:
    cmd = [
        "ffprobe", "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
    ]
    if count_frames:
        cmd += ["-count_frames", "-select_streams", "v:0"]
    proc = _run(cmd + [str(path)])
    data = json.loads(proc.stdout)

    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)

    if require_video and not video:
        raise ValueError(f"No video stream found in {path}")
    if not video and not audio:
        raise ValueError(f"No media streams found in {path}")

    # -select_streams v:0 omits audio streams; check audio presence cleanly when count_frames=True
    has_audio = audio is not None
    if count_frames and not has_audio:
        a_proc = _run([
            "ffprobe", "-v", "error",
            "-select_streams", "a:0",
            "-show_entries", "stream=codec_type",
            "-of", "csv=p=0",
            str(path),
        ])
        has_audio = bool(a_proc.stdout.strip())

    if video:
        duration = float(video.get("duration") or data.get("format", {}).get("duration") or 0.0)
        fps = _parse_fps(video.get("r_frame_rate") or video.get("avg_frame_rate") or "0/1")
        nb_frames = int(video["nb_read_frames"]) if video.get("nb_read_frames") else None
        width = int(video["width"])
        height = int(video["height"])
    else:
        assert audio is not None
        duration = float(audio.get("duration") or data.get("format", {}).get("duration") or 0.0)
        fps = 0.0
        nb_frames = None
        width = 0
        height = 0

    return {
        "width": width,
        "height": height,
        "fps": fps,
        "duration_sec": duration,
        "nb_read_frames": nb_frames,
        "has_audio": has_audio,
    }


# ---------------------------------------------------------------------
# Filter Builders
# ---------------------------------------------------------------------
def build_scale_filter(
    src_w: int,
    src_h: int,
    dst_w: int,
    dst_h: int,
    scale_mode: str = "lanczos_crop_or_pad",
    crop_ar_tolerance: float = 0.02,
) -> str:
    """
    For Kling 4.5 1888x1072 -> 1920x1080:
      src_ar = 1.76119, dst_ar = 1.77778, rel_diff = 0.00933 (<= 0.02)
      -> scales to ~1920x1090 via Lanczos, center-crops ~5 px top/bottom.
    """
    src_ar = src_w / src_h
    dst_ar = dst_w / dst_h
    rel_diff = abs(src_ar - dst_ar) / dst_ar
    flags = "flags=lanczos+accurate_rnd+full_chroma_int"

    use_crop = (
        scale_mode == "lanczos_crop"
        or (scale_mode == "lanczos_crop_or_pad" and rel_diff <= crop_ar_tolerance)
    )
    if use_crop:
        return (
            f"scale={dst_w}:{dst_h}:{flags}:force_original_aspect_ratio=increase,"
            f"crop={dst_w}:{dst_h},setsar=1"
        )
    return (
        f"scale={dst_w}:{dst_h}:{flags}:force_original_aspect_ratio=decrease,"
        f"pad={dst_w}:{dst_h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
    )


def build_video_filter_chain(
    *,
    src_w: int,
    src_h: int,
    post_cfg: dict[str, Any],
    lut_path: Path | None = None,
) -> str:
    dst_w, dst_h = parse_target_size(post_cfg.get("target_size", "1920x1080"))
    container_fps = int(post_cfg.get("container_fps", 24))
    decimate_fps = int(post_cfg.get("decimate_fps", container_fps))
    scale_mode = post_cfg.get("scale_mode", "lanczos_crop_or_pad")

    if decimate_fps <= 0 or decimate_fps > container_fps:
        raise ValueError(f"Invalid decimate_fps={decimate_fps} for container_fps={container_fps}")

    filters: list[str] = ["setpts=PTS-STARTPTS"]

    # Step 1: Anime cadence decimation (24 -> 8 or 12 -> 24 CFR)
    if decimate_fps < container_fps:
        filters.append(f"fps={decimate_fps}:start_time=0:round=near")
    filters.append(f"fps={container_fps}:start_time=0:round=near")

    # Step 2: Lanczos geometry normalization to exact 1920x1080
    filters.append(build_scale_filter(src_w, src_h, dst_w, dst_h, scale_mode=scale_mode))

    # Step 3: Optional deterministic .cube LUT (escape ':' and '\' for FFmpeg parser)
    if lut_path is not None:
        if not lut_path.exists():
            raise FileNotFoundError(f"LUT file missing: {lut_path}")
        escaped = str(lut_path).replace("\\", "\\\\").replace(":", "\\:")
        filters.append(f"lut3d=file='{escaped}':interp=tetrahedral")

    filters.append("format=yuv420p")
    return ",".join(filters)


# ---------------------------------------------------------------------
# Two-Pass EBU R128 / BS.1770 Loudness Normalization
# ---------------------------------------------------------------------
def _is_finite_lufs(val_str: str) -> bool:
    try:
        v = float(val_str)
    except (TypeError, ValueError):
        return False
    return math.isfinite(v) and v > -70.0


def measure_loudness_ebur128(
    input_path: Path,
    *,
    target_lufs: float = -14.0,
    target_tp: float = -1.5,
    target_lra: float = 11.0,
) -> dict[str, str]:
    af = f"loudnorm=I={target_lufs:.2f}:TP={target_tp:.2f}:LRA={target_lra:.2f}:print_format=json"
    proc = _run([
        "ffmpeg", "-hide_banner", "-nostats",
        "-i", str(input_path),
        "-vn", "-af", af,
        "-f", "null", "-",
    ])
    matches = _JSON_BLOCK_RE.findall(proc.stderr)
    if not matches:
        raise RuntimeError(f"Could not parse loudnorm JSON from FFmpeg stderr for {input_path}")
    return json.loads(matches[-1])


def build_audio_filter_pass2(
    stats: dict[str, str] | None,
    *,
    target_lufs: float = -14.0,
    target_tp: float = -1.5,
    target_lra: float = 11.0,
) -> tuple[str, bool]:
    """Returns (af_string, normalized_applied). Bypasses loudnorm on near-silence."""
    if not stats or not _is_finite_lufs(stats.get("input_i", "-inf")):
        return "aresample=48000,aformat=channel_layouts=stereo,alimiter=limit=-1.5dB", False

    in_i = float(stats["input_i"])
    in_tp = float(stats["input_tp"])
    in_lra = max(0.0, float(stats["input_lra"]))
    in_thresh = float(stats["input_thresh"])
    offset = float(stats["target_offset"])

    af = (
        f"loudnorm=I={target_lufs:.2f}:TP={target_tp:.2f}:LRA={target_lra:.2f}"
        f":measured_I={in_i:.2f}:measured_TP={in_tp:.2f}:measured_LRA={in_lra:.2f}"
        f":measured_thresh={in_thresh:.2f}:offset={offset:.2f}"
        f":linear=true:print_format=summary,"
        f"aresample=48000,aformat=channel_layouts=stereo"
    )
    return af, True


# ---------------------------------------------------------------------
# Exact Last-Frame Extraction & Critic Frame Sampling
# ---------------------------------------------------------------------
def extract_exact_last_frame(
    video_path: Path,
    output_png: Path,
    *,
    total_frames: int | None = None,
) -> int:
    if total_frames is None:
        info = probe_media(video_path, count_frames=True)
        total_frames = info["nb_read_frames"]
    if not total_frames or total_frames < 1:
        raise RuntimeError(f"Unable to determine decoded frame count for {video_path}")

    last_idx = total_frames - 1
    _run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video_path),
        "-vf", f"select=eq(n\\,{last_idx})",
        "-frames:v", "1",
        "-update", "1",
        "-compression_level", "3",
        str(output_png),
    ])
    if not output_png.exists() or output_png.stat().st_size == 0:
        raise RuntimeError(f"Last-frame PNG extraction produced empty output for {video_path}")
    return last_idx


def extract_critic_sample_frames(
    draft_path: Path,
    timestamps_sec: list[float],
    out_dir: Path,
) -> list[dict[str, Any]]:
    """Extracts crisp PNG frames at qa_checklist.sample_timestamps_sec for the Vision-LLM critic."""
    info = probe_media(draft_path, count_frames=False)
    safe_max = max(0.0, info["duration_sec"] - 0.05)
    out_dir.mkdir(parents=True, exist_ok=True)

    extracted: list[dict[str, Any]] = []
    for idx, ts in enumerate(sorted(timestamps_sec)):
        clamped = min(max(0.0, float(ts)), safe_max)
        png_path = out_dir / f"sample_{idx:02d}_{clamped:.2f}s.png"
        _run([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{clamped:.3f}",
            "-i", str(draft_path),
            "-frames:v", "1",
            "-update", "1",
            str(png_path),
        ])
        extracted.append({"timestamp_sec": round(clamped, 2), "path": png_path})
    return extracted


# ---------------------------------------------------------------------
# Main Entrypoint (Plugs directly into studio_graph.post_process_cut)
# ---------------------------------------------------------------------
def make_post_process_fn(
    *,
    store: ObjectStore,
    registrar: AssetRegistrar,
    lut_resolver: Callable[[str | None], Path | None] = lambda _name: None,
    x264_threads: int = 4,  # set to 1 for strict cross-host bit-exact output
):
    def post_process_fn(
        *,
        project_id: str,
        project_slug: str,
        episode_slug: str,
        cut_code_key: str,  # e.g., 'S02-C014'
        input_s3_key: str,
        post_cfg: dict[str, Any],
    ) -> dict[str, Any]:
        target_lufs = float(post_cfg.get("target_lufs", -14.0))
        target_tp = float(post_cfg.get("target_tp", -1.5))
        target_lra = float(post_cfg.get("target_lra", 11.0))
        lut_path = lut_resolver(post_cfg.get("lut_preset"))

        with tempfile.TemporaryDirectory(prefix="studio_pp_") as tmp:
            tmp_dir = Path(tmp)
            src_mp4 = tmp_dir / "input.mp4"
            out_mp4 = tmp_dir / "composited.mp4"
            last_png = tmp_dir / "last_frame.png"

            store.download_file(input_s3_key, src_mp4)
            src_info = probe_media(src_mp4, count_frames=False)

            vf = build_video_filter_chain(
                src_w=src_info["width"],
                src_h=src_info["height"],
                post_cfg=post_cfg,
                lut_path=lut_path,
            )

            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-fflags", "+bitexact",
                "-i", str(src_mp4),
                "-map", "0:v:0",
                "-vf", vf,
                "-c:v", "libx264",
                "-preset", "slow",
                "-crf", "16",
                "-pix_fmt", "yuv420p",
                "-x264-params", f"threads={x264_threads}:deblock=-1,-1",
                "-colorspace", "bt709",
                "-color_primaries", "bt709",
                "-color_trc", "bt709",
                "-color_range", "tv",
                "-flags", "+bitexact",
                "-map_metadata", "-1",
            ]

            if src_info["has_audio"]:
                stats = measure_loudness_ebur128(
                    src_mp4,
                    target_lufs=target_lufs,
                    target_tp=target_tp,
                    target_lra=target_lra,
                )
                af, _applied = build_audio_filter_pass2(
                    stats,
                    target_lufs=target_lufs,
                    target_tp=target_tp,
                    target_lra=target_lra,
                )
                cmd += [
                    "-map", "0:a:0",
                    "-af", af,
                    "-c:a", "aac",
                    "-b:a", "192k",
                    "-ar", "48000",
                    "-ac", "2",
                    "-t", f"{src_info['duration_sec']:.6f}",
                ]
            else:
                cmd += ["-an"]

            cmd += ["-movflags", "+faststart", str(out_mp4)]
            _run(cmd)

            # Verify output metrics & extract exact final frame from graded output
            # Use count_frames=False so audio streams aren't filtered out by -select_streams v:0
            out_info = probe_media(out_mp4, count_frames=False)
            out_lufs: float | None = None
            if out_info["has_audio"]:
                verify = measure_loudness_ebur128(
                    out_mp4,
                    target_lufs=target_lufs,
                    target_tp=target_tp,
                    target_lra=target_lra,
                )
                raw_i = verify.get("input_i", "-inf")
                out_lufs = round(float(raw_i), 2) if _is_finite_lufs(raw_i) else None

            last_idx = extract_exact_last_frame(out_mp4, last_png)

            vid_sha = sha256_file(out_mp4)
            png_sha = sha256_file(last_png)
            base_prefix = f"projects/{project_slug}/episodes/{episode_slug}/composited/{cut_code_key}"
            comp_key = f"{base_prefix}_{vid_sha[:12]}.mp4"
            last_key = f"{base_prefix}_last_{png_sha[:12]}.png"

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
                duration_sec=round(out_info["duration_sec"], 2),
                fps=round(out_info["fps"], 2),
                loudness_lufs=out_lufs,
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
                "loudness_lufs": out_lufs,
                "resolution": f"{out_info['width']}x{out_info['height']}",
            }

    return post_process_fn

