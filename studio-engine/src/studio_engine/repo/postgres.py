from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

import psycopg
from psycopg import sql
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from studio_engine.providers.kling import DRAFT_EXPIRY_TTL, TaskHandle

MONEY_QUANT = Decimal("0.0001")
DRIFT_QUANT = Decimal("0.001")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

VALID_CUT_STATUSES = frozenset({
    "draft", "pending", "keyframe_gen", "keyframe_review", "draft_gen",
    "critic_eval", "draft_review", "final_gen", "post_process",
    "approved", "needs_human_fix", "expired_draft",
})

VALID_JOB_STAGES = frozenset({
    "keyframe_start", "keyframe_end", "draft_480p", "final_1080p", "fallback_4_0",
})

VALID_REVIEW_GATES = frozenset({
    "ekonte_gate", "keyframe_gate", "draft_critic", "draft_human_gate", "final_qc",
})

VALID_REVIEW_DECISIONS = frozenset({
    "approve", "retry_video", "regen_keyframe", "route_kling_4_0", "abort",
})

VALID_REVIEWER_TYPES = frozenset({"vision_llm", "human"})

STAGE_TO_ASSET_KIND: dict[str, str] = {
    "keyframe_start": "keyframe_start",
    "keyframe_end": "keyframe_end",
    "draft_480p": "draft_video",
    "fallback_4_0": "draft_video",
    "final_1080p": "final_video",
}

STAGE_TO_CUT_ASSET_COLUMN: dict[str, str] = {
    "keyframe_start": "start_frame_asset_id",
    "keyframe_end": "end_frame_asset_id",
    "final_1080p": "final_asset_id",
}

ALLOWED_CUT_UPDATE_COLUMNS = frozenset({
    "active_model",
    "start_frame_asset_id",
    "end_frame_asset_id",
    "active_draft_job_id",
    "final_asset_id",
    "composited_asset_id",
    "extracted_last_frame",
    "keyframe_attempts",
    "max_keyframe_attempts",
    "draft_attempts",
    "max_draft_attempts",
    "claimed_by",
    "lease_expires_at",
})


class DuplicateActiveJobError(RuntimeError):
    """Raised when a conflicting queued/running job already exists for the same prompt hash."""


