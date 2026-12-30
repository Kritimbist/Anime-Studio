from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile, status
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from studio_engine.ui_jobs import enqueue_ui_job

router = APIRouter(prefix="/api", tags=["bible-settei"])

S3_PRESIGN_TTL = int(os.getenv("S3_PRESIGN_TTL_SEC", "3600"))
MAX_IMAGE_BYTES = 20 * 1024 * 1024


def _presign(store: Any, key: str | None) -> str | None:
    return store.presign_get_url(key, S3_PRESIGN_TTL) if key else None


class PatchBibleRequest(BaseModel):
    palette_json: dict[str, list[str]] | None = None
    visual_rules_md: str | None = None
    audio_rules_md: str | None = None
    negative_rules_md: str | None = None
    style_plate_asset_id: str | None = None


class GenerateStylePlateRequest(BaseModel):
    prompt: str = Field(default="Anime style plate, flat cel shading, painterly background.")
    set_active: bool = True


class ExtractSetteiRequest(BaseModel):
    episode_id: str | None = None


class CreateSetteiRequest(BaseModel):
    kind: Literal["character", "prop", "environment"]
    entity_code: str = Field(min_length=2, max_length=24)
    display_name: str = Field(min_length=1, max_length=120)
    anchor_phrases: list[str] = Field(default_factory=list)
    voice_profile: dict[str, Any] | None = None
    notes_md: str = ""


class PatchSetteiRequest(BaseModel):
    display_name: str | None = None
    anchor_phrases: list[str] | None = None
    voice_profile: dict[str, Any] | None = None
    notes_md: str | None = None


class GenerateSetteiAssetRequest(BaseModel):
    role: str = Field(default="front", max_length=32)
    prompt: str | None = None


@router.get("/projects/{project_slug}/bible")
def get_active_bible(project_slug: str, request: Request) -> dict[str, Any]:
    store = request.app.state.store
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT b.id, b.project_id, b.version, b.is_active, b.style_plate_asset_id,
                       b.palette_json, b.visual_rules_md, b.audio_rules_md, b.negative_rules_md,
                       b.created_at, a.s3_key AS style_plate_key
                FROM studio.project_bibles b
                JOIN studio.projects p ON p.id = b.project_id
                LEFT JOIN studio.assets a ON a.id = b.style_plate_asset_id
                WHERE p.slug = %s AND b.is_active = true
                LIMIT 1
                """,
                (project_slug,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Active Bible not found.")
            out = dict(row)
            out["style_plate_url"] = _presign(store, out.get("style_plate_key"))
            return out


@router.patch("/projects/{project_slug}/bible")
def patch_active_bible(project_slug: str, body: PatchBibleRequest, request: Request) -> dict[str, Any]:
    data = body.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(status_code=400, detail="No fields supplied.")
    clauses: list[str] = []
    values: list[Any] = []
    for k, v in data.items():
        clauses.append(f"{k} = %s")
        values.append(Jsonb(v) if k == "palette_json" else v)
    values.append(project_slug)

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"""
                    UPDATE studio.project_bibles b
                    SET {", ".join(clauses)}
                    FROM studio.projects p
                    WHERE p.id = b.project_id AND p.slug = %s AND b.is_active = true
                    RETURNING b.id, b.project_id, b.version, b.is_active, b.style_plate_asset_id,
                              b.palette_json, b.visual_rules_md, b.audio_rules_md, b.negative_rules_md
                    """,
                    values,
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Active Bible not found.")
                return dict(row)


@router.post("/projects/{project_slug}/bible/duplicate", status_code=status.HTTP_201_CREATED)
def duplicate_bible(project_slug: str, request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT b.* FROM studio.project_bibles b
                    JOIN studio.projects p ON p.id = b.project_id
                    WHERE p.slug = %s AND b.is_active = true
                    FOR UPDATE OF b
                    """,
                    (project_slug,),
                )
                cur_bible = cur.fetchone()
                if not cur_bible:
                    raise HTTPException(status_code=404, detail="Active Bible not found.")
                cur.execute(
                    "UPDATE studio.project_bibles SET is_active = false WHERE project_id = %s AND is_active = true",
                    (cur_bible["project_id"],),
                )
                cur.execute(
                    "SELECT COALESCE(MAX(version), 0) + 1 AS next_v FROM studio.project_bibles WHERE project_id = %s",
                    (cur_bible["project_id"],),
                )
                next_v = int(cur.fetchone()["next_v"])
                cur.execute(
                    """
                    INSERT INTO studio.project_bibles
                      (project_id, version, is_active, style_plate_asset_id,
                       palette_json, visual_rules_md, audio_rules_md, negative_rules_md)
                    VALUES (%s, %s, true, %s, %s, %s, %s, %s)
                    RETURNING id, project_id, version, is_active, style_plate_asset_id,
                              palette_json, visual_rules_md, audio_rules_md, negative_rules_md, created_at
                    """,
                    (
                        cur_bible["project_id"], next_v, cur_bible["style_plate_asset_id"],
                        Jsonb(cur_bible["palette_json"]), cur_bible["visual_rules_md"],
                        cur_bible["audio_rules_md"], cur_bible["negative_rules_md"],
                    ),
                )
                return dict(cur.fetchone())


