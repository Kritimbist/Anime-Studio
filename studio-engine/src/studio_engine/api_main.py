from __future__ import annotations

import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from studio_engine.db_pools import create_studio_pools
from studio_engine.fal_webhook import FalJwksCache, verify_fal_webhook_headers
from studio_engine.routers import (
    audio_master_router,
    bible_settei_router,
    projects_script_router,
    storyboard_jobs_router,
)
from studio_engine.storage.store import LocalFsObjectStore, S3AssetClient

logger = logging.getLogger("studio.api")

STUDIO_DB_URI = os.getenv(
    "STUDIO_DATABASE_URL",
    "postgresql://studio:studio_dev_password@localhost:5432/anime_studio"
    "?options=-csearch_path%3Dstudio%2Cpublic",
)
LANGGRAPH_DB_URI = os.getenv(
    "LANGGRAPH_DATABASE_URL",
    "postgresql://studio:studio_dev_password@localhost:5432/anime_studio"
    "?options=-csearch_path%3Dlanggraph%2Cpublic",
)
S3_PRESIGN_TTL = int(os.getenv("S3_PRESIGN_TTL_SEC", "3600"))
CORS_ORIGINS = [
    o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",") if o.strip()
]
FAL_USER_ID = os.getenv("FAL_USER_ID", "").strip() or None
FINAL_1080P_RATE_USD_PER_SEC = float(os.getenv("FINAL_1080P_RATE_USD_PER_SEC", "0.246"))

