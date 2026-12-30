from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from studio_engine.ui_jobs import enqueue_ui_job

router = APIRouter(prefix="/api", tags=["audio-master"])

S3_PRESIGN_TTL = int(os.getenv("S3_PRESIGN_TTL_SEC", "3600"))
MAX_AUDIO_BYTES = 100 * 1024 * 1024
ALLOWED_AUDIO_EXT = {".wav", ".mp3", ".flac", ".ogg", ".m4a"}


def _default_audio_plan(project_slug: str, episode_slug: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "project_slug": project_slug,
        "episode_slug": episode_slug,
        "mix_settings": {
            "target_lufs": -16.0,
            "target_tp": -1.5,
            "target_lra": 11.0,
            "duck_threshold": 0.03,
            "duck_ratio": 6.0,
            "duck_attack_ms": 25.0,
            "duck_release_ms": 350.0,
            "duck_knee": 4.0,
            "boundary_fade_ms": 8.0,
            "record_tc_start": "01:00:00:00",
        },
        "bgm_stems": [],
        "dialogue_stems": [],
    }


class AssembleRequest(BaseModel):
    allow_partial: bool = True
    lock_episode: bool = False
    x264_threads: int = Field(default=4, ge=1, le=16)


@router.get("/episodes/{episode_id}/audio-plan")
def get_audio_plan(episode_id: str, request: Request) -> dict[str, Any]:
    store = request.app.state.store
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT e.id, e.project_id, e.slug AS episode_slug, p.slug AS project_slug,
                       ap.plan_json, ap.updated_at
                FROM studio.episodes e
                JOIN studio.projects p ON p.id = e.project_id
                LEFT JOIN studio.audio_plans ap ON ap.episode_id = e.id
                WHERE e.id = %s
                """,
                (episode_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Episode not found.")

            plan = dict(row["plan_json"]) if row.get("plan_json") else _default_audio_plan(row["project_slug"], row["episode_slug"])

            cur.execute(
                """
                SELECT id, s3_key, mime_type, duration_sec::float AS duration_sec, created_at
                FROM studio.assets
                WHERE project_id = %s AND kind = 'audio_stem'
                ORDER BY created_at DESC
                """,
                (row["project_id"],),
            )
            stems = []
            for s in cur.fetchall():
                stems.append(
                    {
                        "asset_id": str(s["id"]),
                        "s3_key": s["s3_key"],
                        "filename": Path(s["s3_key"]).name,
                        "mime_type": s["mime_type"],
                        "duration_sec": s["duration_sec"],
                        "url": store.presign_get_url(s["s3_key"], S3_PRESIGN_TTL),
                    }
                )
    return {"episode_id": episode_id, "plan": plan, "available_stems": stems, "updated_at": row["updated_at"]}


@router.put("/episodes/{episode_id}/audio-plan")
def save_audio_plan(episode_id: str, body: dict[str, Any], request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT id, project_id FROM studio.episodes WHERE id = %s", (episode_id,))
                ep = cur.fetchone()
                if not ep:
                    raise HTTPException(status_code=404, detail="Episode not found.")
                cur.execute(
                    """
                    INSERT INTO studio.audio_plans (episode_id, project_id, plan_json, updated_at)
                    VALUES (%s, %s, %s, now())
                    ON CONFLICT (episode_id) DO UPDATE
                    SET plan_json = EXCLUDED.plan_json, updated_at = now()
                    RETURNING episode_id, plan_json, updated_at
                    """,
                    (ep["id"], ep["project_id"], Jsonb(body)),
                )
                return dict(cur.fetchone())


@router.post("/episodes/{episode_id}/audio-stems/upload")
async def upload_audio_stem(
    episode_id: str,
    request: Request,
    file: UploadFile = File(...),
) -> dict[str, Any]:
    filename = file.filename or "stem.wav"
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_AUDIO_EXT:
        raise HTTPException(status_code=400, detail=f"Unsupported audio type {ext!r}. Allowed: WAV, MP3, FLAC, OGG, M4A.")
    data = await file.read(MAX_AUDIO_BYTES + 1)
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Audio file exceeds 100 MB limit.")
    sha = hashlib.sha256(data).hexdigest()
    safe_stem = Path(filename).stem.replace(" ", "_")[:48]
    mime = file.content_type or "audio/wav"
    store = request.app.state.store

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT e.id, e.project_id, e.slug AS episode_slug, p.slug AS project_slug
                    FROM studio.episodes e
                    JOIN studio.projects p ON p.id = e.project_id
                    WHERE e.id = %s
                    """,
                    (episode_id,),
                )
                ep = cur.fetchone()
                if not ep:
                    raise HTTPException(status_code=404, detail="Episode not found.")
                s3_key = f"projects/{ep['project_slug']}/audio/{ep['episode_slug']}/{safe_stem}_{sha[:10]}{ext}"
                store.upload_bytes(data, s3_key, mime)
                cur.execute(
                    """
                    INSERT INTO studio.assets (project_id, kind, s3_bucket, s3_key, sha256_hex, mime_type)
                    VALUES (%s, 'audio_stem', %s, %s, %s, %s)
                    ON CONFLICT (project_id, s3_key) DO UPDATE SET sha256_hex = EXCLUDED.sha256_hex
                    RETURNING id
                    """,
                    (ep["project_id"], getattr(store, "bucket", "anime-studio"), s3_key, sha, mime),
                )
                asset_id = cur.fetchone()["id"]
    return {
        "asset_id": str(asset_id),
        "s3_key": s3_key,
        "filename": filename,
        "url": store.presign_get_url(s3_key, S3_PRESIGN_TTL),
    }


