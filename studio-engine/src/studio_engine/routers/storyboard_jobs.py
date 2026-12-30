from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile, status
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, ValidationError

from studio_engine.schemas.ekonte import CutShotSpec
from studio_engine.ui_jobs import enqueue_ui_job

router = APIRouter(prefix="/api", tags=["storyboard-jobs"])

S3_PRESIGN_TTL = int(os.getenv("S3_PRESIGN_TTL_SEC", "3600"))
MAX_IMAGE_BYTES = 20 * 1024 * 1024


def _presign_job_result(store: Any, job: dict[str, Any]) -> dict[str, Any]:
    result = job.get("result_json")
    if isinstance(result, dict) and result.get("s3_key"):
        enriched = dict(result)
        enriched["url"] = store.presign_get_url(result["s3_key"], S3_PRESIGN_TTL)
        job["result_json"] = enriched
    return job


class GenerateCutsRequest(BaseModel):
    scene_id: str


class CreateCutRequest(BaseModel):
    shot_spec_json: dict[str, Any]
    prev_cut_id: str | None = None


class PatchCutRequest(BaseModel):
    shot_spec_json: dict[str, Any] | None = None
    seq_order: int | None = Field(default=None, ge=0)
    continuity: Literal["independent", "match_last_frame", "reverse_shot"] | None = None
    prev_cut_id: str | None = None
    active_model: Literal["kling_4_5_preview", "kling_4_0"] | None = None


class SampleFrameRequest(BaseModel):
    slot: Literal["start", "end"]
    prompt: str | None = None


class Preview2DRequest(BaseModel):
    render_mode: Literal["still_ken_burns", "parallax_2_5d"] | None = None
    motion_2d: dict[str, Any] | None = None


class LaunchEpisodeRequest(BaseModel):
    cut_ids: list[str] | None = None


@router.get("/projects/{project_slug}/ui-jobs")
def list_ui_jobs(
    project_slug: str,
    request: Request,
    limit: int = Query(default=40, ge=1, le=200),
) -> list[dict[str, Any]]:
    store = request.app.state.store
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT j.*
                FROM studio.ui_jobs j
                JOIN studio.projects p ON p.id = j.project_id
                WHERE p.slug = %s
                ORDER BY j.created_at DESC
                LIMIT %s
                """,
                (project_slug, limit),
            )
            return [_presign_job_result(store, dict(r)) for r in cur.fetchall()]


@router.get("/ui-jobs/{job_id}")
def get_ui_job(job_id: str, request: Request) -> dict[str, Any]:
    store = request.app.state.store
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT * FROM studio.ui_jobs WHERE id = %s", (job_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="UI job not found.")
            return _presign_job_result(store, dict(row))


@router.get("/episodes/{episode_id}/jobs")
def list_generation_jobs(episode_id: str, request: Request) -> list[dict[str, Any]]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT j.id, j.cut_id, c.scene_code, c.cut_code, j.job_stage,
                       j.provider, j.model_name, j.provider_task_id, j.status,
                       j.estimated_cost_usd::float AS estimated_cost_usd,
                       j.actual_cost_usd::float AS actual_cost_usd,
                       j.draft_expires_at, j.error_message, j.submitted_at, j.completed_at
                FROM studio.generation_jobs j
                JOIN studio.cuts c ON c.id = j.cut_id
                WHERE j.episode_id = %s
                ORDER BY j.submitted_at DESC NULLS LAST
                LIMIT 100
                """,
                (episode_id,),
            )
            return [dict(r) for r in cur.fetchall()]


@router.post("/episodes/{episode_id}/cuts/generate", status_code=status.HTTP_202_ACCEPTED)
def generate_ekonte_cuts(episode_id: str, body: GenerateCutsRequest, request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT id, project_id FROM studio.episodes WHERE id = %s", (episode_id,))
            ep = cur.fetchone()
            if not ep:
                raise HTTPException(status_code=404, detail="Episode not found.")
        return enqueue_ui_job(
            conn,
            project_id=str(ep["project_id"]),
            episode_id=str(ep["id"]),
            job_type="generate_ekonte",
            payload={"scene_id": body.scene_id},
        )


@router.post("/episodes/{episode_id}/cuts", status_code=status.HTTP_201_CREATED)
def create_cut(episode_id: str, body: CreateCutRequest, request: Request) -> dict[str, Any]:
    try:
        spec = CutShotSpec.model_validate(body.shot_spec_json)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()) from exc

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
                thread_id = f"{ep['project_slug']}:{ep['episode_slug']}:{spec.scene_code}-{spec.cut_code}:{uuid.uuid4().hex[:6]}"
                cur.execute(
                    """
                    INSERT INTO studio.cuts
                      (project_id, episode_id, scene_code, cut_code, seq_order,
                       prev_cut_id, continuity, shot_spec_json, status, active_model, langgraph_thread_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'draft', %s, %s)
                    RETURNING *
                    """,
                    (
                        ep["project_id"], ep["id"], spec.scene_code, spec.cut_code, spec.seq_order,
                        body.prev_cut_id, spec.continuity.mode, Jsonb(spec.model_dump(mode="json")),
                        spec.routing.primary_model, thread_id,
                    ),
                )
                return dict(cur.fetchone())


