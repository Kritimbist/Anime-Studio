from __future__ import annotations

import array
import math
import subprocess
from pathlib import Path

import pytest

from studio_engine.postprocess.assemble_episode import (
    SAMPLE_RATE,
    SAMPLES_PER_FRAME,
    TARGET_FPS,
    AssembledCut,
    _make_silence_wav,
    build_master_audio,
)
from tests.conftest import LocalObjectStore


def _ffmpeg_ok(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg failed: {' '.join(cmd)}\n{proc.stderr[-1000:]}")


def generate_exact_tone_wav(
    output_wav: Path,
    *,
    freq_hz: float,
    amplitude: float,
    duration_sec: float,
) -> Path:
    """Uses aevalsrc + unity pan duplication so both L and R channels have exact peak `amplitude`."""
    _ffmpeg_ok([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi",
        "-i", f"aevalsrc={amplitude}*sin(2*PI*{freq_hz}*t):s={SAMPLE_RATE}:d={duration_sec}",
        "-af", "pan=stereo|c0=c0|c1=c0",
        "-c:a", "pcm_s24le", "-ar", str(SAMPLE_RATE), "-ac", "2",
        str(output_wav),
    ])
    return output_wav


def generate_delayed_tone_wav(
    output_wav: Path,
    *,
    freq_hz: float,
    amplitude: float,
    tone_duration_sec: float,
    start_sec: float,
    total_duration_sec: float,
) -> Path:
    delay_samples = int(round(start_sec * SAMPLE_RATE))
    total_samples = int(round(total_duration_sec * SAMPLE_RATE))
    _ffmpeg_ok([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi",
        "-i", f"aevalsrc={amplitude}*sin(2*PI*{freq_hz}*t):s={SAMPLE_RATE}:d={tone_duration_sec}",
        "-af", (
            f"pan=stereo|c0=c0|c1=c0,"
            f"adelay={delay_samples}S|{delay_samples}S,"
            f"apad=whole_len={total_samples},atrim=end_sample={total_samples},"
            f"asetpts=PTS-STARTPTS"
        ),
        "-c:a", "pcm_s24le", "-ar", str(SAMPLE_RATE), "-ac", "2",
        str(output_wav),
    ])
    return output_wav


def measure_tone_dbfs(wav_path: Path, *, freq_hz: int, start_sec: float, end_sec: float) -> float:
    """Sample-exact single-bin DFT RMS measurement in dBFS on the left channel."""
    n_start = int(round(start_sec * SAMPLE_RATE))
    n_end = int(round(end_sec * SAMPLE_RATE))
    n_samples = n_end - n_start
    if n_samples <= 0:
        raise ValueError("Measurement window must have positive length.")

    proc = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", str(wav_path),
            "-af", f"atrim=start_sample={n_start}:end_sample={n_end},asetpts=PTS-STARTPTS",
            "-f", "f32le", "-acodec", "pcm_f32le", "-ar", str(SAMPLE_RATE), "-ac", "2",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
    )
    interleaved = array.array("f")
    interleaved.frombytes(proc.stdout)
    mono = interleaved[0::2]
    assert len(mono) == n_samples, f"Expected {n_samples} samples, got {len(mono)}"

    omega = 2.0 * math.pi * freq_hz / SAMPLE_RATE
    cos_sum = 0.0
    sin_sum = 0.0
    for idx, sample in enumerate(mono):
        angle = omega * idx
        cos_sum += sample * math.cos(angle)
        sin_sum += sample * math.sin(angle)

    peak = (2.0 / n_samples) * math.hypot(cos_sum, sin_sum)
    rms = peak / math.sqrt(2.0)
    return 20.0 * math.log10(max(rms, 1e-12))