GATE_ALLOWED_DECISIONS: dict[str, set[str]] = {
    "keyframe_gate": {"approve", "regen_keyframe", "abort"},
    "draft_human_gate": {"approve", "retry_video", "regen_keyframe", "route_kling_4_0", "abort"},
}
STATUS_TO_GATE: dict[str, str] = {
    "keyframe_review": "keyframe_gate",
    "draft_review": "draft_human_gate",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    from langgraph.checkpoint.postgres import PostgresSaver

    from studio_engine.graph.studio_graph import build_cut_graph

    pools = create_studio_pools(
        studio_db_uri=STUDIO_DB_URI,
        langgraph_db_uri=LANGGRAPH_DB_URI,
        studio_max=8,
        lg_max=6,
    )
    checkpointer = PostgresSaver(pools.langgraph_pool)
    checkpointer.setup()

    noop = lambda *_args, **_kwargs: None  # noqa: E731
    app.state.pools = pools
    app.state.ro_graph = build_cut_graph(noop, noop, noop, noop).compile(checkpointer=checkpointer)
    if os.getenv("STORAGE_MODE", "s3").strip().lower() == "local":
        app.state.store = LocalFsObjectStore(
            Path(os.getenv("LOCAL_STORAGE_DIR", "./local_store")),
            bucket=os.getenv("S3_BUCKET", "anime-studio"),
            public_base_url=os.getenv("LOCAL_MEDIA_BASE_URL", "http://localhost:8000/api/local-media"),
        )
    else:
        app.state.store = S3AssetClient(
            bucket=os.environ["S3_BUCKET"],
            endpoint_url=os.environ["S3_ENDPOINT_URL"],
            access_key=os.environ["S3_ACCESS_KEY"],
            secret_key=os.environ["S3_SECRET_KEY"],
            region=os.getenv("S3_REGION", "us-east-1"),
            public_endpoint_url=os.getenv("S3_PUBLIC_ENDPOINT_URL") or "http://localhost:9000",
        )
    app.state.fal_jwks = FalJwksCache()
    logger.info("API pools and compiled read-only LangGraph cache initialized.")
    try:
        yield
    finally:
        pools.close()
        logger.info("API database pools closed.")


app = FastAPI(title="Agentic Anime Studio — Director Review API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(projects_script_router)
app.include_router(bible_settei_router)
app.include_router(storyboard_jobs_router)
app.include_router(audio_master_router)


def _presign_optional(store: S3AssetClient, s3_key: str | None) -> str | None:
    return store.presign_get_url(s3_key, S3_PRESIGN_TTL) if s3_key else None


def _read_pending_interrupt(ro_graph: Any, thread_id: str) -> dict[str, Any] | None:
    """Reads live LangGraph interrupt metadata using the cached read-only compiled graph."""
    try:
        snap = ro_graph.get_state({"configurable": {"thread_id": thread_id}})
        for task in snap.tasks or ():
            for intr in getattr(task, "interrupts", None) or ():
                if isinstance(intr.value, dict):
                    return intr.value
    except Exception as exc:
        logger.warning("Could not read LangGraph interrupt for %s: %s", thread_id, exc)
    return None


def _compute_hours_left(expires_at: datetime | None) -> float | None:
    if expires_at is None:
        return None
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    delta_h = (expires_at - datetime.now(timezone.utc)).total_seconds() / 3600.0
    return round(delta_h, 1)


class ResumeCutRequest(BaseModel):
    expected_gate: Literal["keyframe_gate", "draft_human_gate"]
    decision: Literal["approve", "retry_video", "regen_keyframe", "route_kling_4_0", "abort"]
    prompt_delta: str = Field(default="", max_length=2000)
    reviewer_id: str = Field(min_length=1, max_length=80)


@app.get("/api/health")
def health(request: Request) -> dict[str, str]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
    return {"status": "ok"}


@app.get("/api/local-media/{s3_key:path}")
def serve_local_media(s3_key: str, request: Request) -> FileResponse:
    store = request.app.state.store
    if not isinstance(store, LocalFsObjectStore):
        raise HTTPException(status_code=404, detail="Local media serving is disabled.")
    try:
        path = store._resolve(s3_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Media file not found.")
    return FileResponse(path)


@app.get("/api/projects")
def list_projects(request: Request) -> list[dict[str, Any]]:
    from psycopg.rows import dict_row

    store = request.app.state.store
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT
                  p.id, p.slug, p.title, p.target_aspect_ratio, p.target_fps,
                  p.default_video_provider,
                  p.default_ep_budget_usd::float AS default_ep_budget_usd,
                  p.updated_at,
                  b.version AS active_bible_version,
                  a_sp.s3_key AS style_plate_key,
                  (SELECT count(*) FROM studio.episodes e WHERE e.project_id = p.id) AS episode_count,
                  COALESCE((SELECT sum(e.spent_usd)::float FROM studio.episodes e WHERE e.project_id = p.id), 0.0) AS total_spent_usd
                FROM studio.projects p
                LEFT JOIN studio.project_bibles b
                  ON b.project_id = p.id AND b.is_active = true
                LEFT JOIN studio.assets a_sp
                  ON a_sp.project_id = p.id AND a_sp.id = b.style_plate_asset_id
                ORDER BY p.created_at DESC
                """
            )
            rows = [dict(r) for r in cur.fetchall()]
            for r in rows:
                r["style_plate_url"] = _presign_optional(store, r.pop("style_plate_key", None))
            return rows


@app.get("/api/projects/{project_slug}/episodes")
def list_episodes(project_slug: str, request: Request) -> list[dict[str, Any]]:
    from psycopg.rows import dict_row

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT
                  e.id, e.ep_number, e.slug, e.title, e.status,
                  e.budget_cap_usd::float AS budget_cap_usd,
                  e.spent_usd::float AS spent_usd,
                  count(c.id) AS total_cuts,
                  count(c.id) FILTER (WHERE c.status IN ('keyframe_review', 'draft_review')) AS review_count,
                  count(c.id) FILTER (WHERE c.status = 'approved') AS approved_count,
                  count(c.id) FILTER (WHERE c.status = 'needs_human_fix') AS error_count,
                  (
                    SELECT count(*) FROM studio.generation_jobs j
                    WHERE j.episode_id = e.id
                      AND j.job_stage = 'draft_480p'
                      AND j.status = 'succeeded'
                      AND j.draft_expires_at <= now() + interval '48 hours'
                      AND j.draft_expires_at > now()
                  ) AS expiring_draft_count
                FROM studio.episodes e
                JOIN studio.projects p ON p.id = e.project_id
                LEFT JOIN studio.cuts c ON c.episode_id = e.id
                WHERE p.slug = %s
                GROUP BY e.id
                ORDER BY e.ep_number ASC
                """,
                (project_slug,),
            )
            return list(cur.fetchall())


@app.get("/api/episodes/{episode_id}/cuts")
def list_episode_cuts(
    episode_id: str,
    request: Request,
    status_filter: str | None = Query(default=None, alias="status"),
) -> list[dict[str, Any]]:
    from psycopg.rows import dict_row

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                WITH RECURSIVE cut_lanes AS (
                  SELECT
                    c.id, c.project_id, c.episode_id,
                    c.id AS lane_root_id,
                    0 AS lane_depth,
                    (c.scene_code || '-' || c.cut_code)::text AS lane_path
                  FROM studio.cuts c
                  WHERE c.episode_id = %s AND c.prev_cut_id IS NULL
                  UNION ALL
                  SELECT
                    child.id, child.project_id, child.episode_id,
                    parent.lane_root_id,
                    parent.lane_depth + 1,
                    parent.lane_path || ' -> ' || child.scene_code || '-' || child.cut_code
                  FROM studio.cuts child
                  JOIN cut_lanes parent
                    ON child.project_id = parent.project_id AND child.prev_cut_id = parent.id
                  WHERE child.episode_id = %s AND parent.lane_depth < 100
                )
                SELECT
                  c.id, c.scene_code, c.cut_code, c.seq_order,
                  c.continuity, c.prev_cut_id, c.status, c.active_model,
                  c.keyframe_attempts, c.max_keyframe_attempts,
                  c.draft_attempts, c.max_draft_attempts,
                  (c.shot_spec_json->>'duration_sec')::float AS duration_sec,
                  c.shot_spec_json->>'shot_category' AS shot_category,
                  COALESCE(c.shot_spec_json->'routing'->>'render_mode', 'kling_video') AS render_mode,
                  COALESCE((c.shot_spec_json->'qa_checklist'->>'max_drift_score')::float, 0.25) AS max_drift_score,
                  c.shot_spec_json,
                  a_start.s3_key AS start_frame_key,
                  a_end.s3_key AS end_frame_key,
                  COALESCE(cl.lane_root_id, c.id) AS lane_root_id,
                  COALESCE(cl.lane_depth, 0) AS lane_depth,
                  COALESCE(cl.lane_path, c.scene_code || '-' || c.cut_code) AS lane_path,
                  prev.scene_code || '-' || prev.cut_code AS prev_cut_code,
                  prev.status AS prev_cut_status,
                  CASE
                    WHEN c.status = 'draft' THEN 'draft'
                    WHEN c.status IN ('keyframe_review', 'draft_review') THEN 'awaiting_review'
                    WHEN c.status = 'approved' THEN 'approved'
                    WHEN c.status IN ('needs_human_fix', 'expired_draft') THEN 'error'
                    WHEN c.status <> 'pending' THEN 'running'
                    WHEN c.continuity <> 'independent' AND c.prev_cut_id IS NOT NULL AND prev.status IN ('needs_human_fix', 'expired_draft')
                      THEN 'blocked_upstream_error'
                    WHEN c.continuity <> 'independent' AND c.prev_cut_id IS NOT NULL
                         AND (prev.status <> 'approved' OR (c.continuity = 'match_last_frame' AND prev.extracted_last_frame IS NULL))
                      THEN 'waiting_upstream'
                    ELSE 'ready'
                  END AS lane_state,
                  cr.drift_score::float AS latest_drift_score,
                  cr.decision AS latest_critic_decision,
                  dj.draft_expires_at,
                  rc.status AS pending_command_status
                FROM studio.cuts c
                LEFT JOIN cut_lanes cl ON cl.id = c.id
                LEFT JOIN studio.cuts prev ON prev.project_id = c.project_id AND prev.id = c.prev_cut_id
                LEFT JOIN studio.assets a_start ON a_start.id = c.start_frame_asset_id
                LEFT JOIN studio.assets a_end ON a_end.id = c.end_frame_asset_id
                LEFT JOIN LATERAL (
                  SELECT drift_score, decision
                  FROM studio.cut_reviews
                  WHERE cut_id = c.id AND gate = 'draft_critic'
                  ORDER BY created_at DESC
                  LIMIT 1
                ) cr ON true
                LEFT JOIN studio.generation_jobs dj ON dj.id = c.active_draft_job_id
                LEFT JOIN studio.cut_resume_commands rc
                  ON rc.cut_id = c.id AND rc.status IN ('pending', 'processing')
                WHERE c.episode_id = %s
                  AND (%s::text IS NULL OR c.status::text = %s::text)
                ORDER BY c.seq_order ASC
                """,
                (episode_id, episode_id, episode_id, status_filter, status_filter),
            )
            store = request.app.state.store
            rows = [dict(r) for r in cur.fetchall()]
            for r in rows:
                r["draft_hours_left"] = _compute_hours_left(r.get("draft_expires_at"))
                r["start_frame_url"] = _presign_optional(store, r.pop("start_frame_key", None))
                r["end_frame_url"] = _presign_optional(store, r.pop("end_frame_key", None))
            return rows


@app.get("/api/cuts/{cut_id}")
def get_cut_detail(cut_id: str, request: Request) -> dict[str, Any]:
    from psycopg.rows import dict_row

    store = request.app.state.store
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT
                  c.*,
                  p.slug AS project_slug,
                  e.slug AS episode_slug,
                  a_style.s3_key AS style_plate_key,
                  a_start.s3_key AS start_frame_key,
                  a_end.s3_key AS end_frame_key,
                  a_prev.s3_key AS prev_last_frame_key,
                  a_draft.s3_key AS draft_video_key,
                  a_comp.s3_key AS composited_video_key,
                  dj.provider_draft_id,
                  dj.draft_expires_at,
                  dj.model_name AS draft_model_name,
                  prev.scene_code || '-' || prev.cut_code AS prev_cut_code,
                  prev.status AS prev_cut_status
                FROM studio.cuts c
                JOIN studio.projects p ON p.id = c.project_id
                JOIN studio.episodes e ON e.id = c.episode_id
                JOIN studio.project_bibles b ON b.id = e.bible_id
                LEFT JOIN studio.assets a_style ON a_style.id = b.style_plate_asset_id
                LEFT JOIN studio.assets a_start ON a_start.id = c.start_frame_asset_id
                LEFT JOIN studio.assets a_end ON a_end.id = c.end_frame_asset_id
                LEFT JOIN studio.cuts prev ON prev.project_id = c.project_id AND prev.id = c.prev_cut_id
                LEFT JOIN studio.assets a_prev ON a_prev.id = prev.extracted_last_frame
                LEFT JOIN studio.generation_jobs dj ON dj.id = c.active_draft_job_id
                LEFT JOIN studio.assets a_draft ON a_draft.id = dj.output_asset_id
                LEFT JOIN studio.assets a_comp ON a_comp.id = c.composited_asset_id
                WHERE c.id = %s
                """,
                (cut_id,),
            )
            cut = cur.fetchone()
            if not cut:
                raise HTTPException(status_code=404, detail="Cut not found")

            cur.execute(
                """
                SELECT
                  id, gate, reviewer_type, reviewer_id, decision,
                  drift_score::float AS drift_score,
                  findings_json, patch_prompt_delta, created_at
                FROM studio.cut_reviews
                WHERE cut_id = %s
                ORDER BY created_at DESC
                LIMIT 25
                """,
                (cut_id,),
            )
            reviews = list(cur.fetchall())

            cur.execute(
                """
                SELECT id, expected_gate, decision, prompt_delta, reviewer_id, status, created_at
                FROM studio.cut_resume_commands
                WHERE cut_id = %s AND status IN ('pending', 'processing')
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (cut_id,),
            )
            pending_cmd = cur.fetchone()

    spec = cut["shot_spec_json"] or {}
    duration_sec = float(spec.get("duration_sec", 0))
    latest_critic = next((r for r in reviews if r["gate"] == "draft_critic"), None)
    # Skip checkpoint lookup unless the cut is paused at a human gate
    interrupt_payload = (
        _read_pending_interrupt(request.app.state.ro_graph, cut["langgraph_thread_id"])
        if cut["status"] in STATUS_TO_GATE
        else None
    )
    expected_gate = (
        interrupt_payload.get("gate")
        if interrupt_payload and interrupt_payload.get("gate") in GATE_ALLOWED_DECISIONS
        else STATUS_TO_GATE.get(cut["status"])
    )

    return {
        "id": cut["id"],
        "project_slug": cut["project_slug"],
        "episode_slug": cut["episode_slug"],
        "scene_code": cut["scene_code"],
        "cut_code": cut["cut_code"],
        "status": cut["status"],
        "continuity": cut["continuity"],
        "prev_cut_code": cut["prev_cut_code"],
        "prev_cut_status": cut["prev_cut_status"],
        "active_model": cut["active_model"],
        "duration_sec": duration_sec,
        "shot_category": spec.get("shot_category"),
        "max_drift_score": float(spec.get("qa_checklist", {}).get("max_drift_score", 0.25)),
        "estimated_final_usd": round(duration_sec * FINAL_1080P_RATE_USD_PER_SEC, 2),
        "keyframe_attempts": cut["keyframe_attempts"],
        "max_keyframe_attempts": cut["max_keyframe_attempts"],
        "draft_attempts": cut["draft_attempts"],
        "max_draft_attempts": cut["max_draft_attempts"],
        "provider_draft_id": cut["provider_draft_id"],
        "draft_expires_at": cut["draft_expires_at"],
        "draft_hours_left": _compute_hours_left(cut["draft_expires_at"]),
        "langgraph_thread_id": cut["langgraph_thread_id"],
        "active_gate": expected_gate,
        "allowed_decisions": sorted(GATE_ALLOWED_DECISIONS[expected_gate]) if expected_gate else [],
        "interrupt_payload": interrupt_payload,
        "media_urls": {
            "style_plate": _presign_optional(store, cut["style_plate_key"]),
            "prev_last_frame": _presign_optional(store, cut["prev_last_frame_key"]),
            "start_frame": _presign_optional(store, cut["start_frame_key"]),
            "end_frame": _presign_optional(store, cut["end_frame_key"]),
            "draft_video": _presign_optional(store, cut["draft_video_key"]),
            "composited_video": _presign_optional(store, cut["composited_video_key"]),
        },
        "latest_critic": latest_critic,
        "reviews": reviews,
        "pending_command": pending_cmd,
    }


@app.post("/api/cuts/{cut_id}/resume", status_code=status.HTTP_202_ACCEPTED)
def resume_cut_gate(cut_id: str, body: ResumeCutRequest, request: Request) -> dict[str, Any]:
    from psycopg.errors import UniqueViolation
    from psycopg.rows import dict_row

    allowed = GATE_ALLOWED_DECISIONS[body.expected_gate]
    if body.decision not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"Decision {body.decision!r} is not allowed at {body.expected_gate!r}.",
        )

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    "SELECT id, project_id, status FROM studio.cuts WHERE id = %s FOR UPDATE",
                    (cut_id,),
                )
                cut = cur.fetchone()
                if not cut:
                    raise HTTPException(status_code=404, detail="Cut not found")

                actual_gate = STATUS_TO_GATE.get(cut["status"])
                if actual_gate != body.expected_gate:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Cut is in status {cut['status']!r}, not awaiting {body.expected_gate!r}.",
                    )

                try:
                    cur.execute(
                        """
                        INSERT INTO studio.cut_resume_commands
                          (project_id, cut_id, expected_gate, decision, prompt_delta, reviewer_id)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        RETURNING id, status, created_at
                        """,
                        (
                            cut["project_id"],
                            cut["id"],
                            body.expected_gate,
                            body.decision,
                            body.prompt_delta.strip(),
                            body.reviewer_id.strip(),
                        ),
                    )
                    cmd = cur.fetchone()
                except UniqueViolation:
                    raise HTTPException(
                        status_code=409,
                        detail="A resume decision is already queued for this cut.",
                    )

    return {"command_id": cmd["id"], "status": cmd["status"], "created_at": cmd["created_at"]}


@app.post("/api/webhooks/fal")
async def receive_fal_webhook(request: Request) -> dict[str, bool]:
    # Must read exact raw bytes BEFORE JSON parsing for Ed25519 verification
    raw_body = await request.body()
    is_valid, reason = await run_in_threadpool(
        verify_fal_webhook_headers,
        request.headers,
        raw_body,
        request.app.state.fal_jwks,
        expected_user_id=FAL_USER_ID,
    )
    if not is_valid:
        logger.warning("Rejected fal.ai webhook: %s", reason)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=reason)

    try:
        event = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Malformed webhook JSON.") from exc

    remote_request_id = event.get("request_id") or request.headers.get("x-fal-webhook-request-id")
    gateway_status = str(event.get("status", "ERROR")).upper()
    payload = event.get("payload")
    error_msg = event.get("error") or event.get("payload_error")

    if not remote_request_id:
        raise HTTPException(status_code=400, detail="Missing request_id in webhook.")

    def _enqueue() -> None:
        from psycopg.types.json import Jsonb

        with request.app.state.pools.studio_pool.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO studio.webhook_events
                          (provider, remote_request_id, gateway_status, payload_json, error_message)
                        VALUES ('fal', %s, %s, %s, %s)
                        ON CONFLICT (provider, remote_request_id) DO NOTHING
                        """,
                        (
                            str(remote_request_id),
                            gateway_status,
                            Jsonb(payload) if payload is not None else None,
                            str(error_msg)[:1000] if error_msg else None,
                        ),
                    )

    await run_in_threadpool(_enqueue)
    return {"accepted": True}
