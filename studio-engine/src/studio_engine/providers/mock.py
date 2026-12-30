from __future__ import annotations

import uuid
from typing import Any


class MockVideoProvider:
    """0-credit deterministic VideoProvider for graph, interrupt, and integration tests."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._tasks: dict[str, dict[str, Any]] = {}

    def generate_keyframes(self, spec: dict[str, Any], refs: dict[str, Any], delta: str) -> dict[str, Any]:
        ck = f"{spec['scene_code']}-{spec['cut_code']}"
        self.calls.append({"op": "generate_keyframes", "cut_key": ck, "delta": delta})
        start_key = refs.get("inherit_start_s3") or f"mock/keyframes/{ck}_start_{uuid.uuid4().hex[:6]}.png"
        end_key = (
            f"mock/keyframes/{ck}_end_{uuid.uuid4().hex[:6]}.png"
            if spec.get("routing", {}).get("use_end_frame", True)
            else None
        )
        return {"start_s3_key": start_key, "end_s3_key": end_key}

    def submit_draft_480p(
        self, model: str, spec: dict[str, Any], frames: dict[str, Any], delta: str
    ) -> dict[str, Any]:
        ck = f"{spec['scene_code']}-{spec['cut_code']}"
        task_id = f"mock_draft_task_{uuid.uuid4().hex[:8]}"
        draft_id = f"mock_draft_{uuid.uuid4().hex[:8]}" if model == "kling_4_5_preview" else None
        self.calls.append({"op": "submit_draft_480p", "cut_key": ck, "model": model, "task_id": task_id, "delta": delta})
        self._tasks[task_id] = {
            "task_id": task_id,
            "draft_id": draft_id,
            "s3_key": f"mock/drafts/{ck}_{model}_{task_id}.mp4",
            "actual_cost_usd": round(float(spec["duration_sec"]) * 0.055, 4),
        }
        return {"task_id": task_id}

    def submit_final_1080p(
        self,
        model: str,
        draft_handle: str | None,
        spec: dict[str, Any],
        frames: dict[str, Any],
        delta: str,
    ) -> dict[str, Any]:
        ck = f"{spec['scene_code']}-{spec['cut_code']}"
        task_id = f"mock_final_task_{uuid.uuid4().hex[:8]}"
        self.calls.append(
            {
                "op": "submit_final_1080p",
                "cut_key": ck,
                "model": model,
                "draft_handle": draft_handle,
                "task_id": task_id,
                "delta": delta,
            }
        )
        self._tasks[task_id] = {
            "task_id": task_id,
            "s3_key": f"mock/finals/{ck}_{model}_{task_id}.mp4",
            "actual_cost_usd": round(float(spec["duration_sec"]) * 0.21, 4),
        }
        return {"task_id": task_id}

    def poll_until_done(self, provider_task_id: str, interval_sec: int = 15) -> dict[str, Any]:
        _ = interval_sec
        return dict(self._tasks[provider_task_id])