def _make_test_cut(
    *,
    base_wav: Path,
    dummy_mp4: Path,
    duration_sec: float,
    keep_embedded_audio: bool,
    dialogue_lines: list[dict],
) -> AssembledCut:
    frames = int(round(duration_sec * TARGET_FPS))
    samples = frames * SAMPLES_PER_FRAME
    return AssembledCut(
        seq_order=1,
        cut_id="cut-001",
        scene_code="S01",
        cut_code="C001",
        cut_key="S01-C001",
        reel_name="S01C001",
        active_model="kling_4_5_preview",
        continuity="independent",
        status="approved",
        source_s3_key="cuts/S01-C001.mp4",
        expected_sha256="a" * 64,
        local_mp4=dummy_mp4,
        local_base_wav=base_wav,
        frame_count=frames,
        sample_count=samples,
        rec_in_frame=0,
        rec_out_frame=frames,
        rec_in_sample=0,
        rec_out_sample=samples,
        has_embedded_audio=keep_embedded_audio,
        keep_embedded_audio=keep_embedded_audio,
        dialogue_lines=dialogue_lines,
        bgm_cue="duck_test_bgm",
        foley_cues=[],
    )


@pytest.mark.ffmpeg
def test_custom_dialogue_stem_sidechain_ducks_bgm_in_db(
    require_ffmpeg,
    tmp_path: Path,
    local_store: LocalObjectStore,
) -> None:
    duration_sec = 8.0
    total_frames = int(duration_sec * TARGET_FPS)
    total_samples = total_frames * SAMPLES_PER_FRAME

    base_silence = tmp_path / "base_silence.wav"
    _make_silence_wav(base_silence, total_samples)
    bgm_wav = generate_exact_tone_wav(tmp_path / "bgm_200hz.wav", freq_hz=200, amplitude=0.12, duration_sec=duration_sec)
    dlg_wav = generate_exact_tone_wav(tmp_path / "dlg_2000hz.wav", freq_hz=2000, amplitude=0.25, duration_sec=2.0)

    local_store.upload_file(bgm_wav, "audio/bgm/duck_200hz.wav", "audio/wav")
    local_store.upload_file(dlg_wav, "audio/dlg/line_2000hz.wav", "audio/wav")

    cut = _make_test_cut(
        base_wav=base_silence,
        dummy_mp4=tmp_path / "unused.mp4",
        duration_sec=duration_sec,
        keep_embedded_audio=False,
        dialogue_lines=[],
    )
    mix_settings = {
        "target_lufs": -16.0,
        "target_tp": -1.5,
        # Wide LRA keeps pass-2 loudnorm strictly linear for step-function test tones
        "target_lra": 20.0,
        "duck_threshold": 0.03,
        "duck_ratio": 6.0,
        "duck_attack_ms": 25.0,
        "duck_release_ms": 350.0,
        "duck_knee": 4.0,
    }
    bgm_entry = {
        "cue_id": "duck_test_bgm",
        "s3_key": "audio/bgm/duck_200hz.wav",
        "start_cut": "S01-C001",
        "end_cut": "S01-C001",
        "gain_db": 0.0,
        "fade_in_sec": 0.1,
        "fade_out_sec": 0.1,
        "loop": False,
    }

    master_wav, summary = build_master_audio(
        cuts=[cut],
        total_frames=total_frames,
        audio_plan={
            "mix_settings": mix_settings,
            "bgm_stems": [bgm_entry],
            "dialogue_stems": [{
                "stem_id": "line_1",
                "speaker_code": "CHR-01",
                "s3_key": "audio/dlg/line_2000hz.wav",
                "anchor_cut": "S01-C001",
                "offset_sec": 2.0,
                "gain_db": 0.0,
            }],
        },
        store=local_store,
        tmp_dir=tmp_path / "run_ducked",
    )
    assert summary["normalization_applied"] is True

    pre_bgm_db = measure_tone_dbfs(master_wav, freq_hz=200, start_sec=0.5, end_sec=1.5)
    during_bgm_db = measure_tone_dbfs(master_wav, freq_hz=200, start_sec=2.5, end_sec=3.5)
    post_bgm_db = measure_tone_dbfs(master_wav, freq_hz=200, start_sec=6.0, end_sec=7.0)
    attenuation_db = pre_bgm_db - during_bgm_db

    assert 9.0 <= attenuation_db <= 17.5, (
        f"Expected 9.0-17.5 dB BGM attenuation during dialogue, got {attenuation_db:.2f} dB "
        f"(pre={pre_bgm_db:.2f}, during={during_bgm_db:.2f}, post={post_bgm_db:.2f})"
    )
    assert abs(post_bgm_db - pre_bgm_db) <= 1.0

    assert measure_tone_dbfs(master_wav, freq_hz=2000, start_sec=2.5, end_sec=3.5) > -25.0
    assert measure_tone_dbfs(master_wav, freq_hz=2000, start_sec=0.5, end_sec=1.5) < -70.0
    assert measure_tone_dbfs(master_wav, freq_hz=2000, start_sec=6.0, end_sec=7.0) < -70.0

    ctrl_wav, _ = build_master_audio(
        cuts=[cut],
        total_frames=total_frames,
        audio_plan={"mix_settings": mix_settings, "bgm_stems": [bgm_entry], "dialogue_stems": []},
        store=local_store,
        tmp_dir=tmp_path / "run_control",
    )
    ctrl_pre = measure_tone_dbfs(ctrl_wav, freq_hz=200, start_sec=0.5, end_sec=1.5)
    ctrl_mid = measure_tone_dbfs(ctrl_wav, freq_hz=200, start_sec=2.5, end_sec=3.5)
    ctrl_post = measure_tone_dbfs(ctrl_wav, freq_hz=200, start_sec=6.0, end_sec=7.0)
    assert abs(ctrl_pre - ctrl_mid) <= 0.5
    assert abs(ctrl_pre - ctrl_post) <= 0.5


