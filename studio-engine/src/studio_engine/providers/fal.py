from __future__ import annotations

import os
import time
from typing import Any

import httpx

from studio_engine.schemas.ekonte import Kling45PromptBlocks, compile_kling_4_5_prompt


class FalVideoProvider:
    """fal.ai REST adapter wrapping Kling Image 4.0, Kling 4.5 Preview, and Kling 4.0 fallback."""

    QUEUE_BASE = "https://queue.fal.run"

    def __init__(
        self,
        api_key: str | None = None,
        *,
        image_endpoint: str = "fal-ai/kling-image/v4/edit",
        draft_45_endpoint: str = "fal-ai/kling-video/v4.5/preview/image-to-video",
        final_45_endpoint: str = "fal-ai/kling-video/v4.5/preview/draft-to-final",
        fallback_40_endpoint: str = "fal-ai/kling-video/v4/omni-ref",
        timeout_sec: float = 60.0,
    ) -> None:
        self.api_key = api_key or os.getenv("FAL_KEY")
        if not self.api_key:
            raise ValueError("FAL_KEY is required to initialize FalVideoProvider")
        self.image_endpoint = image_endpoint
        self.draft_45_endpoint = draft_45_endpoint
        self.final_45_endpoint = final_45_endpoint
        self.fallback_40_endpoint = fallback_40_endpoint
        self.timeout_sec = timeout_sec
        self._endpoint_by_task: dict[str, str] = {}

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Key {self.api_key}",
            "Content-Type": "application/json",
        }

    def _submit(self, endpoint: str, payload: dict[str, Any]) -> str:
        url = f"{self.QUEUE_BASE}/{endpoint.lstrip('/')}"
        with httpx.Client(timeout=self.timeout_sec) as client:
            resp = client.post(url, headers=self._headers(), json=payload)
            resp.raise_for_status()
            data = resp.json()
        task_id = data.get("request_id") or data.get("task_id")
        if not task_id:
            raise RuntimeError(f"fal submit response missing request_id: {data}")
        self._endpoint_by_task[task_id] = endpoint
        return str(task_id)

    def generate_keyframes(self, spec: dict[str, Any], refs: dict[str, Any], delta: str) -> dict[str, Any]:
        kf = spec["keyframes"]
        ref_cfg = spec["references"]
        inherit_start = refs.get("inherit_start_s3")
        start_prompt = kf["start_prompt"] + (f"\n{delta}" if delta else "")

        start_s3 = inherit_start
        if not start_s3:
            start_task = self._submit(
                self.image_endpoint,
                {
                    "prompt": start_prompt,
                    "aspect_ratio": kf.get("aspect_ratio", "16:9"),
                    "resolution": kf.get("resolution", "2K"),
                    "style_plate": ref_cfg.get("style_plate_key"),
                },
            )
            start_res = self.poll_until_done(start_task, interval_sec=10)
            start_s3 = start_res["s3_key"]

        end_s3 = None
        if spec.get("routing", {}).get("use_end_frame") and kf.get("end_prompt"):
            end_prompt = kf["end_prompt"] + (f"\n{delta}" if delta else "")
            end_task = self._submit(
                self.image_endpoint,
                {
                    "prompt": end_prompt,
                    "aspect_ratio": kf.get("aspect_ratio", "16:9"),
                    "resolution": kf.get("resolution", "2K"),
                    "style_plate": ref_cfg.get("style_plate_key"),
                    "start_frame": start_s3,
                },
            )
            end_res = self.poll_until_done(end_task, interval_sec=10)
            end_s3 = end_res["s3_key"]

        return {"start_s3_key": start_s3, "end_s3_key": end_s3}

    def submit_draft_480p(
        self, model: str, spec: dict[str, Any], frames: dict[str, Any], delta: str
    ) -> dict[str, Any]:
        blocks = Kling45PromptBlocks.model_validate(spec["kling_4_5_prompt_blocks"])
        prompt = compile_kling_4_5_prompt(blocks, prompt_delta=delta)
        payload: dict[str, Any] = {
            "prompt": prompt,
            "duration": str(spec["duration_sec"]),
            "resolution": "480p",
            "image_url": frames["start"],
        }
        if frames.get("end"):
            payload["tail_image_url"] = frames["end"]

        endpoint = self.fallback_40_endpoint if model == "kling_4_0" else self.draft_45_endpoint
        return {"task_id": self._submit(endpoint, payload)}

    def submit_final_1080p(
        self,
        model: str,
        draft_handle: str | None,
        spec: dict[str, Any],
        frames: dict[str, Any],
        delta: str,
    ) -> dict[str, Any]:
        if model == "kling_4_5_preview":
            if not draft_handle:
                raise ValueError("Kling 4.5 Preview final upgrade requires provider_draft_id")
            return {"task_id": self._submit(self.final_45_endpoint, {"draft_id": draft_handle})}

        blocks = Kling45PromptBlocks.model_validate(spec["kling_4_5_prompt_blocks"])
        prompt = compile_kling_4_5_prompt(blocks, prompt_delta=delta)
        payload: dict[str, Any] = {
            "prompt": prompt,
            "duration": str(spec["duration_sec"]),
            "resolution": "1080p",
            "image_url": frames["start"],
        }
        if frames.get("end"):
            payload["tail_image_url"] = frames["end"]
        return {"task_id": self._submit(self.fallback_40_endpoint, payload)}

    def poll_until_done(self, provider_task_id: str, interval_sec: int = 15) -> dict[str, Any]:
        endpoint = self._endpoint_by_task.get(provider_task_id, self.draft_45_endpoint)
        status_url = f"{self.QUEUE_BASE}/{endpoint.lstrip('/')}/requests/{provider_task_id}/status"
        result_url = f"{self.QUEUE_BASE}/{endpoint.lstrip('/')}/requests/{provider_task_id}"

        with httpx.Client(timeout=self.timeout_sec) as client:
            while True:
                s_resp = client.get(status_url, headers=self._headers())
                s_resp.raise_for_status()
                status = (s_resp.json().get("status") or "").upper()
                if status == "COMPLETED":
                    r_resp = client.get(result_url, headers=self._headers())
                    r_resp.raise_for_status()
                    data = r_resp.json()
                    media = data.get("video") or (data.get("images") or [{}])[0]
                    return {
                        "task_id": provider_task_id,
                        "draft_id": data.get("draft_id"),
                        "s3_key": media.get("url") or data.get("url"),
                        "actual_cost_usd": data.get("cost_usd"),
                    }
                if status in {"FAILED", "CANCELLED"}:
                    raise RuntimeError(f"fal task {provider_task_id} ended with status={status}")
                time.sleep(interval_sec)

