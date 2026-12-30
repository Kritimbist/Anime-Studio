from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from studio_engine.config import Settings
from studio_engine.ingest.documents import (
    MAX_UPLOAD_BYTES,
    count_words,
    extract_text_from_upload,
    split_into_chapters,
)
from studio_engine.ui_jobs import enqueue_ui_job

router = APIRouter(prefix="/api", tags=["projects-script"])

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_ALLOWED_PROVIDERS = {"mock", "fal", "runware", "siray", "apimart", "comfyui", "kie"}


class CreateProjectRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    slug: str = Field(min_length=2, max_length=64)
    target_aspect_ratio: str = Field(default="16:9", max_length=16)
    target_fps: int = Field(default=24, ge=12, le=60)
    default_ep_budget_usd: float = Field(default=75.0, gt=0)
    default_video_provider: str = Field(default="mock")


class PatchProjectRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    target_aspect_ratio: str | None = None
    target_fps: int | None = Field(default=None, ge=12, le=60)
    default_ep_budget_usd: float | None = Field(default=None, gt=0)
    default_video_provider: str | None = None


class CreateEpisodeRequest(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    ep_number: int | None = Field(default=None, ge=1)
    slug: str | None = None
    budget_cap_usd: float | None = Field(default=None, gt=0)
    script_md: str = ""


class CreateChapterRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content_md: str = ""
    episode_id: str | None = None


class PatchChapterRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    content_md: str | None = None
    episode_id: str | None = None


class GenerateScenesRequest(BaseModel):
    chapter_ids: list[str] | None = None
    replace_existing: bool = False


class ScenePayload(BaseModel):
    scene_code: str | None = None
    seq_order: int | None = Field(default=None, ge=1)
    title: str = Field(min_length=1, max_length=200)
    summary_md: str = ""
    source_excerpt_md: str = ""
    location_hint: str = ""
    time_of_day: str = ""
    est_duration_sec: int = Field(default=15, ge=3, le=300)
    chapter_id: str | None = None


class PatchSceneRequest(BaseModel):
    title: str | None = None
    seq_order: int | None = Field(default=None, ge=1)
    summary_md: str | None = None
    source_excerpt_md: str | None = None
    location_hint: str | None = None
    time_of_day: str | None = None
    est_duration_sec: int | None = Field(default=None, ge=3, le=300)


@router.get("/system/status")
def system_status(request: Request) -> dict[str, Any]:
    settings = Settings.from_env()
    db_ok = False
    last_webhook_at = None
    try:
        with request.app.state.pools.studio_pool.connection() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT 1")
                db_ok = True
                try:
                    cur.execute("SELECT max(received_at) AS last_at FROM studio.webhook_events")
                    row = cur.fetchone()
                    last_webhook_at = row["last_at"] if row else None
                except Exception:
                    last_webhook_at = None
    except Exception:
        db_ok = False

    minio_ok = bool(getattr(request.app.state, "store", None) is not None)
    backend = os.getenv("PROVIDER_BACKEND", "mock").strip().lower()
    return {
        "provider_backend": backend,
        "llm_provider": settings.llm_provider,
        "webhook_configured": bool(os.getenv("FAL_USER_ID", "").strip()),
        "last_webhook_at": last_webhook_at,
        "db_ok": db_ok,
        "minio_ok": minio_ok,
        "x264_threads": settings.x264_threads,
        "auto_retry_draft": settings.auto_retry_draft,
        "final_1080p_rate_usd_per_sec": float(os.getenv("FINAL_1080P_RATE_USD_PER_SEC", "0.246")),
        "image_4_0_rate_usd": float(os.getenv("IMAGE_4_0_RATE_USD", "0.04")),
        "draft_480p_rate_usd_per_sec": float(os.getenv("DRAFT_480P_RATE_USD_PER_SEC", "0.066")),
    }


@router.post("/projects", status_code=status.HTTP_201_CREATED)
def create_project(body: CreateProjectRequest, request: Request) -> dict[str, Any]:
    slug = body.slug.strip().lower()
    if not _SLUG_RE.match(slug):
        raise HTTPException(
            status_code=400,
            detail="Slug must be 2-63 chars: lowercase letters, digits, '-' or '_'.",
        )
    provider = body.default_video_provider.strip().lower()
    if provider not in _ALLOWED_PROVIDERS:
        raise HTTPException(status_code=400, detail=f"Unsupported provider: {provider!r}")

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                try:
                    cur.execute(
                        """
                        INSERT INTO studio.projects
                          (slug, title, target_aspect_ratio, target_fps,
                           default_video_provider, default_ep_budget_usd)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        RETURNING id, slug, title, target_aspect_ratio, target_fps,
                                  default_video_provider, default_ep_budget_usd::float AS default_ep_budget_usd,
                                  created_at, updated_at
                        """,
                        (
                            slug,
                            body.title.strip(),
                            body.target_aspect_ratio.strip(),
                            body.target_fps,
                            provider,
                            body.default_ep_budget_usd,
                        ),
                    )
                    proj = dict(cur.fetchone())
                except UniqueViolation:
                    raise HTTPException(status_code=409, detail=f"Project slug {slug!r} already exists.")

                # Seed initial active Bible v1
                default_palette = {
                    "overcast_blue_dusk": ["#1e293b", "#334155", "#64748b", "#94a3b8", "#c084fc", "#f1f5f9"]
                }
                cur.execute(
                    """
                    INSERT INTO studio.project_bibles
                      (project_id, version, is_active, palette_json, visual_rules_md, audio_rules_md, negative_rules_md)
                    VALUES (%s, 1, true, %s, %s, %s, %s)
                    """,
                    (
                        proj["id"],
                        Jsonb(default_palette),
                        "2D hand-drawn anime cel shading, crisp ink outlines, painterly textured backgrounds.",
                        "Natural voice acting, ambient foley, BGM ducks -6 dB under dialogue.",
                        "No 3D CGI sheen, no photoreal skin pores, no extra limbs or drifting props.",
                    ),
                )
    proj["active_bible_version"] = 1
    proj["episode_count"] = 0
    proj["total_spent_usd"] = 0.0
    proj["style_plate_url"] = None
    return proj


@router.patch("/projects/{project_slug}")
def patch_project(project_slug: str, body: PatchProjectRequest, request: Request) -> dict[str, Any]:
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields supplied to update.")
    if "default_video_provider" in updates and updates["default_video_provider"].lower() not in _ALLOWED_PROVIDERS:
        raise HTTPException(status_code=400, detail="Unsupported video provider.")

    set_clauses = [f"{col} = %s" for col in updates]
    set_clauses.append("updated_at = now()")
    values = list(updates.values()) + [project_slug]

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"""
                    UPDATE studio.projects
                    SET {", ".join(set_clauses)}
                    WHERE slug = %s
                    RETURNING id, slug, title, target_aspect_ratio, target_fps,
                              default_video_provider, default_ep_budget_usd::float AS default_ep_budget_usd,
                              updated_at
                    """,
                    values,
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Project not found.")
                return dict(row)


@router.post("/projects/{project_slug}/episodes", status_code=status.HTTP_201_CREATED)
def create_episode(project_slug: str, body: CreateEpisodeRequest, request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT p.id, p.default_ep_budget_usd::float AS default_budget, b.id AS bible_id
                    FROM studio.projects p
                    JOIN studio.project_bibles b ON b.project_id = p.id AND b.is_active = true
                    WHERE p.slug = %s
                    """,
                    (project_slug,),
                )
                proj = cur.fetchone()
                if not proj:
                    raise HTTPException(status_code=404, detail="Project or active Bible not found.")

                ep_num = body.ep_number
                if ep_num is None:
                    cur.execute(
                        "SELECT COALESCE(MAX(ep_number), 0) + 1 AS next_num FROM studio.episodes WHERE project_id = %s",
                        (proj["id"],),
                    )
                    ep_num = int(cur.fetchone()["next_num"])

                ep_slug = (body.slug or f"ep{ep_num:02d}").strip().lower()
                budget = body.budget_cap_usd if body.budget_cap_usd is not None else proj["default_budget"]
                try:
                    cur.execute(
                        """
                        INSERT INTO studio.episodes
                          (project_id, ep_number, slug, title, bible_id, script_md, budget_cap_usd)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        RETURNING id, ep_number, slug, title, status,
                                  budget_cap_usd::float AS budget_cap_usd,
                                  spent_usd::float AS spent_usd, created_at
                        """,
                        (proj["id"], ep_num, ep_slug, body.title.strip(), proj["bible_id"], body.script_md, budget),
                    )
                    ep = dict(cur.fetchone())
                except UniqueViolation:
                    raise HTTPException(status_code=409, detail=f"Episode {ep_num} already exists.")
    ep.update({"total_cuts": 0, "review_count": 0, "approved_count": 0, "error_count": 0, "expiring_draft_count": 0})
    return ep


@router.post("/projects/{project_slug}/documents", status_code=status.HTTP_201_CREATED)
async def upload_document(
    project_slug: str,
    request: Request,
    file: UploadFile = File(...),
) -> dict[str, Any]:
    filename = file.filename or "script.txt"
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Document exceeds 25 MB limit.")

    try:
        raw_text = extract_text_from_upload(filename, content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    chapters = split_into_chapters(raw_text, fallback_title=filename)
    sha = hashlib.sha256(content).hexdigest()
    ext = Path(filename).suffix.lower() or ".txt"
    mime = file.content_type or "application/octet-stream"
    doc_id = str(uuid.uuid4())
    s3_key = f"projects/{project_slug}/source_docs/{doc_id}_{sha[:12]}{ext}"

    store = request.app.state.store
    store.upload_bytes(content, s3_key, mime)

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT id FROM studio.projects WHERE slug = %s", (project_slug,))
                proj = cur.fetchone()
                if not proj:
                    raise HTTPException(status_code=404, detail="Project not found.")
                project_id = proj["id"]

                cur.execute(
                    """
                    INSERT INTO studio.assets (project_id, kind, s3_bucket, s3_key, sha256_hex, mime_type)
                    VALUES (%s, 'source_document', %s, %s, %s, %s)
                    ON CONFLICT (project_id, s3_key) DO UPDATE SET sha256_hex = EXCLUDED.sha256_hex
                    RETURNING id
                    """,
                    (project_id, getattr(store, "bucket", "anime-studio"), s3_key, sha, mime),
                )
                asset_id = cur.fetchone()["id"]

                cur.execute(
                    """
                    INSERT INTO studio.source_documents (id, project_id, filename, mime_type, asset_id, raw_text_extracted)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING id, filename, mime_type, created_at
                    """,
                    (doc_id, project_id, filename, mime, asset_id, raw_text),
                )
                doc_row = dict(cur.fetchone())

                created_chapters: list[dict[str, Any]] = []
                for ch in chapters:
                    cur.execute(
                        """
                        INSERT INTO studio.chapters
                          (project_id, document_id, chapter_index, title, content_md, word_count)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        RETURNING id, chapter_index, title, word_count, episode_id, created_at
                        """,
                        (project_id, doc_id, ch["chapter_index"], ch["title"], ch["content_md"], ch["word_count"]),
                    )
                    created_chapters.append(dict(cur.fetchone()))

    return {"document": doc_row, "chapters": created_chapters, "s3_key": s3_key}


@router.post("/projects/{project_slug}/chapters", status_code=status.HTTP_201_CREATED)
def create_chapter(project_slug: str, body: CreateChapterRequest, request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT id FROM studio.projects WHERE slug = %s", (project_slug,))
                proj = cur.fetchone()
                if not proj:
                    raise HTTPException(status_code=404, detail="Project not found.")
                cur.execute(
                    "SELECT COALESCE(MAX(chapter_index), 0) + 1 AS next_idx FROM studio.chapters WHERE project_id = %s",
                    (proj["id"],),
                )
                next_idx = int(cur.fetchone()["next_idx"])
                cur.execute(
                    """
                    INSERT INTO studio.chapters
                      (project_id, episode_id, chapter_index, title, content_md, word_count)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING id, document_id, episode_id, chapter_index, title, content_md, word_count, created_at, updated_at
                    """,
                    (proj["id"], body.episode_id, next_idx, body.title.strip(), body.content_md, count_words(body.content_md)),
                )
                return dict(cur.fetchone())


@router.get("/projects/{project_slug}/chapters")
def list_chapters(project_slug: str, request: Request) -> list[dict[str, Any]]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT ch.id, ch.document_id, ch.episode_id, ch.chapter_index,
                       ch.title, ch.content_md, ch.word_count, ch.created_at, ch.updated_at,
                       d.filename AS document_filename,
                       e.slug AS episode_slug, e.ep_number
                FROM studio.chapters ch
                JOIN studio.projects p ON p.id = ch.project_id
                LEFT JOIN studio.source_documents d ON d.id = ch.document_id
                LEFT JOIN studio.episodes e ON e.id = ch.episode_id
                WHERE p.slug = %s
                ORDER BY ch.created_at ASC, ch.chapter_index ASC
                """,
                (project_slug,),
            )
            return [dict(r) for r in cur.fetchall()]


@router.patch("/chapters/{chapter_id}")
def patch_chapter(chapter_id: str, body: PatchChapterRequest, request: Request) -> dict[str, Any]:
    fields: list[str] = []
    values: list[Any] = []
    data = body.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(status_code=400, detail="No fields supplied.")
    for key in ("title", "content_md", "episode_id"):
        if key in data:
            fields.append(f"{key} = %s")
            values.append(data[key].strip() if key == "title" and isinstance(data[key], str) else data[key])
    if "content_md" in data and data["content_md"] is not None:
        fields.append("word_count = %s")
        values.append(count_words(data["content_md"]))
    fields.append("updated_at = now()")
    values.append(chapter_id)

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"""
                    UPDATE studio.chapters
                    SET {", ".join(fields)}
                    WHERE id = %s
                    RETURNING id, document_id, episode_id, chapter_index, title, content_md, word_count, updated_at
                    """,
                    values,
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Chapter not found.")
                return dict(row)


@router.post("/episodes/{episode_id}/scenes/generate", status_code=status.HTTP_202_ACCEPTED)
def generate_scenes(episode_id: str, body: GenerateScenesRequest, request: Request) -> dict[str, Any]:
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
            job_type="split_scenes",
            payload=body.model_dump(),
        )


