from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    studio_db_uri: str
    langgraph_db_uri: str
    storage_mode: str
    local_storage_dir: Path
    s3_endpoint_url: str | None
    s3_bucket: str
    s3_access_key: str | None
    s3_secret_key: str | None
    fal_api_key: str | None
    gemini_api_key: str | None
    gemini_critic_model: str
    llm_provider: str
    gemini_text_model: str
    openai_api_key: str | None
    openai_model: str
    anthropic_api_key: str | None
    anthropic_model: str
    auto_retry_draft: bool
    default_target_lufs: float
    x264_threads: int

    @classmethod
    def from_env(cls) -> Settings:
        provider_backend = os.getenv("PROVIDER_BACKEND", "mock").strip().lower()
        default_llm = "mock" if provider_backend == "mock" else "gemini"
        return cls(
            studio_db_uri=os.getenv(
                "STUDIO_DB_URI",
                "postgresql://studio:studio_dev_password@localhost:5432/anime_studio"
                "?options=-csearch_path%3Dstudio%2Cpublic",
            ),
            langgraph_db_uri=os.getenv(
                "LANGGRAPH_DB_URI",
                "postgresql://studio:studio_dev_password@localhost:5432/anime_studio"
                "?options=-csearch_path%3Dlanggraph%2Cpublic",
            ),
            storage_mode=os.getenv("STORAGE_MODE", "local").strip().lower(),
            local_storage_dir=Path(os.getenv("LOCAL_STORAGE_DIR", "./local_store")),
            s3_endpoint_url=os.getenv("S3_ENDPOINT_URL") or None,
            s3_bucket=os.getenv("S3_BUCKET", "anime-studio"),
            s3_access_key=os.getenv("S3_ACCESS_KEY") or None,
            s3_secret_key=os.getenv("S3_SECRET_KEY") or None,
            fal_api_key=os.getenv("FAL_KEY") or None,
            gemini_api_key=os.getenv("GEMINI_API_KEY") or None,
            gemini_critic_model=os.getenv("GEMINI_CRITIC_MODEL", "gemini-2.5-flash"),
            llm_provider=os.getenv("LLM_PROVIDER", default_llm).strip().lower(),
            gemini_text_model=os.getenv("GEMINI_TEXT_MODEL", "gemini-2.5-flash"),
            openai_api_key=os.getenv("OPENAI_API_KEY") or None,
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            anthropic_api_key=os.getenv("ANTHROPIC_API_KEY") or None,
            anthropic_model=os.getenv("ANTHROPIC_MODEL", "claude-3-5-sonnet-latest"),
            # Strict kling-credit-guard default: 0 automatic paid video re-rolls
            auto_retry_draft=_env_bool("AUTO_RETRY_DRAFT", False),
            default_target_lufs=float(os.getenv("DEFAULT_TARGET_LUFS", "-14.0")),
            x264_threads=int(os.getenv("X264_THREADS", "4")),
        )