@router.post("/episodes/{episode_id}/assemble", status_code=status.HTTP_202_ACCEPTED)
def trigger_assemble(episode_id: str, body: AssembleRequest, request: Request) -> dict[str, Any]:
    if body.lock_episode and body.allow_partial:
        raise HTTPException(status_code=400, detail="Cannot lock episode when allow_partial=true.")

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT id, project_id FROM studio.episodes WHERE id = %s", (episode_id,))
            ep = cur.fetchone()
            if not ep:
                raise HTTPException(status_code=404, detail="Episode not found.")

            cur.execute(
                """
                SELECT scene_code, cut_code, status
                FROM studio.cuts
                WHERE episode_id = %s
                ORDER BY seq_order ASC
                """,
                (episode_id,),
            )
            cuts = list(cur.fetchall())
            if not cuts:
                raise HTTPException(status_code=409, detail="Episode has no cuts to assemble.")

            if not body.allow_partial:
                unapproved = [f"{c['scene_code']}-{c['cut_code']} ({c['status']})" for c in cuts if c["status"] != "approved"]
                if unapproved:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Cannot assemble final master while cuts are unapproved: {', '.join(unapproved[:10])}",
                    )

        return enqueue_ui_job(
            conn,
            project_id=str(ep["project_id"]),
            episode_id=str(ep["id"]),
            job_type="assemble_episode",
            payload=body.model_dump(),
        )


@router.get("/episodes/{episode_id}/deliverables")
def list_deliverables(episode_id: str, request: Request) -> list[dict[str, Any]]:
    store = request.app.state.store
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT e.slug AS episode_slug, p.id AS project_id
                FROM studio.episodes e
                JOIN studio.projects p ON p.id = e.project_id
                WHERE e.id = %s
                """,
                (episode_id,),
            )
            ep = cur.fetchone()
            if not ep:
                raise HTTPException(status_code=404, detail="Episode not found.")

            pattern = f"%{ep['episode_slug']}%"
            cur.execute(
                """
                SELECT id, kind, s3_key, sha256_hex, mime_type,
                       width_px, height_px, duration_sec::float AS duration_sec,
                       fps::float AS fps, loudness_lufs::float AS loudness_lufs, created_at
                FROM studio.assets
                WHERE project_id = %s
                  AND kind IN ('episode_master', 'episode_edl', 'episode_manifest')
                  AND s3_key LIKE %s
                ORDER BY created_at DESC
                LIMIT 50
                """,
                (ep["project_id"], pattern),
            )
            rows = []
            for r in cur.fetchall():
                item = dict(r)
                item["filename"] = Path(r["s3_key"]).name
                item["url"] = store.presign_get_url(r["s3_key"], S3_PRESIGN_TTL)
                rows.append(item)
            return rows