@pytest.mark.ffmpeg
def test_embedded_kling_speech_window_sidechain_ducks_bgm(
    require_ffmpeg,
    tmp_path: Path,
    local_store: LocalObjectStore,
) -> None:
    duration_sec = 8.0
    total_frames = int(duration_sec * TARGET_FPS)

    embedded_wav = generate_delayed_tone_wav(
        tmp_path / "embedded_speech.wav",
        freq_hz=2000,
        amplitude=0.25,
        tone_duration_sec=2.0,
        start_sec=2.0,
        total_duration_sec=duration_sec,
    )
    bgm_wav = generate_exact_tone_wav(tmp_path / "bgm_emb.wav", freq_hz=200, amplitude=0.12, duration_sec=duration_sec)
    local_store.upload_file(bgm_wav, "audio/bgm/emb_200hz.wav", "audio/wav")

    cut = _make_test_cut(
        base_wav=embedded_wav,
        dummy_mp4=tmp_path / "unused.mp4",
        duration_sec=duration_sec,
        keep_embedded_audio=True,
        dialogue_lines=[{"speaker_code": "CHR-01", "start_sec": 2.0, "end_sec": 4.0, "text": "Line"}],
    )
    master_wav, _ = build_master_audio(
        cuts=[cut],
        total_frames=total_frames,
        audio_plan={
            "mix_settings": {
                "target_lufs": -16.0,
                "target_tp": -1.5,
                "target_lra": 20.0,
                "duck_threshold": 0.03,
                "duck_ratio": 6.0,
                "duck_attack_ms": 25.0,
                "duck_release_ms": 350.0,
                "duck_knee": 4.0,
            },
            "bgm_stems": [{
                "cue_id": "duck_test_bgm",
                "s3_key": "audio/bgm/emb_200hz.wav",
                "start_cut": "S01-C001",
                "end_cut": "S01-C001",
                "gain_db": 0.0,
                "fade_in_sec": 0.1,
                "fade_out_sec": 0.1,
                "loop": False,
            }],
            "dialogue_stems": [],
        },
        store=local_store,
        tmp_dir=tmp_path / "run_embedded",
    )

    pre_db = measure_tone_dbfs(master_wav, freq_hz=200, start_sec=0.5, end_sec=1.5)
    during_db = measure_tone_dbfs(master_wav, freq_hz=200, start_sec=2.5, end_sec=3.5)
    post_db = measure_tone_dbfs(master_wav, freq_hz=200, start_sec=6.0, end_sec=7.0)

    assert 9.0 <= (pre_db - during_db) <= 17.5
    assert abs(post_db - pre_db) <= 1.0