def _to_money(value: Decimal | int | float | str) -> Decimal:
    return Decimal(str(value)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _to_drift(value: Decimal | int | float | str) -> Decimal:
    dec = Decimal(str(value))
    dec = max(Decimal("0"), min(Decimal("1"), dec))
    return dec.quantize(DRIFT_QUANT, rounding=ROUND_HALF_UP)


def _parse_utc_dt(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        dt = value
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class PostgresStudioRepo:
    """
    Concrete PostgreSQL implementation satisfying both:
      - studio_graph.StudioRepo
      - post_process_worker.AssetRegistrar
    """

    def __init__(
        self,
        conn: psycopg.Connection[Any],
        *,
        s3_bucket: str | None = None,
    ) -> None:
        self.conn = conn
        self.s3_bucket = s3_bucket or os.getenv("S3_BUCKET", "anime-studio")

    # ------------------------------------------------------------------
    # 1. Cut & Bible Bundle Loader (Cross-Project Scoped)
    # ------------------------------------------------------------------
    def load_cut_bundle(self, project_slug: str, cut_id: str) -> dict[str, Any]:
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT
                  c.id AS cut_id,
                  c.project_id,
                  c.episode_id,
                  c.scene_code,
                  c.cut_code,
                  c.continuity,
                  c.shot_spec_json,
                  c.active_model,
                  c.keyframe_attempts,
                  c.max_keyframe_attempts,
                  c.draft_attempts,
                  c.max_draft_attempts,
                  p.slug AS project_slug,
                  e.slug AS episode_slug,
                  b.id AS bible_id,
                  b.version AS bible_version,
                  b.palette_json,
                  b.visual_rules_md,
                  b.audio_rules_md,
                  b.negative_rules_md,
                  a_style.s3_key AS style_plate_s3_key,
                  a_start.s3_key AS start_frame_s3,
                  a_end.s3_key AS end_frame_s3,
                  a_prev.s3_key AS prev_last_frame_s3
                FROM studio.cuts c
                JOIN studio.projects p ON p.id = c.project_id
                JOIN studio.episodes e ON e.project_id = c.project_id AND e.id = c.episode_id
                JOIN studio.project_bibles b ON b.project_id = c.project_id AND b.id = e.bible_id
                LEFT JOIN studio.assets a_style
                  ON a_style.project_id = c.project_id AND a_style.id = b.style_plate_asset_id
                LEFT JOIN studio.assets a_start
                  ON a_start.project_id = c.project_id AND a_start.id = c.start_frame_asset_id
                LEFT JOIN studio.assets a_end
                  ON a_end.project_id = c.project_id AND a_end.id = c.end_frame_asset_id
                LEFT JOIN studio.cuts prev
                  ON prev.project_id = c.project_id AND prev.id = c.prev_cut_id
                LEFT JOIN studio.assets a_prev
                  ON a_prev.project_id = c.project_id AND a_prev.id = prev.extracted_last_frame
                WHERE c.id = %s AND p.slug = %s
                """,
                (cut_id, project_slug),
            )
            row = cur.fetchone()
            if not row:
                raise LookupError(f"Cut {cut_id!r} not found in project {project_slug!r}.")

            cur.execute(
                """
                SELECT ent.entity_code, a.s3_key
                FROM studio.settei_entities ent
                JOIN studio.settei_entity_assets ea
                  ON ea.project_id = ent.project_id AND ea.entity_id = ent.id
                JOIN studio.assets a
                  ON a.project_id = ea.project_id AND a.id = ea.asset_id
                WHERE ent.project_id = %s
                ORDER BY ent.entity_code ASC, ea.sort_order ASC
                """,
                (row["project_id"],),
            )
            entity_assets: dict[str, list[str]] = {}
            for ea in cur.fetchall():
                entity_assets.setdefault(ea["entity_code"], []).append(ea["s3_key"])

        return {
            "project_id": str(row["project_id"]),
            "project_slug": row["project_slug"],
            "episode_id": str(row["episode_id"]),
            "episode_slug": row["episode_slug"],
            "cut_id": str(row["cut_id"]),
            "cut_code_key": f"{row['scene_code']}-{row['cut_code']}",
            "scene_code": row["scene_code"],
            "cut_code": row["cut_code"],
            "continuity": row["continuity"],
            "shot_spec": row["shot_spec_json"],
            "bible": {
                "bible_id": str(row["bible_id"]),
                "version": int(row["bible_version"]),
                "style_plate_s3_key": row["style_plate_s3_key"],
                "palette": row["palette_json"],
                "visual_rules_md": row["visual_rules_md"],
                "audio_rules_md": row["audio_rules_md"],
                "negative_rules_md": row["negative_rules_md"],
                "entity_assets": entity_assets,
            },
            "start_frame_s3": row["start_frame_s3"],
            "end_frame_s3": row["end_frame_s3"],
            "prev_last_frame_s3": row["prev_last_frame_s3"],
            "active_model": row["active_model"],
            "keyframe_attempts": int(row["keyframe_attempts"]),
            "max_keyframe_attempts": int(row["max_keyframe_attempts"]),
            "draft_attempts": int(row["draft_attempts"]),
            "max_draft_attempts": int(row["max_draft_attempts"]),
        }

    # ------------------------------------------------------------------
    # 2. Transactional Budget Reservation & Inspection
    # ------------------------------------------------------------------
    def reserve_budget(self, episode_id: str, est_usd: float) -> bool:
        est = _to_money(est_usd)
        if est < Decimal("0"):
            raise ValueError(f"Budget reservation estimate must be non-negative; got {est_usd!r}")

        with self.conn.transaction():
            with self.conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT budget_cap_usd, spent_usd
                    FROM studio.episodes
                    WHERE id = %s
                    FOR UPDATE
                    """,
                    (episode_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise LookupError(f"Episode not found: {episode_id!r}")

                cap = row["budget_cap_usd"]
                spent = row["spent_usd"]
                if spent + est > cap:
                    return False

                cur.execute(
                    "UPDATE studio.episodes SET spent_usd = spent_usd + %s WHERE id = %s",
                    (est, episode_id),
                )
                return True

    def get_episode_budget(self, episode_id: str) -> dict[str, Decimal]:
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT budget_cap_usd, spent_usd FROM studio.episodes WHERE id = %s",
                (episode_id,),
            )
            row = cur.fetchone()
            if not row:
                raise LookupError(f"Episode not found: {episode_id!r}")
            return {
                "budget_cap_usd": row["budget_cap_usd"],
                "spent_usd": row["spent_usd"],
                "remaining_usd": row["budget_cap_usd"] - row["spent_usd"],
            }

    # ------------------------------------------------------------------
    # 3. Asset Persistence (Also Satisfies post_process_worker.AssetRegistrar)
    # ------------------------------------------------------------------
    def _upsert_asset_tx(
        self,
        cur: psycopg.Cursor[Any],
        *,
        project_id: str,
        kind: str,
        s3_key: str,
        sha256_hex: str,
        mime_type: str,
        width_px: int | None = None,
        height_px: int | None = None,
        duration_sec: float | None = None,
        fps: float | None = None,
        loudness_lufs: float | None = None,
    ) -> str:
        digest = sha256_hex.lower()
        if not _HEX64_RE.match(digest):
            raise ValueError(f"sha256_hex must be a 64-character hex digest; got {sha256_hex!r}")

        cur.execute(
            """
            INSERT INTO studio.assets (
              project_id, kind, s3_bucket, s3_key, sha256_hex, mime_type,
              width_px, height_px, duration_sec, fps, loudness_lufs
            )
            VALUES (%s, %s::studio.asset_type, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (project_id, s3_key)
            DO UPDATE SET
              sha256_hex = studio.assets.sha256_hex,
              width_px = COALESCE(studio.assets.width_px, EXCLUDED.width_px),
              height_px = COALESCE(studio.assets.height_px, EXCLUDED.height_px),
              duration_sec = COALESCE(studio.assets.duration_sec, EXCLUDED.duration_sec),
              fps = COALESCE(studio.assets.fps, EXCLUDED.fps),
              loudness_lufs = COALESCE(studio.assets.loudness_lufs, EXCLUDED.loudness_lufs)
            RETURNING id
            """,
            (
                project_id, kind, self.s3_bucket, s3_key, digest, mime_type,
                width_px, height_px, duration_sec, fps, loudness_lufs,
            ),
        )
        return str(cur.fetchone()[0])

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
    ) -> str:
        with self.conn.transaction():
            with self.conn.cursor() as cur:
                return self._upsert_asset_tx(
                    cur,
                    project_id=project_id,
                    kind=kind,
                    s3_key=s3_key,
                    sha256_hex=sha256_hex,
                    mime_type=mime_type,
                    width_px=width_px,
                    height_px=height_px,
                    duration_sec=duration_sec,
                    fps=fps,
                    loudness_lufs=loudness_lufs,
                )

    # ------------------------------------------------------------------
    # 4. Job Submission, Completion Reconciliation & Failure Refund
    # ------------------------------------------------------------------
    def record_job_submitted(self, job: dict[str, Any]) -> str:
        job_stage = str(job["job_stage"])
        if job_stage not in VALID_JOB_STAGES:
            raise ValueError(f"Invalid job_stage: {job_stage!r}")

        status = str(job.get("status", "queued"))
        if status not in ("queued", "running"):
            raise ValueError(f"Submitted job status must be 'queued' or 'running'; got {status!r}")

        provider_task_id: str | None = job.get("provider_task_id")
        inferred_provider = "unknown"
        inferred_model = "unknown"
        if provider_task_id:
            try:
                handle = TaskHandle.decode(provider_task_id)
                inferred_provider = handle.backend
                inferred_model = handle.model
            except Exception:
                pass

        compiled_prompt = str(job.get("compiled_prompt", ""))
        request_payload = job.get("request_payload")
        if request_payload is None:
            request_payload = {}

        prompt_hash = job.get("prompt_hash")
        if not prompt_hash:
            seed = compiled_prompt or provider_task_id or json.dumps(request_payload, sort_keys=True)
            prompt_hash = _sha256_hex(seed)
        prompt_hash = str(prompt_hash).lower()
        if not _HEX64_RE.match(prompt_hash):
            raise ValueError(f"prompt_hash must be 64 hex chars; got {prompt_hash!r}")

        est_usd = _to_money(job.get("estimated_cost_usd", 0))
        provider = str(job.get("provider") or inferred_provider)
        model_name = str(job.get("model_name") or inferred_model)

        with self.conn.transaction():
            with self.conn.cursor(row_factory=dict_row) as cur:
                project_id = job.get("project_id")
                episode_id = job.get("episode_id")
                duration_sec = job.get("duration_sec")

                if not project_id or not episode_id or duration_sec is None:
                    cur.execute(
                        """
                        SELECT project_id, episode_id, (shot_spec_json->>'duration_sec')::numeric AS duration_sec
                        FROM studio.cuts
                        WHERE id = %s
                        """,
                        (job["cut_id"],),
                    )
                    cut_row = cur.fetchone()
                    if not cut_row:
                        raise LookupError(f"Cut not found: {job['cut_id']!r}")
                    project_id = project_id or str(cut_row["project_id"])
                    episode_id = episode_id or str(cut_row["episode_id"])
                    if duration_sec is None and cut_row["duration_sec"] is not None:
                        duration_sec = float(cut_row["duration_sec"])

                # Nested savepoint lets UniqueViolation recover cleanly without aborting outer tx.
                try:
                    with self.conn.transaction():
                        cur.execute(
                            """
                            INSERT INTO studio.generation_jobs (
                              project_id, episode_id, cut_id, job_stage,
                              provider, model_name, provider_task_id, source_draft_job_id,
                              prompt_hash, compiled_prompt, request_payload,
                              status, duration_sec, estimated_cost_usd
                            )
                            VALUES (
                              %s, %s, %s, %s::studio.job_stage,
                              %s, %s, %s, %s,
                              %s, %s, %s,
                              %s::studio.job_status, %s, %s
                            )
                            RETURNING id
                            """,
                            (
                                project_id, episode_id, job["cut_id"], job_stage,
                                provider, model_name, provider_task_id, job.get("source_draft_job_id"),
                                prompt_hash, compiled_prompt, Jsonb(request_payload),
                                status, duration_sec, est_usd,
                            ),
                        )
                        return str(cur.fetchone()["id"])
                except UniqueViolation as exc:
                    cur.execute(
                        """
                        SELECT id, provider_task_id
                        FROM studio.generation_jobs
                        WHERE project_id = %s
                          AND cut_id = %s
                          AND job_stage = %s::studio.job_stage
                          AND prompt_hash = %s
                          AND status IN ('queued', 'running')
                        LIMIT 1
                        """,
                        (project_id, job["cut_id"], job_stage, prompt_hash),
                    )
                    existing = cur.fetchone()
                    if existing and (
                        provider_task_id is None
                        or existing["provider_task_id"] == provider_task_id
                    ):
                        return str(existing["id"])
                    raise DuplicateActiveJobError(
                        f"Active {job_stage} job already exists for cut={job['cut_id']} prompt_hash={prompt_hash[:12]}"
                    ) from exc

    def record_job_completed(self, job_id: str, result: dict[str, Any]) -> None:
        with self.conn.transaction():
            with self.conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT
                      id, project_id, episode_id, cut_id, job_stage,
                      status, estimated_cost_usd, output_asset_id
                    FROM studio.generation_jobs
                    WHERE id = %s
                    FOR UPDATE
                    """,
                    (job_id,),
                )
                job = cur.fetchone()
                if not job:
                    raise LookupError(f"Generation job not found: {job_id!r}")

                if job["status"] == "succeeded":
                    return  # idempotent replay guard
                if job["status"] not in ("queued", "running"):
                    raise RuntimeError(
                        f"Cannot mark job {job_id} succeeded from terminal status {job['status']!r}"
                    )

                job_stage = job["job_stage"]
                project_id = str(job["project_id"])
                output_asset_id = result.get("output_asset_id") or (
                    str(job["output_asset_id"]) if job["output_asset_id"] else None
                )

                if output_asset_id is None and result.get("s3_key") and result.get("sha256_hex"):
                    is_image = job_stage in ("keyframe_start", "keyframe_end")
                    default_mime = "image/png" if is_image else "video/mp4"
                    output_asset_id = self._upsert_asset_tx(
                        cur,
                        project_id=project_id,
                        kind=STAGE_TO_ASSET_KIND[job_stage],
                        s3_key=str(result["s3_key"]),
                        sha256_hex=str(result["sha256_hex"]),
                        mime_type=str(result.get("mime_type") or default_mime),
                        width_px=result.get("width_px"),
                        height_px=result.get("height_px"),
                        duration_sec=result.get("duration_sec"),
                        fps=result.get("fps"),
                        loudness_lufs=result.get("loudness_lufs"),
                    )

                draft_id = result.get("draft_id")
                draft_expires_at = _parse_utc_dt(result.get("draft_expires_at"))
                if job_stage == "draft_480p" and draft_id is not None and draft_expires_at is None:
                    draft_expires_at = datetime.now(timezone.utc) + DRAFT_EXPIRY_TTL

                actual_raw = result.get("actual_cost_usd")
                actual_dec = _to_money(actual_raw) if actual_raw is not None else None

                cur.execute(
                    """
                    UPDATE studio.generation_jobs
                    SET status = 'succeeded',
                        provider_draft_id = COALESCE(%s, provider_draft_id),
                        draft_expires_at = COALESCE(%s, draft_expires_at),
                        output_asset_id = COALESCE(%s, output_asset_id),
                        actual_cost_usd = COALESCE(%s, actual_cost_usd),
                        error_message = NULL,
                        completed_at = now()
                    WHERE id = %s
                    """,
                    (draft_id, draft_expires_at, output_asset_id, actual_dec, job_id),
                )

                if actual_dec is not None:
                    delta = actual_dec - job["estimated_cost_usd"]
                    if delta != Decimal("0"):
                        cur.execute(
                            "SELECT id FROM studio.episodes WHERE id = %s FOR UPDATE",
                            (job["episode_id"],),
                        )
                        cur.execute(
                            """
                            UPDATE studio.episodes
                            SET spent_usd = GREATEST(0, spent_usd + %s)
                            WHERE id = %s
                            """,
                            (delta, job["episode_id"]),
                        )

                cut_asset_col = STAGE_TO_CUT_ASSET_COLUMN.get(job_stage)
                if cut_asset_col and output_asset_id is not None:
                    cur.execute(
                        sql.SQL(
                            """
                            UPDATE studio.cuts
                            SET {col} = %s, version = version + 1, updated_at = now()
                            WHERE id = %s
                            """
                        ).format(col=sql.Identifier(cut_asset_col)),
                        (output_asset_id, job["cut_id"]),
                    )
                elif job_stage in ("draft_480p", "fallback_4_0"):
                    cur.execute(
                        """
                        UPDATE studio.cuts
                        SET active_draft_job_id = %s, version = version + 1, updated_at = now()
                        WHERE id = %s
                        """,
                        (job_id, job["cut_id"]),
                    )

    def record_job_failed(
        self,
        job_id: str,
        error_message: str,
        *,
        terminal_status: str = "failed",
        refund_estimate: bool = True,
    ) -> None:
        if terminal_status not in ("failed", "canceled", "expired"):
            raise ValueError(f"Invalid terminal failure status: {terminal_status!r}")

        with self.conn.transaction():
            with self.conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT episode_id, status, estimated_cost_usd
                    FROM studio.generation_jobs
                    WHERE id = %s
                    FOR UPDATE
                    """,
                    (job_id,),
                )
                job = cur.fetchone()
                if not job:
                    raise LookupError(f"Generation job not found: {job_id!r}")
                if job["status"] not in ("queued", "running"):
                    return

                cur.execute(
                    """
                    UPDATE studio.generation_jobs
                    SET status = %s::studio.job_status,
                        actual_cost_usd = CASE WHEN %s THEN 0.0000 ELSE actual_cost_usd END,
                        error_message = %s,
                        completed_at = now()
                    WHERE id = %s
                    """,
                    (terminal_status, refund_estimate, error_message[:1000], job_id),
                )
                if refund_estimate and job["estimated_cost_usd"] > Decimal("0"):
                    cur.execute(
                        "SELECT id FROM studio.episodes WHERE id = %s FOR UPDATE",
                        (job["episode_id"],),
                    )
                    cur.execute(
                        """
                        UPDATE studio.episodes
                        SET spent_usd = GREATEST(0, spent_usd - %s)
                        WHERE id = %s
                        """,
                        (job["estimated_cost_usd"], job["episode_id"]),
                    )

    # ------------------------------------------------------------------
    # 5. Critic & Human Review Audit Log + Cut Status Transitions
    # ------------------------------------------------------------------
    def record_review(self, cut_id: str, review: dict[str, Any]) -> str:
        gate = str(review["gate"])
        reviewer_type = str(review["reviewer_type"])
        decision = str(review["decision"])
        if gate not in VALID_REVIEW_GATES:
            raise ValueError(f"Invalid review gate: {gate!r}")
        if reviewer_type not in VALID_REVIEWER_TYPES:
            raise ValueError(f"Invalid reviewer_type: {reviewer_type!r}")
        if decision not in VALID_REVIEW_DECISIONS:
            raise ValueError(f"Invalid review decision: {decision!r}")

        drift = _to_drift(review["drift_score"]) if review.get("drift_score") is not None else None
        findings = review.get("findings_json")
        if findings is None:
            findings = review.get("findings") or []

        with self.conn.transaction():
            with self.conn.cursor() as cur:
                cur.execute("SELECT project_id FROM studio.cuts WHERE id = %s", (cut_id,))
                row = cur.fetchone()
                if not row:
                    raise LookupError(f"Cut not found: {cut_id!r}")
                project_id = str(row[0])

                cur.execute(
                    """
                    INSERT INTO studio.cut_reviews (
                      project_id, cut_id, generation_job_id, gate,
                      reviewer_type, reviewer_id, decision,
                      drift_score, findings_json, patch_prompt_delta
                    )
                    VALUES (
                      %s, %s, %s, %s::studio.review_gate,
                      %s, %s, %s::studio.review_decision,
                      %s, %s, %s
                    )
                    RETURNING id
                    """,
                    (
                        project_id,
                        cut_id,
                        review.get("generation_job_id"),
                        gate,
                        reviewer_type,
                        str(review["reviewer_id"]),
                        decision,
                        drift,
                        Jsonb(findings),
                        str(review.get("patch_prompt_delta") or ""),
                    ),
                )
                return str(cur.fetchone()[0])

    def set_cut_status(self, cut_id: str, status: str, **updates: Any) -> None:
        if status not in VALID_CUT_STATUSES:
            raise ValueError(f"Invalid cut status: {status!r}")
        bad_cols = set(updates) - ALLOWED_CUT_UPDATE_COLUMNS
        if bad_cols:
            raise ValueError(f"Disallowed update column(s) for studio.cuts: {sorted(bad_cols)}")

        assignments: list[sql.Composable] = [
            sql.SQL("status = %s::studio.cut_status"),
            sql.SQL("version = version + 1"),
            sql.SQL("updated_at = now()"),
        ]
        params: list[Any] = [status]
        for col, val in updates.items():
            assignments.append(sql.SQL("{col} = %s").format(col=sql.Identifier(col)))
            params.append(val)
        params.append(cut_id)

        query = sql.SQL("UPDATE studio.cuts SET {sets} WHERE id = %s").format(
            sets=sql.SQL(", ").join(assignments)
        )
        with self.conn.transaction():
            with self.conn.cursor() as cur:
                cur.execute(query, params)
                if cur.rowcount != 1:
                    raise LookupError(f"Cut not found: {cut_id!r}")

    # ------------------------------------------------------------------
    # 6. Dispatcher / Watchdog Query Helpers
    # ------------------------------------------------------------------
    def list_cuts_by_status(self, statuses: list[str]) -> list[dict[str, Any]]:
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT * FROM studio.cuts WHERE status = ANY(%s) ORDER BY seq_order ASC",
                (statuses,),
            )
            return [dict(r) for r in cur.fetchall()]

    def list_expiring_drafts(self, within_hours: int = 48) -> list[dict[str, Any]]:
        cutoff = datetime.now(timezone.utc) + timedelta(hours=within_hours)
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT * FROM studio.generation_jobs
                WHERE job_stage = 'draft_480p'
                  AND status = 'succeeded'
                  AND draft_expires_at IS NOT NULL
                  AND draft_expires_at <= %s
                ORDER BY draft_expires_at ASC
                """,
                (cutoff,),
            )
            return [dict(r) for r in cur.fetchall()]
