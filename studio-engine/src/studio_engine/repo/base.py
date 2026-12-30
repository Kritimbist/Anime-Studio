from __future__ import annotations

from typing import Any, Protocol


class AssetRegistrar(Protocol):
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
    ) -> str: ...


class StudioRepo(Protocol):
    def load_cut_bundle(self, project_slug: str, cut_id: str) -> dict[str, Any]: ...
    def reserve_budget(self, episode_id: str, est_usd: float) -> bool: ...
    def record_job_submitted(self, job: dict[str, Any]) -> str: ...
    def record_job_completed(self, job_id: str, result: dict[str, Any]) -> None: ...
    def record_review(self, cut_id: str, review: dict[str, Any]) -> None: ...
    def set_cut_status(self, cut_id: str, status: str, **updates: Any) -> None: ...
    def list_cuts_by_status(self, statuses: list[str]) -> list[dict[str, Any]]: ...
    def list_expiring_drafts(self, within_hours: int = 48) -> list[dict[str, Any]]: ...

