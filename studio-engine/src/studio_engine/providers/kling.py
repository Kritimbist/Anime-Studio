from __future__ import annotations

import base64
import hashlib
import logging
import os
import random
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Protocol

import httpx
from psycopg.rows import dict_row

logger = logging.getLogger(__name__)

# Conservative upper-bound rates reflecting mid-Dec 2026 published preview ranges.
# Override via environment/config once your gateway billing tier is confirmed.
DEFAULT_COST_PER_SEC_USD: dict[tuple[str, str], float] = {
    ("kling_4_5_preview", "draft_480p"): 0.066,
    ("kling_4_5_preview", "final_1080p"): 0.246,
    ("kling_4_0", "draft_480p"): 0.140,   # placeholder estimate for 720p draft pass
    ("kling_4_0", "final_1080p"): 0.246,  # placeholder estimate for 1080p pass
    ("kling_image_4_0", "keyframe"): 0.040,  # flat estimate per still if unmetered
}

DRAFT_EXPIRY_TTL = timedelta(days=14)
DRAFT_EXPIRY_SAFETY_BUFFER = timedelta(hours=6)
MAX_IMAGE_4_0_REFS = 10
MAX_KLING_4_0_REFS = 15
THIRD_PARTY_PROMPT_CHAR_CAP = 10_000


# ---------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------
class ProviderError(RuntimeError):
    """Base error for Kling adapter failures."""


class ProviderConfigError(ProviderError):
    """Raised when required endpoints or credentials are missing."""


class PromptTooLongError(ProviderError):
    """Raised before submission when a compiled prompt exceeds wrapper caps."""


class ReferenceLimitError(ProviderError):
    """Raised when a cut exceeds Image 4.0 (10) or Kling 4.0 (15) ref slots."""


class DraftExpiredError(ProviderError):
    """Raised when a Kling 4.5 draft_id is missing, expired, or inside safety buffer."""


class ProviderTerminalError(ProviderError):
    """Non-retryable gateway or task error (4xx, failed, canceled, expired)."""


class PollTimeoutError(ProviderError):
    """Raised when polling exceeds max_poll_seconds without terminal status."""


# ---------------------------------------------------------------------
# Task Handle & Configuration
# ---------------------------------------------------------------------
@dataclass(frozen=True)
class TaskHandle:
    backend: str
    model: str
    stage: str
    project_slug: str
    episode_slug: str
    cut_key: str
    remote_id: str

    def encode(self) -> str:
        for val in (self.backend, self.model, self.stage, self.project_slug, self.episode_slug, self.cut_key):
            if "|" in val:
                raise ValueError(f"TaskHandle metadata segment cannot contain '|': {val!r}")
        return "|".join([
            self.backend,
            self.model,
            self.stage,
            self.project_slug,
            self.episode_slug,
            self.cut_key,
            self.remote_id,
        ])

    @classmethod
    def decode(cls, raw: str) -> TaskHandle:
        parts = raw.split("|", maxsplit=6)
        if len(parts) != 7 or not all(parts):
            raise ProviderError(f"Invalid composite provider_task_id: {raw!r}")
        return cls(*parts)


@dataclass(frozen=True)
class ProviderConfig:
    backend: str = "fal"                      # 'fal' | 'runware' | 'siray' | 'apimart' | 'comfyui' | 'mock'
    base_url: str = ""
    api_key: str = ""
    auth_scheme: str = "Key"                  # 'Key' (common on fal) or 'Bearer'
    image_4_0_submit_path: str = ""           # set from gateway docs in .env
    video_4_5_draft_submit_path: str = ""     # set from gateway docs in .env
    video_4_5_final_submit_path: str = ""     # set from gateway docs in .env
    video_4_0_submit_path: str = ""           # set from gateway docs in .env
    status_path_template: str = ""            # e.g., '/requests/{remote_id}/status'
    result_path_template: str = ""            # e.g., '/requests/{remote_id}'
    presign_ttl_sec: int = 3600
    request_timeout_sec: float = 45.0
    max_http_retries: int = 4
    max_poll_seconds: int = 1200              # 20 min ceiling (45s 1080p takes ~9 min+)
    prompt_char_cap: int = THIRD_PARTY_PROMPT_CHAR_CAP
    draft_ttl_days: int = 14
    cost_overrides: dict[tuple[str, str], float] = field(default_factory=dict)
    webhook_url: str = ""                     # final HTTPS URL (no 3xx redirects or private IPs)
    queue_priority: str = ""                  # optional 'normal' | 'low' (X-Fal-Queue-Priority)

    @classmethod
    def from_env(cls) -> ProviderConfig:
        return cls(
            backend=os.getenv("PROVIDER_BACKEND", "mock"),
            base_url=os.getenv("KLING_BASE_URL", "").rstrip("/"),
            api_key=os.getenv("KLING_API_KEY", ""),
            auth_scheme=os.getenv("KLING_AUTH_SCHEME", "Key"),
            image_4_0_submit_path=os.getenv("KLING_IMAGE_4_0_SUBMIT_PATH", ""),
            video_4_5_draft_submit_path=os.getenv("KLING_4_5_DRAFT_SUBMIT_PATH", ""),
            video_4_5_final_submit_path=os.getenv("KLING_4_5_FINAL_SUBMIT_PATH", ""),
            video_4_0_submit_path=os.getenv("KLING_4_0_SUBMIT_PATH", ""),
            status_path_template=os.getenv("KLING_STATUS_PATH_TEMPLATE", ""),
            result_path_template=os.getenv("KLING_RESULT_PATH_TEMPLATE", ""),
            presign_ttl_sec=int(os.getenv("S3_PRESIGN_TTL_SEC", "3600")),
            max_poll_seconds=int(os.getenv("KLING_MAX_POLL_SECONDS", "1200")),
            prompt_char_cap=int(os.getenv("KLING_PROMPT_CHAR_CAP", str(THIRD_PARTY_PROMPT_CHAR_CAP))),
            webhook_url=os.getenv("FAL_WEBHOOK_URL", "").strip(),
            queue_priority=os.getenv("FAL_QUEUE_PRIORITY", "").strip(),
        )


