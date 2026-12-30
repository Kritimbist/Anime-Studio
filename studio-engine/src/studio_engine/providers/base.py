from __future__ import annotations

from typing import Any, Protocol


class VideoProvider(Protocol):
    def generate_keyframes(self, spec: dict[str, Any], refs: dict[str, Any], delta: str) -> dict[str, Any]: ...
    def submit_draft_480p(
        self, model: str, spec: dict[str, Any], frames: dict[str, Any], delta: str
    ) -> dict[str, Any]: ...
    def submit_final_1080p(
        self,
        model: str,
        draft_handle: str | None,
        spec: dict[str, Any],
        frames: dict[str, Any],
        delta: str,
    ) -> dict[str, Any]: ...
    def poll_until_done(self, provider_task_id: str, interval_sec: int = 15) -> dict[str, Any]: ...

