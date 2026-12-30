from __future__ import annotations

import hashlib
import logging
import struct
import threading
import uuid
import zlib
from pathlib import Path
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from studio_engine.config import Settings
from studio_engine.llm.base import ScriptLLM
from studio_engine.postprocess.assemble_episode import assemble_episode
from studio_engine.postprocess.render_2d_motion import render_parallax_2_5d, render_still_ken_burns
from studio_engine.providers.kling import KlingVideoProvider
from studio_engine.repo.postgres import PostgresStudioRepo
from studio_engine.schemas.ekonte import CutShotSpec

logger = logging.getLogger("studio.ui_jobs")

VALID_UI_JOB_TYPES = frozenset({
    "split_scenes",
    "extract_settei",
    "generate_ekonte",
    "generate_style_plate",
    "generate_settei_asset",
    "generate_sample_frame",
    "preview_2d_motion",
    "assemble_episode",
})

ROLE_TO_ASSET_KIND = {
    "front": "char_turnaround",
    "three_quarter": "char_turnaround",
    "side": "char_turnaround",
    "face_cu": "char_face",
    "prop_ref": "prop_ref",
    "bg_plate": "bg_plate",
    "bg_day": "bg_plate",
    "bg_dusk": "bg_plate",
}


def make_mock_png(width: int = 320, height: int = 180, rgb: tuple[int, int, int] = (38, 44, 62)) -> bytes:
    """Builds a minimal valid RGB PNG without Pillow so mock image uploads render in browsers."""
    r, g, b = rgb
    scanline = b"\x00" + bytes([r, g, b]) * width
    raw = scanline * height

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