@router.post("/projects/{project_slug}/bible/style-plate/generate", status_code=status.HTTP_202_ACCEPTED)
def generate_style_plate(project_slug: str, body: GenerateStylePlateRequest, request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT id FROM studio.projects WHERE slug = %s", (project_slug,))
            proj = cur.fetchone()
            if not proj:
                raise HTTPException(status_code=404, detail="Project not found.")
        return enqueue_ui_job(
            conn,
            project_id=str(proj["id"]),
            job_type="generate_style_plate",
            payload=body.model_dump(),
        )


@router.post("/projects/{project_slug}/bible/style-plate/upload")
async def upload_style_plate(
    project_slug: str,
    request: Request,
    file: UploadFile = File(...),
) -> dict[str, Any]:
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image exceeds 20 MB limit.")
    sha = hashlib.sha256(data).hexdigest()
    ext = Path(file.filename or "style_plate.png").suffix.lower() or ".png"
    mime = file.content_type or "image/png"
    s3_key = f"projects/{project_slug}/bible/style_plate_{sha[:12]}{ext}"

    store = request.app.state.store
    store.upload_bytes(data, s3_key, mime)

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT id FROM studio.projects WHERE slug = %s", (project_slug,))
                proj = cur.fetchone()
                if not proj:
                    raise HTTPException(status_code=404, detail="Project not found.")
                cur.execute(
                    """
                    INSERT INTO studio.assets (project_id, kind, s3_bucket, s3_key, sha256_hex, mime_type)
                    VALUES (%s, 'style_plate', %s, %s, %s, %s)
                    ON CONFLICT (project_id, s3_key) DO UPDATE SET sha256_hex = EXCLUDED.sha256_hex
                    RETURNING id
                    """,
                    (proj["id"], getattr(store, "bucket", "anime-studio"), s3_key, sha, mime),
                )
                asset_id = cur.fetchone()["id"]
                cur.execute(
                    "UPDATE studio.project_bibles SET style_plate_asset_id = %s WHERE project_id = %s AND is_active = true",
                    (asset_id, proj["id"]),
                )
    return {"asset_id": str(asset_id), "s3_key": s3_key, "url": _presign(store, s3_key)}


@router.get("/projects/{project_slug}/settei")
def list_settei(project_slug: str, request: Request) -> list[dict[str, Any]]:
    store = request.app.state.store
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT ent.id, ent.kind, ent.entity_code, ent.display_name,
                       ent.anchor_phrases, ent.voice_profile, ent.notes_md, ent.created_at
                FROM studio.settei_entities ent
                JOIN studio.projects p ON p.id = ent.project_id
                WHERE p.slug = %s
                ORDER BY ent.kind ASC, ent.entity_code ASC
                """,
                (project_slug,),
            )
            entities = [dict(r) for r in cur.fetchall()]
            if not entities:
                return []
            ent_ids = [e["id"] for e in entities]
            cur.execute(
                """
                SELECT ea.entity_id, ea.asset_id, ea.role, ea.sort_order, a.s3_key, a.kind
                FROM studio.settei_entity_assets ea
                JOIN studio.assets a ON a.id = ea.asset_id
                WHERE ea.entity_id = ANY(%s::uuid[])
                ORDER BY ea.sort_order ASC
                """,
                (ent_ids,),
            )
            by_entity: dict[Any, list[dict[str, Any]]] = {}
            for row in cur.fetchall():
                by_entity.setdefault(row["entity_id"], []).append(
                    {
                        "asset_id": str(row["asset_id"]),
                        "role": row["role"],
                        "sort_order": row["sort_order"],
                        "s3_key": row["s3_key"],
                        "url": _presign(store, row["s3_key"]),
                    }
                )
            for e in entities:
                e["assets"] = by_entity.get(e["id"], [])
            return entities


@router.post("/projects/{project_slug}/settei/extract", status_code=status.HTTP_202_ACCEPTED)
def extract_settei(project_slug: str, body: ExtractSetteiRequest, request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT id FROM studio.projects WHERE slug = %s", (project_slug,))
            proj = cur.fetchone()
            if not proj:
                raise HTTPException(status_code=404, detail="Project not found.")
        return enqueue_ui_job(
            conn,
            project_id=str(proj["id"]),
            episode_id=body.episode_id,
            job_type="extract_settei",
            payload={},
        )


@router.post("/projects/{project_slug}/settei", status_code=status.HTTP_201_CREATED)
def create_settei_entity(project_slug: str, body: CreateSetteiRequest, request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT id FROM studio.projects WHERE slug = %s", (project_slug,))
                proj = cur.fetchone()
                if not proj:
                    raise HTTPException(status_code=404, detail="Project not found.")
                try:
                    cur.execute(
                        """
                        INSERT INTO studio.settei_entities
                          (project_id, kind, entity_code, display_name, anchor_phrases, voice_profile, notes_md)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        RETURNING *
                        """,
                        (
                            proj["id"], body.kind, body.entity_code.strip().upper(),
                            body.display_name.strip(), Jsonb(body.anchor_phrases),
                            Jsonb(body.voice_profile) if body.voice_profile is not None else None,
                            body.notes_md,
                        ),
                    )
                    row = dict(cur.fetchone())
                except UniqueViolation:
                    raise HTTPException(status_code=409, detail=f"Entity code {body.entity_code!r} already exists.")
    row["assets"] = []
    return row


@router.patch("/settei/{entity_id}")
def patch_settei_entity(entity_id: str, body: PatchSetteiRequest, request: Request) -> dict[str, Any]:
    data = body.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(status_code=400, detail="No fields supplied.")
    clauses: list[str] = []
    values: list[Any] = []
    for k, v in data.items():
        clauses.append(f"{k} = %s")
        values.append(Jsonb(v) if k in {"anchor_phrases", "voice_profile"} and v is not None else v)
    values.append(entity_id)

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"UPDATE studio.settei_entities SET {', '.join(clauses)} WHERE id = %s RETURNING *",
                    values,
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Settei entity not found.")
                return dict(row)


@router.delete("/settei/{entity_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_settei_entity(entity_id: str, request: Request) -> None:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("DELETE FROM studio.settei_entities WHERE id = %s", (entity_id,))
                if cur.rowcount == 0:
                    raise HTTPException(status_code=404, detail="Settei entity not found.")


@router.post("/settei/{entity_id}/assets/generate", status_code=status.HTTP_202_ACCEPTED)
def generate_settei_asset(entity_id: str, body: GenerateSetteiAssetRequest, request: Request) -> dict[str, Any]:
    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT id, project_id FROM studio.settei_entities WHERE id = %s", (entity_id,))
            ent = cur.fetchone()
            if not ent:
                raise HTTPException(status_code=404, detail="Settei entity not found.")
        return enqueue_ui_job(
            conn,
            project_id=str(ent["project_id"]),
            job_type="generate_settei_asset",
            payload={"entity_id": str(ent["id"]), "role": body.role, "prompt": body.prompt},
        )


@router.post("/settei/{entity_id}/assets/upload")
async def upload_settei_asset(
    entity_id: str,
    request: Request,
    role: str = Form("front"),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image exceeds 20 MB limit.")
    sha = hashlib.sha256(data).hexdigest()
    ext = Path(file.filename or "ref.png").suffix.lower() or ".png"
    mime = file.content_type or "image/png"
    store = request.app.state.store

    with request.app.state.pools.studio_pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT ent.id, ent.project_id, ent.kind, ent.entity_code, p.slug AS project_slug
                    FROM studio.settei_entities ent
                    JOIN studio.projects p ON p.id = ent.project_id
                    WHERE ent.id = %s
                    """,
                    (entity_id,),
                )
                ent = cur.fetchone()
                if not ent:
                    raise HTTPException(status_code=404, detail="Settei entity not found.")
                s3_key = f"projects/{ent['project_slug']}/settei/{ent['entity_code']}_{role}_{sha[:12]}{ext}"
                store.upload_bytes(data, s3_key, mime)
                asset_kind = "bg_plate" if ent["kind"] == "environment" else "prop_ref" if ent["kind"] == "prop" else ("char_face" if role == "face_cu" else "char_turnaround")
                cur.execute(
                    """
                    INSERT INTO studio.assets (project_id, kind, s3_bucket, s3_key, sha256_hex, mime_type)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (project_id, s3_key) DO UPDATE SET sha256_hex = EXCLUDED.sha256_hex
                    RETURNING id
                    """,
                    (ent["project_id"], asset_kind, getattr(store, "bucket", "anime-studio"), s3_key, sha, mime),
                )
                asset_id = cur.fetchone()["id"]
                cur.execute(
                    "SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_ord FROM studio.settei_entity_assets WHERE entity_id = %s",
                    (ent["id"],),
                )
                next_ord = int(cur.fetchone()["next_ord"])
                cur.execute(
                    """
                    INSERT INTO studio.settei_entity_assets (project_id, entity_id, asset_id, role, sort_order)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (entity_id, asset_id) DO NOTHING
                    """,
                    (ent["project_id"], ent["id"], asset_id, role, next_ord),
                )
    return {"asset_id": str(asset_id), "s3_key": s3_key, "role": role, "url": _presign(store, s3_key)}