@router.patch("/cuts/{cut_id}")
def patch_cut(cut_id: str, body: PatchCutRequest, request: Request) -> dict[str, Any]:
    data = body.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(status_code=400, detail="No fields supplied.")
    clauses: list[str] = []
    values: list[Any] = []

    if "shot_spec_json" in data and data["shot_spec_json"] is not None:
        try:
            spec = CutShotSpec.model_validate(data["shot_spec_json"])
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors()) from exc
        clauses.append("shot_spec_json = %s")
        values.append(Jsonb(spec.model_dump(mode="json")))
        if "continuity" not in data:
            clauses.append("continuity = %s")
            values.append(spec.continuity.mode)
        if "active_model" not in data:
            clauses.append("active_model = %s")
            values.append(spec.routing.primary_model)

    for k in ("seq_order", "continuity", "prev_cut_id", "active_model"):
        if k in data:
            clauses.append(f"{k} = %s")
            values.append(data[k])

    clauses.append("version = version + 1")
    clauses.append("updated_at = now()")
    values.append(cut_id)

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"UPDATE studio.cuts SET {', '.join(clauses)} WHERE id = %s RETURNING *",
                    values,
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Cut not found.")
                return dict(row)


@router.delete("/cuts/{cut_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_cut(cut_id: str, request: Request) -> None:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT status FROM studio.cuts WHERE id = %s FOR UPDATE", (cut_id,))
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Cut not found.")
                if row["status"] not in {"draft", "pending"}:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Cannot delete cut in status {row['status']!r}; only 'draft' or 'pending' cuts can be deleted.",
                    )
                cur.execute("DELETE FROM studio.cuts WHERE id = %s", (cut_id,))


@router.post("/cuts/{cut_id}/sample-frame", status_code=status.HTTP_202_ACCEPTED)
def request_sample_frame(cut_id: str, body: SampleFrameRequest, request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT id, project_id, episode_id FROM studio.cuts WHERE id = %s", (cut_id,))
            cut = cur.fetchone()
            if not cut:
                raise HTTPException(status_code=404, detail="Cut not found.")
        return enqueue_ui_job(
            conn,
            project_id=str(cut["project_id"]),
            episode_id=str(cut["episode_id"]),
            job_type="generate_sample_frame",
            payload={"cut_id": str(cut["id"]), "slot": body.slot, "prompt": body.prompt},
        )


@router.post("/cuts/{cut_id}/sample-frame/upload")
async def upload_sample_frame(
    cut_id: str,
    request: Request,
    slot: Literal["start", "end"] = Form(...),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image exceeds 20 MB limit.")
    sha = hashlib.sha256(data).hexdigest()
    ext = Path(file.filename or "frame.png").suffix.lower() or ".png"
    mime = file.content_type or "image/png"
    store = request.app.state.store

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT c.id, c.project_id, c.scene_code, c.cut_code,
                           p.slug AS project_slug, e.slug AS episode_slug
                    FROM studio.cuts c
                    JOIN studio.projects p ON p.id = c.project_id
                    JOIN studio.episodes e ON e.id = c.episode_id
                    WHERE c.id = %s
                    """,
                    (cut_id,),
                )
                cut = cur.fetchone()
                if not cut:
                    raise HTTPException(status_code=404, detail="Cut not found.")
                s3_key = (
                    f"projects/{cut['project_slug']}/episodes/{cut['episode_slug']}/keyframes/"
                    f"{cut['scene_code']}-{cut['cut_code']}_{slot}_{sha[:12]}{ext}"
                )
                store.upload_bytes(data, s3_key, mime)
                cur.execute(
                    """
                    INSERT INTO studio.assets (project_id, kind, s3_bucket, s3_key, sha256_hex, mime_type)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (project_id, s3_key) DO UPDATE SET sha256_hex = EXCLUDED.sha256_hex
                    RETURNING id
                    """,
                    (cut["project_id"], f"keyframe_{slot}", getattr(store, "bucket", "anime-studio"), s3_key, sha, mime),
                )
                asset_id = cur.fetchone()["id"]
                col = "start_frame_asset_id" if slot == "start" else "end_frame_asset_id"
                cur.execute(
                    f"UPDATE studio.cuts SET {col} = %s, version = version + 1, updated_at = now() WHERE id = %s",
                    (asset_id, cut["id"]),
                )
    return {
        "asset_id": str(asset_id),
        "s3_key": s3_key,
        "slot": slot,
        "url": store.presign_get_url(s3_key, S3_PRESIGN_TTL),
    }


@router.post("/cuts/{cut_id}/preview-2d", status_code=status.HTTP_202_ACCEPTED)
def preview_2d_motion(cut_id: str, body: Preview2DRequest, request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT id, project_id, episode_id FROM studio.cuts WHERE id = %s", (cut_id,))
            cut = cur.fetchone()
            if not cut:
                raise HTTPException(status_code=404, detail="Cut not found.")
        return enqueue_ui_job(
            conn,
            project_id=str(cut["project_id"]),
            episode_id=str(cut["episode_id"]),
            job_type="preview_2d_motion",
            payload={"cut_id": str(cut["id"]), **body.model_dump(exclude_none=True)},
        )


@router.post("/episodes/{episode_id}/launch")
def launch_episode_cuts(episode_id: str, body: LaunchEpisodeRequest, request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                if body.cut_ids:
                    cur.execute(
                        """
                        UPDATE studio.cuts
                        SET status = 'pending', version = version + 1, updated_at = now()
                        WHERE episode_id = %s AND id = ANY(%s::uuid[]) AND status = 'draft'
                        RETURNING id
                        """,
                        (episode_id, body.cut_ids),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE studio.cuts
                        SET status = 'pending', version = version + 1, updated_at = now()
                        WHERE episode_id = %s AND status = 'draft'
                        RETURNING id
                        """,
                        (episode_id,),
                    )
                launched = [str(r["id"]) for r in cur.fetchall()]
    return {"launched_count": len(launched), "cut_ids": launched}