class PresignStoreProtocol(Protocol):
    def presign_get_url(self, s3_key: str, expires_in: int = 3600) -> str: ...
    def upload_bytes(self, data: bytes, s3_key: str, content_type: str) -> str: ...
    def upload_file(self, src: Path, s3_key: str, content_type: str) -> str: ...


# ---------------------------------------------------------------------
# Prompt Compilers & Reference Collectors
# ---------------------------------------------------------------------
def _slug_context(spec: dict[str, Any], refs: dict[str, Any] | None = None) -> tuple[str, str, str]:
    project_slug = spec.get("project_slug") or (refs or {}).get("project_slug")
    if not project_slug:
        style_key = spec.get("references", {}).get("style_plate_key", "")
        parts = style_key.split("/")
        project_slug = parts[1] if len(parts) > 2 and parts[0] == "projects" else "default_project"
    episode_slug = spec.get("episode_slug") or (refs or {}).get("episode_slug") or "ep00"
    cut_key = f"{spec.get('scene_code', 'S00')}-{spec.get('cut_code', 'C000')}"
    return project_slug, episode_slug, cut_key


def _prompt_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _enforce_anchor_phrases(spec: dict[str, Any], subject_block: str) -> str:
    missing: list[str] = []
    lower_block = subject_block.lower()
    for group in ("characters", "props"):
        for item in spec.get("references", {}).get(group, []):
            for phrase in item.get("anchor_phrases", []):
                if phrase.lower() not in lower_block:
                    missing.append(phrase)
    if missing:
        return f"{subject_block} Required anchors: {', '.join(missing)}."
    return subject_block


def compile_kling_4_5_prompt(spec: dict[str, Any], delta: str = "", *, char_cap: int = THIRD_PARTY_PROMPT_CHAR_CAP) -> str:
    b = spec["kling_4_5_prompt_blocks"]
    subject_block = _enforce_anchor_phrases(spec, b["subject_and_prop_anchors"])
    sections = [
        f"[1. Hand-Drawn Medium & Visual Rules]\n{b['medium_and_visual_rules']}",
        f"[2. Subject & Prop Anchors]\n{subject_block}",
        f"[3. Start-to-End Motion & Camera]\n{b['start_to_end_motion_and_camera']}",
        f"[4. Cut Timing / Shot Order]\n{b['cut_timing_and_shot_order']}",
        f"[5. Speaker-Tagged Dialogue, Music Dip & Foley]\n{b['audio_dialogue_music_foley']}",
    ]
    if delta.strip():
        sections.append(f"[Patch Correction]\n{delta.strip()}")
    compiled = "\n\n".join(sections)
    if len(compiled) > char_cap:
        raise PromptTooLongError(
            f"Compiled Kling 4.5 prompt ({len(compiled)} chars) exceeds configured cap ({char_cap})."
        )
    return compiled


def compile_kling_4_0_prompt(spec: dict[str, Any], delta: str = "", *, char_cap: int = THIRD_PARTY_PROMPT_CHAR_CAP) -> str:
    b = spec["kling_4_5_prompt_blocks"]
    subject_block = _enforce_anchor_phrases(spec, b["subject_and_prop_anchors"])
    parts = [
        f"Style: {b['medium_and_visual_rules']}",
        f"Subjects and props: {subject_block}",
        f"Motion and camera: {b['start_to_end_motion_and_camera']}",
        f"Shot timing: {b['cut_timing_and_shot_order']}",
        f"Audio cues: {b['audio_dialogue_music_foley']}",
    ]
    if delta.strip():
        parts.append(f"Corrections: {delta.strip()}")
    compiled = "\n".join(parts)
    if len(compiled) > char_cap:
        raise PromptTooLongError(
            f"Compiled Kling 4.0 prompt ({len(compiled)} chars) exceeds configured cap ({char_cap})."
        )
    return compiled


