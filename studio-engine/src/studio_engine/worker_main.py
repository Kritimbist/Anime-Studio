from __future__ import annotations

import argparse
import logging
import os
import signal
import time
from pathlib import Path

import psycopg

from studio_engine.config import Settings
from studio_engine.critic.gemini import GeminiVisionCritic, MockCritic
from studio_engine.dispatcher import CutDispatcher
from studio_engine.postprocess.worker import make_post_process_fn
from studio_engine.providers.kling import (
    KlingVideoProvider,
    ProviderConfig,
    make_draft_expiry_lookup,
    query_expiring_drafts,
    recover_in_flight_jobs,
)
from studio_engine.repo.postgres import PostgresStudioRepo
from studio_engine.storage.store import S3AssetClient

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("studio.worker")

_STOP = False
_DISPATCHER: CutDispatcher | None = None


def _handle_stop(signum: int, _frame) -> None:
    global _STOP
    logger.info("Received signal %s; draining after current step.", signum)
    _STOP = True
    if _DISPATCHER is not None:
        _DISPATCHER.stop()


def _resolve_lut(lut_preset: str | None) -> Path | None:
    if not lut_preset:
        return None
    candidate = Path("/app/luts") / f"{lut_preset}.cube"
    return candidate if candidate.exists() else None


def main() -> None:
    global _DISPATCHER

    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["worker", "watchdog"], default="worker")
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    settings = Settings.from_env()
    studio_db_uri = os.environ.get("STUDIO_DATABASE_URL", settings.studio_db_uri)
    langgraph_db_uri = os.environ.get("LANGGRAPH_DATABASE_URL", settings.langgraph_db_uri)
    poll_sec = int(os.getenv("WORKER_POLL_INTERVAL_SEC", "5"))
    watchdog_sec = int(os.getenv("WATCHDOG_INTERVAL_SEC", "3600"))
    expiry_horizon_h = int(os.getenv("DRAFT_EXPIRY_WARN_HOURS", "48"))
    max_workers = int(os.getenv("MAX_PARALLEL_CUTS", "4"))

    cfg = ProviderConfig.from_env()
    store = S3AssetClient.from_env()

    with psycopg.connect(studio_db_uri, autocommit=False) as conn:
        provider = KlingVideoProvider(
            cfg=cfg,
            store=store,
            draft_expiry_lookup=make_draft_expiry_lookup(conn),
        )

        # Resume any interrupted queued/running jobs before accepting new work
        recovered = recover_in_flight_jobs(conn, provider)
        if recovered:
            logger.info("Startup recovery completed for %d in-flight job(s).", recovered)

        if args.mode == "watchdog":
            logger.info("Watchdog online (interval=%ds, horizon=%dh).", watchdog_sec, expiry_horizon_h)
            while not _STOP:
                expiring = query_expiring_drafts(conn, horizon_hours=expiry_horizon_h)
                for row in expiring:
                    logger.warning(
                        "Expiring draft: job=%s cut=%s draft_id=%s expires_at=%s",
                        row["id"],
                        row["cut_id"],
                        row["provider_draft_id"],
                        row["draft_expires_at"],
                    )
                recover_in_flight_jobs(conn, provider)
                time.sleep(watchdog_sec)
            return

    # Worker mode: run durable SKIP LOCKED CutDispatcher
    critic_fn = (
        MockCritic()
        if cfg.backend == "mock" or not settings.gemini_api_key
        else GeminiVisionCritic(api_key=settings.gemini_api_key, model_name=settings.gemini_critic_model)
    )

    class _ConnAssetRegistrar:
        def register_asset(self, **kwargs):
            with psycopg.connect(studio_db_uri, autocommit=False) as reg_conn:
                return PostgresStudioRepo(reg_conn, s3_bucket=store.bucket).register_asset(**kwargs)

    post_process_fn = make_post_process_fn(
        store=store,
        registrar=_ConnAssetRegistrar(),
        lut_resolver=_resolve_lut,
        x264_threads=settings.x264_threads,
    )

    logger.info("Worker online (backend=%s, bucket=%s).", cfg.backend, store.bucket)
    _DISPATCHER = CutDispatcher(
        studio_db_uri=studio_db_uri,
        langgraph_db_uri=langgraph_db_uri,
        repo_factory=lambda conn: PostgresStudioRepo(conn, s3_bucket=store.bucket),
        critic_fn=critic_fn,
        post_process_fn=post_process_fn,
        max_workers=max_workers,
        poll_interval_sec=poll_sec,
        auto_retry_draft=settings.auto_retry_draft,
    )
    _DISPATCHER.run_forever()


if __name__ == "__main__":
    main()