def enqueue_ui_job(
    conn: Any,
    *,
    project_id: str,
    job_type: str,
    payload: dict[str, Any],
    episode_id: str | None = None,
) -> dict[str, Any]:
    """Inserts a pending row into studio.ui_jobs and returns its API summary."""
    if job_type not in VALID_UI_JOB_TYPES:
        raise ValueError(f"Unsupported ui_job type: {job_type!r}")
    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                INSERT INTO studio.ui_jobs (project_id, episode_id, job_type, payload_json, status)
                VALUES (%s, %s, %s, %s, 'pending')
                RETURNING id, project_id, episode_id, job_type, status, created_at
                """,
                (project_id, episode_id, job_type, Jsonb(payload)),
            )
            return dict(cur.fetchone())


class UiJobRunner:
    """Background SKIP LOCKED worker for asynchronous Studio OS UI jobs."""

    def __init__(
        self,
        *,
        studio_pool: Any,
        studio_db_uri: str,
        store: Any,
        provider: KlingVideoProvider,
        llm: ScriptLLM,
        settings: Settings,
        poll_interval_sec: float = 2.0,
    ) -> None:
        self.studio_pool = studio_pool
        self.studio_db_uri = studio_db_uri
        self.store = store
        self.provider = provider
        self.llm = llm
        self.settings = settings
        self.poll_interval_sec = poll_interval_sec
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def _claim_next_job(self, conn: Any) -> dict[str, Any] | None:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT j.id, j.project_id, j.episode_id, j.job_type, j.payload_json,
                           p.slug AS project_slug
                    FROM studio.ui_jobs j
                    JOIN studio.projects p ON p.id = j.project_id
                    WHERE j.status = 'pending'
                    ORDER BY j.created_at ASC
                    LIMIT 1
                    FOR UPDATE OF j SKIP LOCKED
                    """
                )
                row = cur.fetchone()
                if not row:
                    return None
                cur.execute(
                    """
                    UPDATE studio.ui_jobs
                    SET status = 'running', started_at = now()
                    WHERE id = %s
                    """,
                    (row["id"],),
                )
                return dict(row)

    def _complete_job(self, conn: Any, job_id: str, result: dict[str, Any]) -> None:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE studio.ui_jobs
                    SET status = 'succeeded', result_json = %s, completed_at = now(), error_message = NULL
                    WHERE id = %s
                    """,
                    (Jsonb(result), job_id),
                )

    def _fail_job(self, conn: Any, job_id: str, message: str) -> None:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE studio.ui_jobs
                    SET status = 'failed', error_message = %s, completed_at = now()
                    WHERE id = %s
                    """,
                    (message[:2000], job_id),
                )

    def _upload_image_or_mock(
        self,
        *,
        s3_key_prefix: str,
        prompt: str,
        ref_entries: list[dict[str, str]],
        project_slug: str,
        episode_slug: str,
        cut_key: str,
        slot_name: str,
        aspect_ratio: str = "16:9",
        resolution: str = "2K",
        mock_rgb: tuple[int, int, int] = (38, 44, 62),
    ) -> tuple[str, str, int, int]:
        """Generates via Kling Image 4.0 or uploads a valid mock PNG when backend=mock."""
        if self.provider.cfg.backend == "mock":
            png_bytes = make_mock_png(640 if aspect_ratio == "16:9" else 360, 360, rgb=mock_rgb)
            sha = hashlib.sha256(png_bytes).hexdigest()
            s3_key = f"{s3_key_prefix}_{sha[:12]}.png"
            self.store.upload_bytes(png_bytes, s3_key, "image/png")
            return s3_key, sha, (640 if aspect_ratio == "16:9" else 360), 360

        spec_stub = {"keyframes": {"aspect_ratio": aspect_ratio, "resolution": resolution}}
        s3_key = self.provider._submit_image_4_0_frame(
            prompt=prompt,
            ref_entries=ref_entries,
            spec=spec_stub,
            project_slug=project_slug,
            episode_slug=episode_slug,
            cut_key=cut_key,
            slot_name="start" if slot_name == "start" else "end",
        )
        # Compute deterministic placeholder hash from s3_key when remote file is already in S3
        sha = hashlib.sha256(s3_key.encode("utf-8")).hexdigest()
        return s3_key, sha, 1920, 1080

    def _register_image(
        self,
        repo: PostgresStudioRepo,
        *,
        project_id: str,
        kind: str,
        s3_key: str,
        sha: str,
        width: int,
        height: int,
    ) -> str:
        return repo.register_asset(
            project_id=project_id,
            kind=kind,
            s3_key=s3_key,
            sha256_hex=sha,
            mime_type="image/png",
            width_px=width,
            height_px=height,
            duration_sec=None,
            fps=None,
            loudness_lufs=None,
        )

    def _handle_job(self, conn: Any, job: dict[str, Any]) -> dict[str, Any]:
        jtype = job["job_type"]
        project_id = str(job["project_id"])
        project_slug = str(job["project_slug"])
        episode_id = str(job["episode_id"]) if job.get("episode_id") else None
        payload = dict(job.get("payload_json") or {})
        repo = PostgresStudioRepo(conn, s3_bucket=getattr(self.store, "bucket", "anime-studio"))

        if jtype == "split_scenes":
            if not episode_id:
                raise ValueError("split_scenes requires episode_id.")
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    "SELECT id, title FROM studio.episodes WHERE id = %s AND project_id = %s",
                    (episode_id, project_id),
                )
                ep = cur.fetchone()
                if not ep:
                    raise LookupError("Episode not found.")
                chapter_ids = payload.get("chapter_ids")
                if chapter_ids:
                    cur.execute(
                        """
                        SELECT id, title, content_md FROM studio.chapters
                        WHERE project_id = %s AND id = ANY(%s::uuid[])
                        ORDER BY chapter_index ASC
                        """,
                        (project_id, chapter_ids),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id, title, content_md FROM studio.chapters
                        WHERE project_id = %s AND episode_id = %s
                        ORDER BY chapter_index ASC
                        """,
                        (project_id, episode_id),
                    )
                chapters = list(cur.fetchall())
            if not chapters:
                raise ValueError("No chapters assigned to this episode.")

            combined_text = "\n\n".join(f"# {c['title']}\n\n{c['content_md']}" for c in chapters)
            first_chapter_id = str(chapters[0]["id"])
            scenes = self.llm.split_scenes(combined_text, ep["title"])

            created_ids: list[str] = []
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    if payload.get("replace_existing"):
                        cur.execute(
                            "DELETE FROM studio.scenes WHERE project_id = %s AND episode_id = %s",
                            (project_id, episode_id),
                        )
                    cur.execute(
                        "SELECT COALESCE(MAX(seq_order), 0) AS max_seq FROM studio.scenes WHERE episode_id = %s",
                        (episode_id,),
                    )
                    base_seq = int(cur.fetchone()["max_seq"])
                    for idx, sc in enumerate(scenes, start=1):
                        seq = base_seq + idx
                        code = f"S{seq:02d}"
                        cur.execute(
                            """
                            INSERT INTO studio.scenes
                              (project_id, episode_id, chapter_id, scene_code, seq_order,
                               title, summary_md, source_excerpt_md, location_hint, time_of_day, est_duration_sec)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (episode_id, scene_code) DO UPDATE SET
                              title = EXCLUDED.title,
                              summary_md = EXCLUDED.summary_md,
                              source_excerpt_md = EXCLUDED.source_excerpt_md,
                              location_hint = EXCLUDED.location_hint,
                              time_of_day = EXCLUDED.time_of_day,
                              est_duration_sec = EXCLUDED.est_duration_sec
                            RETURNING id
                            """,
                            (
                                project_id,
                                episode_id,
                                first_chapter_id,
                                code,
                                seq,
                                str(sc.get("title") or f"Scene {seq}")[:200],
                                str(sc.get("summary_md") or ""),
                                str(sc.get("source_excerpt_md") or ""),
                                str(sc.get("location_hint") or ""),
                                str(sc.get("time_of_day") or ""),
                                max(3, int(sc.get("est_duration_sec") or 15)),
                            ),
                        )
                        created_ids.append(str(cur.fetchone()["id"]))
            return {"scene_count": len(created_ids), "scene_ids": created_ids}

        if jtype == "extract_settei":
            with conn.cursor(row_factory=dict_row) as cur:
                if episode_id:
                    cur.execute(
                        """
                        SELECT content_md FROM studio.chapters
                        WHERE project_id = %s AND episode_id = %s
                        ORDER BY chapter_index ASC
                        """,
                        (project_id, episode_id),
                    )
                else:
                    cur.execute(
                        """
                        SELECT content_md FROM studio.chapters
                        WHERE project_id = %s
                        ORDER BY chapter_index ASC
                        """,
                        (project_id,),
                    )
                text = "\n\n".join(r["content_md"] for r in cur.fetchall())
                cur.execute(
                    "SELECT entity_code FROM studio.settei_entities WHERE project_id = %s",
                    (project_id,),
                )
                existing_codes = [str(r["entity_code"]) for r in cur.fetchall()]
            if not text.strip():
                raise ValueError("No script/chapter text found to extract Settei entities.")
            candidates = self.llm.extract_settei(text, existing_codes)
            return {"candidates": candidates, "count": len(candidates)}

        if jtype == "generate_ekonte":
            if not episode_id:
                raise ValueError("generate_ekonte requires episode_id.")
            scene_id = payload.get("scene_id")
            if not scene_id:
                raise ValueError("generate_ekonte requires payload.scene_id.")
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    "SELECT * FROM studio.scenes WHERE id = %s AND project_id = %s AND episode_id = %s",
                    (scene_id, project_id, episode_id),
                )
                scene = cur.fetchone()
                if not scene:
                    raise LookupError("Scene not found.")
                cur.execute(
                    """
                    SELECT e.slug AS episode_slug, b.palette_json, b.visual_rules_md, b.audio_rules_md,
                           a.s3_key AS style_plate_s3_key
                    FROM studio.episodes e
                    JOIN studio.project_bibles b ON b.id = e.bible_id
                    LEFT JOIN studio.assets a ON a.id = b.style_plate_asset_id
                    WHERE e.id = %s AND e.project_id = %s
                    """,
                    (episode_id, project_id),
                )
                ep_bible = cur.fetchone()
                cur.execute(
                    """
                    SELECT kind, entity_code, display_name, anchor_phrases, voice_profile, notes_md
                    FROM studio.settei_entities
                    WHERE project_id = %s
                    ORDER BY entity_code ASC
                    """,
                    (project_id,),
                )
                settei = [dict(r) for r in cur.fetchall()]
                cur.execute(
                    "SELECT COALESCE(MAX(seq_order), 0) AS max_seq FROM studio.cuts WHERE episode_id = %s",
                    (episode_id,),
                )
                start_seq = int(cur.fetchone()["max_seq"]) + 1

            raw_cuts = self.llm.generate_ekonte(dict(scene), dict(ep_bible), settei, start_seq=start_seq)
            created_cut_ids: list[str] = []
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    for idx, raw in enumerate(raw_cuts):
                        spec = CutShotSpec.model_validate(raw)
                        seq = start_seq + idx
                        cut_code = f"C{seq:03d}"
                        spec_dict = spec.model_dump(mode="json")
                        spec_dict["cut_code"] = cut_code
                        spec_dict["seq_order"] = seq
                        spec_dict["scene_code"] = scene["scene_code"]
                        thread_id = f"{project_slug}:{ep_bible['episode_slug']}:{scene['scene_code']}-{cut_code}:{uuid.uuid4().hex[:6]}"
                        cur.execute(
                            """
                            INSERT INTO studio.cuts
                              (project_id, episode_id, scene_code, cut_code, seq_order,
                               continuity, shot_spec_json, status, active_model, langgraph_thread_id)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, 'draft', %s, %s)
                            RETURNING id
                            """,
                            (
                                project_id,
                                episode_id,
                                scene["scene_code"],
                                cut_code,
                                seq,
                                spec.continuity.mode,
                                Jsonb(spec_dict),
                                spec.routing.primary_model,
                                thread_id,
                            ),
                        )
                        created_cut_ids.append(str(cur.fetchone()["id"]))
            return {"cut_ids": created_cut_ids, "count": len(created_cut_ids)}

        if jtype == "generate_style_plate":
            prompt = str(payload.get("prompt") or "Anime style plate, flat cel shading, painterly dusk background.")
            set_active = bool(payload.get("set_active", True))
            s3_key, sha, w, h = self._upload_image_or_mock(
                s3_key_prefix=f"projects/{project_slug}/bible/style_plate",
                prompt=prompt,
                ref_entries=[],
                project_slug=project_slug,
                episode_slug="bible",
                cut_key="style-plate",
                slot_name="start",
                mock_rgb=(45, 58, 92),
            )
            asset_id = self._register_image(
                repo,
                project_id=project_id,
                kind="style_plate",
                s3_key=s3_key,
                sha=sha,
                width=w,
                height=h,
            )
            if set_active:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            UPDATE studio.project_bibles
                            SET style_plate_asset_id = %s
                            WHERE project_id = %s AND is_active = true
                            """,
                            (asset_id, project_id),
                        )
            return {"asset_id": asset_id, "s3_key": s3_key, "set_active": set_active}

        if jtype == "generate_settei_asset":
            entity_id = payload.get("entity_id")
            role = str(payload.get("role") or "front")
            if not entity_id:
                raise ValueError("generate_settei_asset requires payload.entity_id.")
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    "SELECT entity_code, display_name, kind, anchor_phrases FROM studio.settei_entities WHERE id = %s AND project_id = %s",
                    (entity_id, project_id),
                )
                ent = cur.fetchone()
                if not ent:
                    raise LookupError("Settei entity not found.")
                cur.execute(
                    """
                    SELECT a.s3_key FROM studio.project_bibles b
                    JOIN studio.assets a ON a.id = b.style_plate_asset_id
                    WHERE b.project_id = %s AND b.is_active = true
                    """,
                    (project_id,),
                )
                sp = cur.fetchone()
            ref_entries = [{"slot": "@1", "code": "STYLE_PLATE", "s3_key": sp["s3_key"]}] if sp else []
            anchors = ", ".join(ent["anchor_phrases"] or [])
            prompt = str(payload.get("prompt") or f"{ent['display_name']} ({role}). Anchors: {anchors}.")
            rgb = (68, 52, 92) if ent["kind"] == "character" else (48, 76, 68) if ent["kind"] == "environment" else (88, 66, 44)
            s3_key, sha, w, h = self._upload_image_or_mock(
                s3_key_prefix=f"projects/{project_slug}/settei/{ent['entity_code']}_{role}",
                prompt=prompt,
                ref_entries=ref_entries,
                project_slug=project_slug,
                episode_slug="settei",
                cut_key=f"{ent['entity_code']}-{role}",
                slot_name="start",
                mock_rgb=rgb,
            )
            asset_kind = ROLE_TO_ASSET_KIND.get(role, "bg_plate" if ent["kind"] == "environment" else "prop_ref" if ent["kind"] == "prop" else "char_turnaround")
            asset_id = self._register_image(
                repo,
                project_id=project_id,
                kind=asset_kind,
                s3_key=s3_key,
                sha=sha,
                width=w,
                height=h,
            )
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        "SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_ord FROM studio.settei_entity_assets WHERE entity_id = %s",
                        (entity_id,),
                    )
                    next_ord = int(cur.fetchone()["next_ord"])
                    cur.execute(
                        """
                        INSERT INTO studio.settei_entity_assets (project_id, entity_id, asset_id, role, sort_order)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (entity_id, asset_id) DO NOTHING
                        """,
                        (project_id, entity_id, asset_id, role, next_ord),
                    )
            return {"asset_id": asset_id, "s3_key": s3_key, "role": role}

        if jtype == "generate_sample_frame":
            cut_id = payload.get("cut_id")
            slot = str(payload.get("slot") or "start")
            if slot not in {"start", "end"} or not cut_id:
                raise ValueError("generate_sample_frame requires cut_id and slot ('start'|'end').")
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT c.id, c.scene_code, c.cut_code, c.shot_spec_json, e.slug AS episode_slug,
                           a_sp.s3_key AS style_plate_key
                    FROM studio.cuts c
                    JOIN studio.episodes e ON e.id = c.episode_id
                    JOIN studio.project_bibles b ON b.id = e.bible_id
                    LEFT JOIN studio.assets a_sp ON a_sp.id = b.style_plate_asset_id
                    WHERE c.id = %s AND c.project_id = %s
                    """,
                    (cut_id, project_id),
                )
                cut = cur.fetchone()
                if not cut:
                    raise LookupError("Cut not found.")
            spec = cut["shot_spec_json"] or {}
            kf = spec.get("keyframes") or {}
            prompt = str(payload.get("prompt") or kf.get(f"{slot}_prompt") or f"Anime {slot} frame for {cut['scene_code']}-{cut['cut_code']}")
            ref_entries = [{"slot": "@1", "code": "STYLE_PLATE", "s3_key": cut["style_plate_key"]}] if cut["style_plate_key"] else []
            s3_key, sha, w, h = self._upload_image_or_mock(
                s3_key_prefix=f"projects/{project_slug}/episodes/{cut['episode_slug']}/keyframes/{cut['scene_code']}-{cut['cut_code']}_{slot}",
                prompt=prompt,
                ref_entries=ref_entries,
                project_slug=project_slug,
                episode_slug=cut["episode_slug"],
                cut_key=f"{cut['scene_code']}-{cut['cut_code']}",
                slot_name=slot,
                aspect_ratio=str(kf.get("aspect_ratio") or "16:9"),
                resolution=str(kf.get("resolution") or "2K"),
                mock_rgb=(54, 62, 90) if slot == "start" else (74, 52, 86),
            )
            asset_id = self._register_image(
                repo,
                project_id=project_id,
                kind=f"keyframe_{slot}",
                s3_key=s3_key,
                sha=sha,
                width=w,
                height=h,
            )
            col = "start_frame_asset_id" if slot == "start" else "end_frame_asset_id"
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        f"UPDATE studio.cuts SET {col} = %s, version = version + 1, updated_at = now() WHERE id = %s",
                        (asset_id, cut_id),
                    )
            return {"asset_id": asset_id, "s3_key": s3_key, "slot": slot}

        if jtype == "preview_2d_motion":
            cut_id = payload.get("cut_id")
            if not cut_id:
                raise ValueError("preview_2d_motion requires payload.cut_id.")
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT c.scene_code, c.cut_code, c.shot_spec_json, e.slug AS episode_slug,
                           a_start.s3_key AS start_frame_key
                    FROM studio.cuts c
                    JOIN studio.episodes e ON e.id = c.episode_id
                    LEFT JOIN studio.assets a_start ON a_start.id = c.start_frame_asset_id
                    WHERE c.id = %s AND c.project_id = %s
                    """,
                    (cut_id, project_id),
                )
                cut = cur.fetchone()
                if not cut:
                    raise LookupError("Cut not found.")
            if not cut["start_frame_key"]:
                raise ValueError("Generate or upload a Start Frame before previewing 2D motion.")
            spec = cut["shot_spec_json"] or {}
            routing = spec.get("routing") or {}
            render_mode = str(payload.get("render_mode") or routing.get("render_mode") or "still_ken_burns")
            motion_cfg = dict(payload.get("motion_2d") or routing.get("motion_2d") or {})
            duration_sec = float(spec.get("duration_sec") or 4.0)
            cut_key = f"{cut['scene_code']}-{cut['cut_code']}_preview"

            if render_mode == "parallax_2_5d":
                res = render_parallax_2_5d(
                    layers=motion_cfg.get("layers") or [],
                    duration_sec=duration_sec,
                    motion_cfg=motion_cfg,
                    project_id=project_id,
                    project_slug=project_slug,
                    episode_slug=cut["episode_slug"],
                    cut_code_key=cut_key,
                    store=self.store,
                    registrar=repo,
                    x264_threads=self.settings.x264_threads,
                )
            else:
                res = render_still_ken_burns(
                    image_s3_key=cut["start_frame_key"],
                    duration_sec=duration_sec,
                    motion_cfg=motion_cfg,
                    project_id=project_id,
                    project_slug=project_slug,
                    episode_slug=cut["episode_slug"],
                    cut_code_key=cut_key,
                    store=self.store,
                    registrar=repo,
                    x264_threads=self.settings.x264_threads,
                )
            return {
                "s3_key": res["composited_s3_key"],
                "composited_asset_id": res["composited_asset_id"],
                "render_mode": render_mode,
                "duration_sec": duration_sec,
            }

        if jtype == "assemble_episode":
            if not episode_id:
                raise ValueError("assemble_episode requires episode_id.")
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    "SELECT slug FROM studio.episodes WHERE id = %s AND project_id = %s",
                    (episode_id, project_id),
                )
                ep = cur.fetchone()
                if not ep:
                    raise LookupError("Episode not found.")
                cur.execute(
                    "SELECT plan_json FROM studio.audio_plans WHERE episode_id = %s",
                    (episode_id,),
                )
                ap = cur.fetchone()
            audio_plan = dict(ap["plan_json"]) if ap and ap.get("plan_json") else {
                "schema_version": "1.0.0",
                "project_slug": project_slug,
                "episode_slug": ep["slug"],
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
            return assemble_episode(
                db_uri=self.studio_db_uri,
                store=self.store,
                project_slug=project_slug,
                episode_slug=ep["slug"],
                audio_plan=audio_plan,
                x264_threads=int(payload.get("x264_threads") or self.settings.x264_threads),
                allow_partial=bool(payload.get("allow_partial", False)),
                lock_episode=bool(payload.get("lock_episode", False)),
                local_out_dir=Path(payload["local_out_dir"]) if payload.get("local_out_dir") else None,
            )

        raise ValueError(f"Unhandled ui_job type: {jtype!r}")

    def run_once(self) -> bool:
        with self.studio_pool.connection() as conn:
            job = self._claim_next_job(conn)
            if not job:
                return False
            job_id = str(job["id"])
            logger.info("Running ui_job %s (%s)", job_id, job["job_type"])
            try:
                result = self._handle_job(conn, job)
                self._complete_job(conn, job_id, result)
                logger.info("Completed ui_job %s (%s)", job_id, job["job_type"])
            except Exception as exc:
                logger.exception("ui_job %s (%s) failed", job_id, job["job_type"])
                self._fail_job(conn, job_id, str(exc))
            return True

    def run_forever(self) -> None:
        logger.info("UiJobRunner online (poll=%.1fs).", self.poll_interval_sec)
        while not self._stop_event.is_set():
            try:
                worked = self.run_once()
                if not worked:
                    self._stop_event.wait(self.poll_interval_sec)
            except Exception:
                logger.exception("UiJobRunner loop error")
                self._stop_event.wait(self.poll_interval_sec)