def should_route_to_kling_4_0(spec: dict[str, Any]) -> bool:
    """Heuristic helper for pre-routing cuts beyond Kling 4.5 keyframes-only scope."""
    routing = spec.get("routing", {})
    if routing.get("primary_model") == "kling_4_0":
        return True
    char_count = len(spec.get("references", {}).get("characters", []))
    duration = float(spec.get("duration_sec", 0))
    # Cuts over 30s stay on 4.5 (4.0 ceiling is 30s); 3+ distinct characters suggest multimodal refs.
    return duration <= 30 and char_count >= 3


def _collect_reference_keys(
    spec: dict[str, Any],
    refs: dict[str, Any],
    *,
    max_refs: int,
) -> list[dict[str, str]]:
    """
    Orders @ reference slots starting with @1 = locked style plate, followed by
    character turnarounds/props/bg plates from refs['bible']['entity_assets'].
    """
    entries: list[dict[str, str]] = []
    ref_cfg = spec.get("references", {})
    style_key = ref_cfg.get("style_plate_key") or refs.get("bible", {}).get("style_plate_s3_key")
    if style_key:
        entries.append({"slot": "@1", "code": "STYLE_PLATE", "s3_key": style_key})

    entity_assets: dict[str, list[str]] = refs.get("bible", {}).get("entity_assets", {})
    for group in ("characters", "props"):
        for item in ref_cfg.get(group, []):
            code = item["entity_code"]
            slot = item.get("slot", f"@{len(entries) + 1}")
            for asset_key in entity_assets.get(code, [])[:1]:
                entries.append({"slot": slot, "code": code, "s3_key": asset_key})

    bg_code = ref_cfg.get("bg_plate_code")
    if bg_code and bg_code in entity_assets:
        for asset_key in entity_assets[bg_code][:1]:
            entries.append({"slot": f"@{bg_code}", "code": bg_code, "s3_key": asset_key})

    if len(entries) > max_refs:
        raise ReferenceLimitError(
            f"Cut requires {len(entries)} reference images, exceeding model limit of {max_refs}."
        )
    return entries


# ---------------------------------------------------------------------
# Transport Layer (HTTP Gateway vs. Deterministic Local Mock)
# ---------------------------------------------------------------------
class QueueTransport(Protocol):
    def submit(self, endpoint_path: str, payload: dict[str, Any], idempotency_key: str) -> dict[str, Any]: ...
    def fetch_status(self, model: str, stage: str, remote_id: str) -> dict[str, Any]: ...


def _default_status_mapper(data: dict[str, Any]) -> dict[str, Any]:
    raw_state = str(data.get("status", "")).lower()
    state_map = {
        "in_queue": "queued", "queued": "queued", "pending": "queued",
        "in_progress": "running", "running": "running", "processing": "running",
        "completed": "succeeded", "succeeded": "succeeded", "success": "succeeded",
        "failed": "failed", "error": "failed",
        "canceled": "canceled", "cancelled": "canceled",
        "expired": "expired",
    }
    state = state_map.get(raw_state, "running")
    output_url = (
        data.get("output_url")
        or (data.get("video") or {}).get("url")
        or ((data.get("images") or [{}])[0] if isinstance(data.get("images"), list) else {}).get("url")
    )
    return {
        "state": state,
        "output_url": output_url,
        "draft_id": data.get("draft_id") or (data.get("video") or {}).get("draft_id"),
        "draft_expires_at": data.get("draft_expires_at"),
        "actual_cost_usd": data.get("cost_usd"),
        "error": data.get("error"),
        "raw": data,
    }


