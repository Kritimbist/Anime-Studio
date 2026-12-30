from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import psycopg
import pytest

STUDIO_ENGINE_ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = STUDIO_ENGINE_ROOT / "db" / "migrations"
MIGRATION_FILES = [
    "001_studio_schema.sql",
    "002_dispatcher_migration.sql",
    "003_assembly_migration.sql",
    "004_webhook_migration.sql",
    "005_ui_ingest_migration.sql",
]


# ---------------------------------------------------------------------
# Local Filesystem Stand-In for S3AssetClient / ObjectStore
# ---------------------------------------------------------------------
class LocalObjectStore:
    """Implements the subset of S3AssetClient used by provider, post-processor, and assembler."""

    def __init__(self, root: Path, bucket: str = "anime-studio-test") -> None:
        self.root = root
        self.bucket = bucket
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, s3_key: str) -> Path:
        full = self.root / self.bucket / s3_key
        full.parent.mkdir(parents=True, exist_ok=True)
        return full

    def presign_get_url(self, s3_key: str, expires_in: int = 3600) -> str:
        return f"mock://presigned/{self.bucket}/{s3_key}?exp={expires_in}"

    def upload_bytes(self, data: bytes, s3_key: str, content_type: str) -> str:
        del content_type
        self._path(s3_key).write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def upload_file(self, src: Path, s3_key: str, content_type: str) -> str:
        del content_type
        dst = self._path(s3_key)
        shutil.copyfile(src, dst)
        return hashlib.sha256(dst.read_bytes()).hexdigest()

    def download_file(self, s3_key: str, dest: Path) -> None:
        src = self._path(s3_key)
        if not src.exists():
            raise FileNotFoundError(f"Missing object in LocalObjectStore: {s3_key}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)


class InMemoryAssetRegistrar:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def register_asset(self, **kwargs: Any) -> str:
        asset_id = f"asset_{len(self.records) + 1:04d}"
        self.records.append({"id": asset_id, **kwargs})
        return asset_id


# ---------------------------------------------------------------------
# Synthetic FFmpeg Clip & Raw Frame-Diff Helpers
# ---------------------------------------------------------------------
def _ffmpeg_ok(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg failed: {' '.join(cmd)}\n{proc.stderr[-1000:]}")


def generate_synthetic_kling_clip(
    output_mp4: Path,
    *,
    width: int = 1888,
    height: int = 1072,
    fps: int = 24,
    duration_sec: float = 3.0,
    sine_freq_hz: int | None = 440,
    volume_db: float = -26.0,
    silent_audio: bool = False,
) -> Path:
    """Generates a deterministic testsrc2 + sine (or silent) MP4 mimicking raw Kling 4.5 output."""
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-fflags", "+bitexact",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={fps}:duration={duration_sec}",
    ]
    if silent_audio:
        cmd += ["-f", "lavfi", "-t", str(duration_sec), "-i", "anullsrc=r=48000:cl=stereo"]
    elif sine_freq_hz is not None:
        cmd += [
            "-f", "lavfi",
            "-i", f"sine=frequency={sine_freq_hz}:sample_rate=48000:duration={duration_sec}",
            "-af", f"volume={volume_db}dB,aformat=channel_layouts=stereo",
        ]

    cmd += [
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18",
        "-pix_fmt", "yuv420p", "-x264-params", "threads=1",
    ]
    if silent_audio or sine_freq_hz is not None:
        cmd += ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2", "-shortest"]
    else:
        cmd += ["-an"]

    cmd += ["-flags", "+bitexact", "-map_metadata", "-1", str(output_mp4)]
    _ffmpeg_ok(cmd)
    return output_mp4


def generate_synthetic_wav(
    output_wav: Path,
    *,
    duration_sec: float = 2.0,
    freq_hz: int = 220,
    volume_db: float = -12.0,
) -> Path:
    _ffmpeg_ok([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"sine=frequency={freq_hz}:sample_rate=48000:duration={duration_sec}",
        "-af", f"volume={volume_db}dB,aformat=channel_layouts=stereo",
        "-c:a", "pcm_s24le", "-ar", "48000", "-ac", "2",
        str(output_wav),
    ])
    return output_wav


def read_gray_frames(media_path: Path, *, width: int = 160, height: int = 90) -> list[bytes]:
    """Decodes video (or PNG) into raw 8-bit grayscale byte buffers without Pillow/NumPy."""
    proc = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", str(media_path),
            "-vf", f"format=rgb24,scale={width}:{height}:flags=area,format=gray",
            "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
        ],
        capture_output=True,
        check=True,
    )
    frame_size = width * height
    raw = proc.stdout
    return [raw[i : i + frame_size] for i in range(0, len(raw), frame_size)]


def mean_abs_diff(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


# ---------------------------------------------------------------------
# Pytest Fixtures
# ---------------------------------------------------------------------
@pytest.fixture
def local_store(tmp_path: Path) -> LocalObjectStore:
    return LocalObjectStore(tmp_path / "minio")


@pytest.fixture
def require_ffmpeg() -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe binaries not found on PATH")


@pytest.fixture(scope="session")
def test_db_uri() -> str:
    uri = os.getenv("TEST_DATABASE_URL")
    if not uri:
        if os.getenv("CI") == "true":
            pytest.fail("TEST_DATABASE_URL must be configured in CI.")
        pytest.skip("TEST_DATABASE_URL not set; skipping PostgreSQL tests.")
    return uri


@pytest.fixture(scope="session")
def pg_schema_ready(test_db_uri: str) -> str:
    # Execute migrations with autocommit=True so ALTER TYPE ... ADD VALUE runs outside a txn.
    with psycopg.connect(test_db_uri, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS studio CASCADE; DROP SCHEMA IF EXISTS langgraph CASCADE;")
            for fname in MIGRATION_FILES:
                sql_path = MIGRATIONS_DIR / fname
                if not sql_path.exists():
                    pytest.fail(f"Missing migration file: {sql_path}")
                cur.execute(sql_path.read_text(encoding="utf-8"))
    return test_db_uri


@pytest.fixture
def clean_db(pg_schema_ready: str) -> str:
    with psycopg.connect(pg_schema_ready, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                TRUNCATE TABLE
                  studio.webhook_events,
                  studio.cut_resume_commands,
                  studio.cut_reviews,
                  studio.generation_jobs,
                  studio.cuts,
                  studio.episodes,
                  studio.settei_entity_assets,
                  studio.settei_entities,
                  studio.project_bibles,
                  studio.assets,
                  studio.projects
                RESTART IDENTITY CASCADE
                """
            )
    return pg_schema_ready


def seed_minimal_project(conn: psycopg.Connection[Any], *, slug: str = "rainy_rooftop_drama") -> dict[str, str]:
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO studio.projects (slug, title) VALUES (%s, %s) RETURNING id",
                (slug, slug.replace("_", " ").title()),
            )
            project_id = str(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO studio.project_bibles (project_id, version, is_active, palette_json, visual_rules_md, audio_rules_md)
                VALUES (%s, 1, true, '{}'::jsonb, 'flat cel', 'solo piano')
                RETURNING id
                """,
                (project_id,),
            )
            bible_id = str(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO studio.episodes (project_id, ep_number, slug, title, bible_id, budget_cap_usd)
                VALUES (%s, 1, 'ep01', 'Episode 1', %s, 100.00)
                RETURNING id
                """,
                (project_id, bible_id),
            )
            episode_id = str(cur.fetchone()[0])

    return {"project_id": project_id, "bible_id": bible_id, "episode_id": episode_id}

