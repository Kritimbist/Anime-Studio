from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any


class InMemoryStudioRepo:
    """In-memory StudioRepo + AssetRegistrar for deterministic 0-credit tests."""

    def __init__(self) -> None:
        self.projects: dict[str, dict[str, Any]] = {}
        self.episodes: dict[str, dict[str, Any]] = {}
        self.cuts: dict[str, dict[str, Any]] = {}
        self.assets: dict[str, dict[str, Any]] = {}
        self.jobs: dict[str, dict[str, Any]] = {}
        self.reviews: list[dict[str, Any]] = []

    def seed_episode(
        self,
        *,
        project_id: str,
        project_slug: str,
        episode_id: str,
        episode_slug: str,
        bible: dict[str, Any],
        budget_cap_usd: float = 75.0,
        spent_usd: float = 0.0,
    ) -> None:
        self.projects[project_slug] = {"id": project_id, "slug": project_slug}
        self.episodes[episode_id] = {
            "id": episode_id,
            "project_id": project_id,
            "project_slug": project_slug,
            "slug": episode_slug,
            "bible": bible,
            "budget_cap_usd": budget_cap_usd,
            "spent_usd": spent_usd,
        }

    def seed_cut(
        self,
        *,
        cut_id: str,
        project_id: str,
        project_slug: str,
        episode_id: str,
        episode_slug: str,
        shot_spec: dict[str, Any],
        active_model: str = "kling_4_5_preview",
        prev_cut_id: str | None = None,
        status: str = "pending",
        keyframe_attempts: int = 0,
        max_keyframe_attempts: int = 3,
        draft_attempts: int = 0,
        max_draft_attempts: int = 3,
    ) -> str:
        cut_code_key = f"{shot_spec['scene_code']}-{shot_spec['cut_code']}"
        thread_id = f"{project_slug}:{episode_slug}:{cut_code_key}"
        self.cuts[cut_id] = {
            "id": cut_id,
            "project_id": project_id,
            "project_slug": project_slug,
            "episode_id": episode_id,
            "episode_slug": episode_slug,
            "cut_code_key": cut_code_key,
            "langgraph_thread_id": thread_id,
            "shot_spec": shot_spec,
            "active_model": active_model,
            "prev_cut_id": prev_cut_id,
            "status": status,
            "keyframe_attempts": keyframe_attempts,
            "max_keyframe_attempts": max_keyframe_attempts,
            "draft_attempts": draft_attempts,
            "max_draft_attempts": max_draft_attempts,
            "active_draft_job_id": None,
            "composited_asset_id": None,
            "extracted_last_frame": None,
            "extracted_last_frame_s3": None,
        }
        return thread_id

    def load_cut_bundle(self, project_slug: str, cut_id: str) -> dict[str, Any]:
        cut = self.cuts[cut_id]
        if cut["project_slug"] != project_slug:
            raise KeyError(f"Cut {cut_id} does not belong to project {project_slug}")
        ep = self.episodes[cut["episode_id"]]
        prev_last_s3 = None
        if cut.get("prev_cut_id") and cut["prev_cut_id"] in self.cuts:
            prev_cut = self.cuts[cut["prev_cut_id"]]
            prev_last_s3 = prev_cut.get("extracted_last_frame_s3")
            if prev_last_s3 is None and prev_cut.get("extracted_last_frame") in self.assets:
                prev_last_s3 = self.assets[prev_cut["extracted_last_frame"]]["s3_key"]
        return {
            "project_id": cut["project_id"],
            "project_slug": cut["project_slug"],
            "episode_id": cut["episode_id"],
            "episode_slug": cut["episode_slug"],
            "cut_code_key": cut["cut_code_key"],
            "langgraph_thread_id": cut["langgraph_thread_id"],
            "shot_spec": cut["shot_spec"],
            "bible": ep["bible"],
            "prev_last_frame_s3": prev_last_s3,
            "active_model": cut["active_model"],
            "keyframe_attempts": cut["keyframe_attempts"],
            "max_keyframe_attempts": cut["max_keyframe_attempts"],
            "draft_attempts": cut["draft_attempts"],
            "max_draft_attempts": cut["max_draft_attempts"],
        }

    def reserve_budget(self, episode_id: str, est_usd: float) -> bool:
        ep = self.episodes[episode_id]
        if ep["spent_usd"] + est_usd > ep["budget_cap_usd"]:
            return False
        ep["spent_usd"] = round(ep["spent_usd"] + est_usd, 4)
        return True

    def record_job_submitted(self, job: dict[str, Any]) -> str:
        job_id = str(uuid.uuid4())
        self.jobs[job_id] = {
            "id": job_id,
            **job,
            "status": "running",
            "submitted_at": datetime.now(timezone.utc).isoformat(),
        }
        return job_id

    def record_job_completed(self, job_id: str, result: dict[str, Any]) -> None:
        job = self.jobs[job_id]
        job.update(result)
        job["status"] = "succeeded"
        job["completed_at"] = datetime.now(timezone.utc).isoformat()

    def record_review(self, cut_id: str, review: dict[str, Any]) -> None:
        self.reviews.append({"cut_id": cut_id, **review, "created_at": datetime.now(timezone.utc).isoformat()})

    def set_cut_status(self, cut_id: str, status: str, **updates: Any) -> None:
        cut = self.cuts[cut_id]
        cut["status"] = status
        cut.update(updates)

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
        asset_id = str(uuid.uuid4())
        self.assets[asset_id] = {
            "id": asset_id,
            "project_id": project_id,
            "kind": kind,
            "s3_key": s3_key,
            "sha256_hex": sha256_hex,
            "mime_type": mime_type,
            "width_px": width_px,
            "height_px": height_px,
            "duration_sec": duration_sec,
            "fps": fps,
            "loudness_lufs": loudness_lufs,
        }
        return asset_id

    def list_cuts_by_status(self, statuses: list[str]) -> list[dict[str, Any]]:
        allowed = set(statuses)
        return [dict(c) for c in self.cuts.values() if c["status"] in allowed]

    def list_expiring_drafts(self, within_hours: int = 48) -> list[dict[str, Any]]:
        cutoff = datetime.now(timezone.utc) + timedelta(hours=within_hours)
        expiring: list[dict[str, Any]] = []
        for job in self.jobs.values():
            if job.get("job_stage") != "draft_480p" or job.get("status") != "succeeded":
                continue
            exp_iso = job.get("draft_expires_at")
            if not exp_iso:
                continue
            if datetime.fromisoformat(exp_iso) <= cutoff:
                expiring.append(dict(job))
        return expiring