@router.get("/episodes/{episode_id}/scenes")
def list_scenes(episode_id: str, request: Request) -> list[dict[str, Any]]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT s.*,
                       (SELECT count(*) FROM studio.cuts c WHERE c.episode_id = s.episode_id AND c.scene_code = s.scene_code) AS cut_count
                FROM studio.scenes s
                WHERE s.episode_id = %s
                ORDER BY s.seq_order ASC
                """,
                (episode_id,),
            )
            return [dict(r) for r in cur.fetchall()]


@router.post("/episodes/{episode_id}/scenes", status_code=status.HTTP_201_CREATED)
def create_scene(episode_id: str, body: ScenePayload, request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT id, project_id FROM studio.episodes WHERE id = %s", (episode_id,))
                ep = cur.fetchone()
                if not ep:
                    raise HTTPException(status_code=404, detail="Episode not found.")
                cur.execute(
                    "SELECT COALESCE(MAX(seq_order), 0) + 1 AS next_seq FROM studio.scenes WHERE episode_id = %s",
                    (episode_id,),
                )
                seq = body.seq_order or int(cur.fetchone()["next_seq"])
                code = (body.scene_code or f"S{seq:02d}").upper()
                try:
                    cur.execute(
                        """
                        INSERT INTO studio.scenes
                          (project_id, episode_id, chapter_id, scene_code, seq_order,
                           title, summary_md, source_excerpt_md, location_hint, time_of_day, est_duration_sec)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING *
                        """,
                        (
                            ep["project_id"], ep["id"], body.chapter_id, code, seq,
                            body.title.strip(), body.summary_md, body.source_excerpt_md,
                            body.location_hint, body.time_of_day, body.est_duration_sec,
                        ),
                    )
                    return dict(cur.fetchone())
                except UniqueViolation:
                    raise HTTPException(status_code=409, detail=f"Scene code {code!r} already exists in episode.")


@router.patch("/scenes/{scene_id}")
def patch_scene(scene_id: str, body: PatchSceneRequest, request: Request) -> dict[str, Any]:
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields supplied.")
    set_clauses = [f"{k} = %s" for k in updates]
    values = list(updates.values()) + [scene_id]
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"UPDATE studio.scenes SET {', '.join(set_clauses)} WHERE id = %s RETURNING *",
                    values,
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Scene not found.")
                return dict(row)


@router.delete("/scenes/{scene_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_scene(scene_id: str, request: Request) -> None:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("DELETE FROM studio.scenes WHERE id = %s", (scene_id,))
                if cur.rowcount == 0:
                    raise HTTPException(status_code=404, detail="Scene not found.")