class HttpQueueTransport:
    """Generic async-queue REST client with backoff for transient 429/5xx errors."""

    def __init__(
        self,
        cfg: ProviderConfig,
        status_mapper: Callable[[dict[str, Any]], dict[str, Any]] = _default_status_mapper,
    ) -> None:
        if not cfg.base_url or not cfg.api_key:
            raise ProviderConfigError("KLING_BASE_URL and KLING_API_KEY must be set for HTTP mode.")
        self.cfg = cfg
        self._status_mapper = status_mapper
        self._client = httpx.Client(
            base_url=cfg.base_url,
            headers={
                "Authorization": f"{cfg.auth_scheme} {cfg.api_key}",
                "Content-Type": "application/json",
            },
            timeout=cfg.request_timeout_sec,
        )

    def _request_with_backoff(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(self.cfg.max_http_retries + 1):
            try:
                resp = self._client.request(method, path, **kwargs)
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(
                        f"Retryable status {resp.status_code}", request=resp.request, response=resp
                    )
                if 400 <= resp.status_code < 500:
                    raise ProviderTerminalError(
                        f"Non-retryable HTTP {resp.status_code} on {path}: {resp.text[:500]}"
                    )
                return resp.json()
            except (httpx.TimeoutException, httpx.NetworkError, httpx.HTTPStatusError) as exc:
                last_exc = exc
                if attempt >= self.cfg.max_http_retries:
                    break
                sleep_s = min(30.0, (2 ** attempt) + random.uniform(0.0, 0.75))
                logger.warning("Transient HTTP error (%s) on %s; retrying in %.2fs", exc, path, sleep_s)
                time.sleep(sleep_s)
        raise ProviderError(f"HTTP {method} {path} failed after retries: {last_exc}") from last_exc

    def submit(self, endpoint_path: str, payload: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        if not endpoint_path:
            raise ProviderConfigError("Submit endpoint path is empty; configure KLING_*_SUBMIT_PATH.")
        headers = {"Idempotency-Key": idempotency_key}
        params: dict[str, str] = {}
        if self.cfg.backend == "fal":
            if self.cfg.webhook_url:
                params["fal_webhook"] = self.cfg.webhook_url
            if self.cfg.queue_priority in ("normal", "low"):
                headers["X-Fal-Queue-Priority"] = self.cfg.queue_priority

        data = self._request_with_backoff(
            "POST",
            endpoint_path,
            json=payload,
            headers=headers,
            params=params or None,
        )
        remote_id = data.get("request_id") or data.get("task_id") or data.get("id")
        if not remote_id:
            raise ProviderError(f"Gateway submit response missing request_id/task_id: {data}")
        return {"remote_id": str(remote_id), "status": "queued", "raw": data}

    def fetch_status(self, model: str, stage: str, remote_id: str) -> dict[str, Any]:
        if not self.cfg.status_path_template:
            raise ProviderConfigError("KLING_STATUS_PATH_TEMPLATE is not configured.")
        status_path = self.cfg.status_path_template.format(
            model=model, stage=stage, remote_id=remote_id
        )
        status_data = self._request_with_backoff("GET", status_path)
        mapped = self._status_mapper(status_data)
        if mapped["state"] == "succeeded" and not mapped.get("output_url") and self.cfg.result_path_template:
            result_path = self.cfg.result_path_template.format(
                model=model, stage=stage, remote_id=remote_id
            )
            mapped = self._status_mapper(self._request_with_backoff("GET", result_path))
        return mapped


# 1x1 valid PNG bytes for zero-cost local smoke testing in mock mode
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class MockKlingTransport:
    """In-memory mock transport for local Docker Compose smoke testing without spending credits."""

    def __init__(self, polls_before_done: int = 1) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._polls_before_done = polls_before_done

    def submit(self, endpoint_path: str, payload: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        remote_id = f"mock_{hashlib.sha256(idempotency_key.encode()).hexdigest()[:12]}"
        self._jobs.setdefault(
            remote_id,
            {"endpoint": endpoint_path, "payload": payload, "polls": 0},
        )
        logger.info("[MOCK] Submitted %s -> %s", endpoint_path, remote_id)
        return {"remote_id": remote_id, "status": "queued", "raw": {"mock": True}}

    def fetch_status(self, model: str, stage: str, remote_id: str) -> dict[str, Any]:
        job = self._jobs.get(remote_id, {"polls": self._polls_before_done})
        job["polls"] += 1
        self._jobs[remote_id] = job
        if job["polls"] < self._polls_before_done:
            return {"state": "running", "output_url": None, "draft_id": None}
        expires = (datetime.now(timezone.utc) + DRAFT_EXPIRY_TTL).isoformat()
        is_image = "image" in model
        return {
            "state": "succeeded",
            "output_url": f"mock://{'image.png' if is_image else 'video.mp4'}",
            "draft_id": f"draft_{remote_id}" if stage == "draft_480p" else None,
            "draft_expires_at": expires if stage == "draft_480p" else None,
            "actual_cost_usd": 0.0,
            "error": None,
        }


# ---------------------------------------------------------------------
# Unified VideoProvider Implementation (Matches studio_graph.VideoProvider)
# ---------------------------------------------------------------------
class KlingVideoProvider:
    def __init__(
        self,
        *,
        cfg: ProviderConfig,
        store: PresignStoreProtocol,
        transport: QueueTransport | None = None,
        draft_expiry_lookup: Callable[[str], datetime | None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.store = store
        self.draft_expiry_lookup = draft_expiry_lookup
        self.transport: QueueTransport = transport or (
            MockKlingTransport() if cfg.backend == "mock" else HttpQueueTransport(cfg)
        )

    def estimate_cost_usd(self, model: str, stage: str, duration_sec: float = 0.0) -> float:
        rate = self.cfg.cost_overrides.get(
            (model, stage),
            DEFAULT_COST_PER_SEC_USD.get((model, stage), 0.25),
        )
        if stage == "keyframe":
            return round(rate, 4)
        return round(rate * duration_sec, 4)

    def _stream_media_to_s3(
        self,
        output_url: str,
        *,
        handle: TaskHandle,
        is_image: bool,
    ) -> tuple[str, str, str]:
        """Streams remote media to disk in 1 MiB chunks, hashes on the fly, and uploads to S3/MinIO."""
        default_ctype = "image/png" if is_image else "video/mp4"
        ext = "png" if is_image else "mp4"
        folder = "keyframes" if is_image else handle.stage

        if output_url.startswith("mock://"):
            blob = _TINY_PNG if is_image else b"MOCK_MP4_PLACEHOLDER"
            digest = hashlib.sha256(blob).hexdigest()
            s3_key = (
                f"projects/{handle.project_slug}/episodes/{handle.episode_slug}/"
                f"{folder}/{handle.cut_key}_{handle.stage}_{digest[:12]}.{ext}"
            )
            self.store.upload_bytes(blob, s3_key, default_ctype)
            return s3_key, digest, default_ctype

        timeout = httpx.Timeout(connect=30.0, read=180.0, write=30.0, pool=30.0)
        with tempfile.TemporaryDirectory(prefix="studio_dl_") as tmp:
            tmp_file = Path(tmp) / f"payload.{ext}"
            hasher = hashlib.sha256()
            with httpx.Client(timeout=timeout, follow_redirects=True) as client:
                with client.stream("GET", output_url) as resp:
                    resp.raise_for_status()
                    ctype = resp.headers.get("content-type", default_ctype).split(";")[0].strip()
                    with tmp_file.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                            if not chunk:
                                continue
                            hasher.update(chunk)
                            fh.write(chunk)

            digest = hasher.hexdigest()
            s3_key = (
                f"projects/{handle.project_slug}/episodes/{handle.episode_slug}/"
                f"{folder}/{handle.cut_key}_{handle.stage}_{digest[:12]}.{ext}"
            )
            self.store.upload_file(tmp_file, s3_key, ctype)
            return s3_key, digest, ctype

    def persist_completed_status(self, handle: TaskHandle, status: dict[str, Any]) -> dict[str, Any]:
        """Shared ingestion path used by both poll_until_done() and webhook worker ingestion."""
        output_url = status.get("output_url")
        if not output_url:
            raise ProviderTerminalError(f"Task {handle.remote_id} succeeded without an output URL.")
        s3_key, digest, ctype = self._stream_media_to_s3(
            output_url, handle=handle, is_image=("image" in handle.model)
        )
        draft_id = status.get("draft_id")
        draft_expires_at = status.get("draft_expires_at")
        if handle.stage == "draft_480p" and draft_id and not draft_expires_at:
            draft_expires_at = (
                datetime.now(timezone.utc) + timedelta(days=self.cfg.draft_ttl_days)
            ).isoformat()
        return {
            "s3_key": s3_key,
            "sha256_hex": digest,
            "mime_type": ctype,
            "draft_id": draft_id,
            "draft_expires_at": draft_expires_at,
            "actual_cost_usd": status.get("actual_cost_usd"),
        }

    def _validate_draft_expiry(self, draft_handle: str | None) -> None:
        if not draft_handle:
            raise DraftExpiredError("Missing Kling 4.5 Preview draft_id for 1080p conversion.")
        if self.draft_expiry_lookup is None:
            return
        exp_dt = self.draft_expiry_lookup(draft_handle)
        if exp_dt is None:
            raise DraftExpiredError(f"No recorded expiry found for draft_id={draft_handle!r}.")
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        if exp_dt - DRAFT_EXPIRY_SAFETY_BUFFER <= datetime.now(timezone.utc):
            raise DraftExpiredError(
                f"draft_id={draft_handle!r} expires at {exp_dt.isoformat()} (within 6h safety buffer)."
            )

    def _submit_image_4_0_frame(
        self,
        *,
        prompt: str,
        ref_entries: list[dict[str, str]],
        spec: dict[str, Any],
        project_slug: str,
        episode_slug: str,
        cut_key: str,
        slot_name: Literal["start", "end"],
    ) -> str:
        kf_cfg = spec.get("keyframes", {})
        signed_refs = [
            {
                "slot": r["slot"],
                "code": r["code"],
                "url": self.store.presign_get_url(r["s3_key"], self.cfg.presign_ttl_sec),
            }
            for r in ref_entries
        ]
        payload = {
            "model": "kling-image-4.0",
            "prompt": prompt,
            "aspect_ratio": kf_cfg.get("aspect_ratio", "16:9"),
            "resolution": kf_cfg.get("resolution", "2K"),
            "references": signed_refs,
        }
        idem_key = f"{project_slug}:{episode_slug}:{cut_key}:kf:{slot_name}:{_prompt_hash(prompt)[:16]}"
        sub = self.transport.submit(self.cfg.image_4_0_submit_path, payload, idem_key)
        handle = TaskHandle(
            backend=self.cfg.backend,
            model="kling-image-4.0",
            stage=f"keyframe_{slot_name}",
            project_slug=project_slug,
            episode_slug=episode_slug,
            cut_key=cut_key,
            remote_id=sub["remote_id"],
        )
        res = self.poll_until_done(handle.encode(), interval_sec=10)
        return res["s3_key"]

    def generate_keyframes(self, spec: dict[str, Any], refs: dict[str, Any], delta: str) -> dict[str, Any]:
        """Uses Kling Image 4.0 (up to 10 @ references) to compose Start/End frames."""
        project_slug, episode_slug, cut_key = _slug_context(spec, refs)
        ref_entries = _collect_reference_keys(spec, refs, max_refs=MAX_IMAGE_4_0_REFS)
        kf_cfg = spec.get("keyframes", {})
        inherit_start = refs.get("inherit_start_s3")

        if inherit_start:
            start_s3_key = inherit_start
        else:
            start_prompt = kf_cfg["start_prompt"]
            if delta.strip():
                start_prompt = f"{start_prompt}\nCorrection: {delta.strip()}"
            start_s3_key = self._submit_image_4_0_frame(
                prompt=start_prompt,
                ref_entries=ref_entries,
                spec=spec,
                project_slug=project_slug,
                episode_slug=episode_slug,
                cut_key=cut_key,
                slot_name="start",
            )

        end_s3_key: str | None = None
        if spec.get("routing", {}).get("use_end_frame", True) and kf_cfg.get("end_prompt"):
            end_prompt = kf_cfg["end_prompt"]
            if delta.strip():
                end_prompt = f"{end_prompt}\nCorrection: {delta.strip()}"
            # Anchor End Frame against Start Frame when within 10-ref ceiling
            end_refs = list(ref_entries)
            if len(end_refs) < MAX_IMAGE_4_0_REFS:
                end_refs.append({"slot": f"@{len(end_refs) + 1}", "code": "KEYFRAME_START", "s3_key": start_s3_key})
            end_s3_key = self._submit_image_4_0_frame(
                prompt=end_prompt,
                ref_entries=end_refs,
                spec=spec,
                project_slug=project_slug,
                episode_slug=episode_slug,
                cut_key=cut_key,
                slot_name="end",
            )

        return {"start_s3_key": start_s3_key, "end_s3_key": end_s3_key}

    def submit_draft_480p(
        self, model: str, spec: dict[str, Any], frames: dict[str, Any], delta: str
    ) -> dict[str, Any]:
        """
        Submits a Kling 4.5 Preview 480p Draft (keyframes mode) or routes to Kling 4.0
        (multimodal references, 3-30s, 720p draft pass) when model == 'kling_4_0'.
        """
        project_slug, episode_slug, cut_key = _slug_context(spec)
        duration = float(spec["duration_sec"])

        if model == "kling_4_0":
            if not (3.0 <= duration <= 30.0):
                raise ProviderTerminalError(f"Kling 4.0 requires 3-30s duration; got {duration}s.")
            prompt = compile_kling_4_0_prompt(spec, delta, char_cap=self.cfg.prompt_char_cap)
            ref_entries = _collect_reference_keys(spec, {}, max_refs=MAX_KLING_4_0_REFS)
            payload = {
                "model": "kling-4.0",
                "prompt": prompt,
                "duration": int(duration),
                "resolution": "720p",
                "start_image_url": self.store.presign_get_url(frames["start"], self.cfg.presign_ttl_sec),
                "end_image_url": (
                    self.store.presign_get_url(frames["end"], self.cfg.presign_ttl_sec)
                    if frames.get("end") else None
                ),
                "references": [
                    {"slot": r["slot"], "url": self.store.presign_get_url(r["s3_key"], self.cfg.presign_ttl_sec)}
                    for r in ref_entries
                ],
            }
            endpoint = self.cfg.video_4_0_submit_path
            model_name = "kling-4.0"
            stage = "fallback_4_0"
        else:
            if not (3.0 <= duration <= 45.0):
                raise ProviderTerminalError(f"Kling 4.5 Preview requires 3-45s duration; got {duration}s.")
            prompt = compile_kling_4_5_prompt(spec, delta, char_cap=self.cfg.prompt_char_cap)
            payload = {
                "model": "kling-4.5-preview",
                "mode": "keyframes",
                "prompt": prompt,
                "duration": int(duration),
                "resolution": "480p",
                "draft": True,
                "start_image_url": self.store.presign_get_url(frames["start"], self.cfg.presign_ttl_sec),
                "end_image_url": (
                    self.store.presign_get_url(frames["end"], self.cfg.presign_ttl_sec)
                    if frames.get("end") else None
                ),
            }
            endpoint = self.cfg.video_4_5_draft_submit_path
            model_name = "kling-4.5-preview"
            stage = "draft_480p"

        p_hash = _prompt_hash(prompt)
        idem_key = f"{project_slug}:{episode_slug}:{cut_key}:{stage}:{p_hash[:16]}"
        sub = self.transport.submit(endpoint, payload, idem_key)
        handle = TaskHandle(
            backend=self.cfg.backend,
            model=model_name,
            stage=stage,
            project_slug=project_slug,
            episode_slug=episode_slug,
            cut_key=cut_key,
            remote_id=sub["remote_id"],
        )
        return {
            "task_id": handle.encode(),
            "provider": self.cfg.backend,
            "model_name": model_name,
            "job_stage": stage,
            "prompt_hash": p_hash,
            "compiled_prompt": prompt,
            "request_payload": payload,
            "estimated_cost_usd": self.estimate_cost_usd(model, "draft_480p", duration),
        }

    def submit_final_1080p(
        self,
        model: str,
        draft_handle: str | None,
        spec: dict[str, Any],
        frames: dict[str, Any],
        delta: str,
    ) -> dict[str, Any]:
        """
        Upgrades an approved Kling 4.5 Preview draft_id -> 1080p (~1888x1072, 24 fps)
        after checking the 14-day expiry buffer, or submits a fresh 1080p Kling 4.0 job.
        """
        project_slug, episode_slug, cut_key = _slug_context(spec)
        duration = float(spec["duration_sec"])

        if model == "kling_4_0":
            prompt = compile_kling_4_0_prompt(spec, delta, char_cap=self.cfg.prompt_char_cap)
            payload = {
                "model": "kling-4.0",
                "prompt": prompt,
                "duration": int(duration),
                "resolution": "1080p",
                "start_image_url": self.store.presign_get_url(frames["start"], self.cfg.presign_ttl_sec),
                "end_image_url": (
                    self.store.presign_get_url(frames["end"], self.cfg.presign_ttl_sec)
                    if frames.get("end") else None
                ),
            }
            endpoint = self.cfg.video_4_0_submit_path
            model_name = "kling-4.0"
        else:
            self._validate_draft_expiry(draft_handle)
            prompt = compile_kling_4_5_prompt(spec, delta, char_cap=self.cfg.prompt_char_cap)
            payload = {
                "model": "kling-4.5-preview",
                "draft_id": draft_handle,
                "resolution": "1080p",
            }
            endpoint = self.cfg.video_4_5_final_submit_path
            model_name = "kling-4.5-preview"

        p_hash = _prompt_hash(f"{prompt}|final|{draft_handle or 'none'}")
        idem_key = f"{project_slug}:{episode_slug}:{cut_key}:final_1080p:{p_hash[:16]}"
        sub = self.transport.submit(endpoint, payload, idem_key)
        handle = TaskHandle(
            backend=self.cfg.backend,
            model=model_name,
            stage="final_1080p",
            project_slug=project_slug,
            episode_slug=episode_slug,
            cut_key=cut_key,
            remote_id=sub["remote_id"],
        )
        return {
            "task_id": handle.encode(),
            "provider": self.cfg.backend,
            "model_name": model_name,
            "job_stage": "final_1080p",
            "prompt_hash": p_hash,
            "compiled_prompt": prompt,
            "request_payload": payload,
            "estimated_cost_usd": self.estimate_cost_usd(model, "final_1080p", duration),
        }

    def poll_until_done(self, provider_task_id: str, interval_sec: int = 15) -> dict[str, Any]:
        """
        Crash-safe poller: relies only on composite provider_task_id so restarted
        workers can resume polling without resubmitting or double-billing.
        """
        handle = TaskHandle.decode(provider_task_id)
        deadline = time.monotonic() + self.cfg.max_poll_seconds
        is_image = "image" in handle.model

        while True:
            status = self.transport.fetch_status(handle.model, handle.stage, handle.remote_id)
            state = status["state"]

            if state == "succeeded":
                return self.persist_completed_status(handle, status)

            if state in ("failed", "canceled", "expired"):
                raise ProviderTerminalError(
                    f"Task {handle.remote_id} ({handle.model}/{handle.stage}) ended as {state}: "
                    f"{status.get('error')}"
                )

            if time.monotonic() >= deadline:
                raise PollTimeoutError(
                    f"Task {handle.remote_id} still {state} after {self.cfg.max_poll_seconds}s."
                )
            time.sleep(interval_sec)


# ---------------------------------------------------------------------
# PostgreSQL Crash Recovery & 14-Day Expiry Helpers
# ---------------------------------------------------------------------
def make_draft_expiry_lookup(conn: Any) -> Callable[[str], datetime | None]:
    def _lookup(draft_id: str) -> datetime | None:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT draft_expires_at
                FROM studio.generation_jobs
                WHERE provider_draft_id = %s
                  AND status = 'succeeded'
                ORDER BY completed_at DESC NULLS LAST
                LIMIT 1
                """,
                (draft_id,),
            )
            row = cur.fetchone()
            return row[0] if row else None
    return _lookup


def recover_in_flight_jobs(conn: Any, provider: KlingVideoProvider) -> int:
    """
    Claims orphaned queued/running jobs via SKIP LOCKED and resumes polling
    their saved provider_task_id instead of resubmitting paid API requests.
    """
    recovered = 0
    while True:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT id, project_id, episode_id, cut_id, job_stage,
                           provider_task_id, model_name, duration_sec
                    FROM studio.generation_jobs
                    WHERE status IN ('queued', 'running')
                      AND provider_task_id IS NOT NULL
                    ORDER BY submitted_at ASC
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                    """
                )
                job = cur.fetchone()
                if not job:
                    break
                cur.execute(
                    "UPDATE studio.generation_jobs SET status = 'running' WHERE id = %s",
                    (job["id"],),
                )

        try:
            res = provider.poll_until_done(job["provider_task_id"], interval_sec=15)
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE studio.generation_jobs
                        SET status = 'succeeded',
                            provider_draft_id = COALESCE(%s, provider_draft_id),
                            draft_expires_at = COALESCE(%s, draft_expires_at),
                            actual_cost_usd = COALESCE(%s, actual_cost_usd),
                            completed_at = now()
                        WHERE id = %s
                        """,
                        (res.get("draft_id"), res.get("draft_expires_at"), res.get("actual_cost_usd"), job["id"]),
                    )
            recovered += 1
        except (ProviderTerminalError, PollTimeoutError) as exc:
            logger.error("Recovered job %s failed: %s", job["id"], exc)
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE studio.generation_jobs
                        SET status = 'failed', error_message = %s, completed_at = now()
                        WHERE id = %s
                        """,
                        (str(exc)[:1000], job["id"]),
                    )
    return recovered


def query_expiring_drafts(conn: Any, horizon_hours: int = 48) -> list[dict[str, Any]]:
    """Uses idx_jobs_expiring_drafts to warn before 14-day draft_id links go dead."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT id, project_id, episode_id, cut_id, provider_draft_id, draft_expires_at
            FROM studio.generation_jobs
            WHERE job_stage = 'draft_480p'
              AND status = 'succeeded'
              AND draft_expires_at IS NOT NULL
              AND draft_expires_at <= now() + make_interval(hours => %s)
              AND draft_expires_at > now()
            ORDER BY draft_expires_at ASC
            """,
            (horizon_hours,),
        )
        return list(cur.fetchall())


def ingest_pending_webhook_events(conn: Any, provider: KlingVideoProvider, repo: Any) -> int:
    """Claims queued webhook deliveries, streams media to MinIO, and reconciles generation_jobs."""
    processed = 0
    while True:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT
                      w.id AS event_id, w.remote_request_id, w.gateway_status,
                      w.payload_json, w.error_message,
                      j.id AS job_id, j.provider_task_id
                    FROM studio.webhook_events w
                    LEFT JOIN studio.generation_jobs j
                      ON split_part(j.provider_task_id, '|', 7) = w.remote_request_id
                     AND j.status IN ('queued', 'running')
                    WHERE w.status = 'pending'
                    ORDER BY w.received_at ASC
                    LIMIT 1
                    FOR UPDATE OF w SKIP LOCKED
                    """
                )
                row = cur.fetchone()
                if not row:
                    break
                cur.execute("UPDATE studio.webhook_events SET status = 'processing' WHERE id = %s", (row["event_id"],))

        err_text: str | None = None
        try:
            if row["job_id"] is None or not row["provider_task_id"]:
                logger.info(
                    "Webhook %s had no active matching job (already finalized or unknown).",
                    row["remote_request_id"],
                )
            elif row["gateway_status"] != "OK":
                repo.record_job_failed(str(row["job_id"]), row["error_message"] or "Webhook ERROR")
            else:
                handle = TaskHandle.decode(row["provider_task_id"])
                payload = row["payload_json"]
                if payload is None:
                    result = provider.poll_until_done(row["provider_task_id"], interval_sec=5)
                else:
                    mapped = _default_status_mapper({"status": "completed", **payload})
                    result = provider.persist_completed_status(handle, mapped)
                repo.record_job_completed(str(row["job_id"]), result)
        except Exception as exc:
            err_text = str(exc)[:1000]
            logger.exception("Failed ingesting webhook event %s", row["event_id"])
        finally:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE studio.webhook_events
                        SET status = %s, error_message = COALESCE(%s, error_message), processed_at = now()
                        WHERE id = %s
                        """,
                        ("failed" if err_text else "done", err_text, row["event_id"]),
                    )
            processed += 1
    return processed

