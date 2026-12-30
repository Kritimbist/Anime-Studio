from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
import time
from pathlib import Path

import psycopg

from studio_engine.config import Settings
from studio_engine.critic.gemini import GeminiVisionCritic, MockCritic
from studio_engine.db_pools import create_studio_pools
from studio_engine.dispatcher import CutDispatcher
from studio_engine.llm.providers import build_script_llm
from studio_engine.postprocess.render_2d_motion import render_parallax_2_5d, render_still_ken_burns
from studio_engine.postprocess.worker import make_post_process_fn
from studio_engine.providers.kling import (
    KlingVideoProvider,
    ProviderConfig,
    ingest_pending_webhook_events,
    make_draft_expiry_lookup,
    query_expiring_drafts,
    recover_in_flight_jobs,
)
from studio_engine.repo.postgres import PostgresStudioRepo
from studio_engine.storage.store import LocalFsObjectStore, S3AssetClient
from studio_engine.ui_jobs import UiJobRunner

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("studio.worker")

_STOP = False
_DISPATCHER: CutDispatcher | None = None
_UI_RUNNER: UiJobRunner | None = None


def _handle_stop(signum: int, _frame) -> None:
    global _STOP
    logger.info("Received signal %s; draining after current step.", signum)
    _STOP = True
    if _DISPATCHER is not None:
        _DISPATCHER.stop()
    if _UI_RUNNER is not None:
        _UI_RUNNER.stop()


def _resolve_lut(lut_preset: str | None) -> Path | None:
    if not lut_preset:
        return None
    candidate = Path("/app/luts") / f"{lut_preset}.cube"
    return candidate if candidate.exists() else None


def main() -> None:
    global _DISPATCHER, _UI_RUNNER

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
    store = (
        LocalFsObjectStore(settings.local_storage_dir, bucket=settings.s3_bucket)
        if settings.storage_mode == "local"
        else S3AssetClient.from_env()
    )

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
                ingest_pending_webhook_events(
                    conn, provider, PostgresStudioRepo(conn, s3_bucket=store.bucket)
                )
                recover_in_flight_jobs(conn, provider)
                time.sleep(watchdog_sec)
            return

    # Worker mode: run durable pooled SKIP LOCKED CutDispatcher
    pools = create_studio_pools(
        studio_db_uri=studio_db_uri,
        langgraph_db_uri=langgraph_db_uri,
        studio_max=max(4, max_workers + 2),
        lg_max=max(4, max_workers + 2),
    )
    critic_fn = (
        MockCritic()
        if cfg.backend == "mock" or not settings.gemini_api_key
        else GeminiVisionCritic(api_key=settings.gemini_api_key, model_name=settings.gemini_critic_model)
    )

    class _ConnAssetRegistrar:
        def register_asset(self, **kwargs):
            with pools.studio_pool.connection() as reg_conn:
                return PostgresStudioRepo(reg_conn, s3_bucket=store.bucket).register_asset(**kwargs)

    registrar = _ConnAssetRegistrar()
    post_process_fn = make_post_process_fn(
        store=store,
        registrar=registrar,
        lut_resolver=_resolve_lut,
        x264_threads=settings.x264_threads,
    )

    def _render_2d_fn(
        *,
        render_mode: str,
        start_frame_s3: str,
        duration_sec: float,
        motion_cfg: dict,
        project_id: str,
        project_slug: str,
        episode_slug: str,
        cut_code_key: str,
    ) -> dict:
        if render_mode == "parallax_2_5d":
            return render_parallax_2_5d(
                layers=motion_cfg.get("layers") or [],
                duration_sec=duration_sec,
                motion_cfg=motion_cfg,
                project_id=project_id,
                project_slug=project_slug,
                episode_slug=episode_slug,
                cut_code_key=cut_code_key,
                store=store,
                registrar=registrar,
                x264_threads=settings.x264_threads,
            )
        return render_still_ken_burns(
            image_s3_key=start_frame_s3,
            duration_sec=duration_sec,
            motion_cfg=motion_cfg,
            project_id=project_id,
            project_slug=project_slug,
            episode_slug=episode_slug,
            cut_code_key=cut_code_key,
            store=store,
            registrar=registrar,
            x264_threads=settings.x264_threads,
        )

    logger.info("Worker online (backend=%s, llm=%s, bucket=%s).", cfg.backend, settings.llm_provider, store.bucket)
    ui_provider = KlingVideoProvider(cfg=cfg, store=store)
    _UI_RUNNER = UiJobRunner(
        studio_pool=pools.studio_pool,
        studio_db_uri=studio_db_uri,
        store=store,
        provider=ui_provider,
        llm=build_script_llm(settings),
        settings=settings,
        poll_interval_sec=min(2.0, float(poll_sec)),
    )
    ui_thread = threading.Thread(target=_UI_RUNNER.run_forever, name="ui-job-runner", daemon=True)
    ui_thread.start()

    _DISPATCHER = CutDispatcher(
        pools=pools,
        repo_factory=lambda conn: PostgresStudioRepo(conn, s3_bucket=store.bucket),
        critic_fn=critic_fn,
        post_process_fn=post_process_fn,
        render_2d_fn=_render_2d_fn,
        max_workers=max_workers,
        poll_interval_sec=poll_sec,
        auto_retry_draft=settings.auto_retry_draft,
    )
    try:
        _DISPATCHER.run_forever()
    finally:
        _UI_RUNNER.stop()
        ui_thread.join(timeout=5.0)


if __name__ == "__main__":
    main()

