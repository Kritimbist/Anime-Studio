from __future__ import annotations

import logging
import os
import socket
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from studio_engine.config import Settings
from studio_engine.db_pools import StudioPools
from studio_engine.graph.studio_graph import build_cut_graph, run_or_resume_cut
from studio_engine.providers.kling import (
    KlingVideoProvider,
    ProviderConfig,
    ingest_pending_webhook_events,
    make_draft_expiry_lookup,
)
from studio_engine.repo.base import StudioRepo
from studio_engine.storage.store import S3AssetClient

logger = logging.getLogger("studio.dispatcher")


def find_expiring_drafts(repo: StudioRepo, *, within_hours: int = 48) -> list[dict[str, Any]]:
    """Returns succeeded Kling 4.5 480p drafts expiring within the given safety window."""
    return repo.list_expiring_drafts(within_hours=within_hours)


class EpisodeDispatcher:
    """DAG-aware in-process dispatcher for CLI/tests: runs ready independent cuts and holds chained cuts."""

    def __init__(self, repo: StudioRepo, compiled_graph: Any) -> None:
        self.repo = repo
        self.compiled_graph = compiled_graph

    def select_ready_cuts(self) -> list[dict[str, Any]]:
        pending = self.repo.list_cuts_by_status(["pending"])
        approved_ids = {str(c["id"]) for c in self.repo.list_cuts_by_status(["approved"])}

        ready: list[dict[str, Any]] = []
        for cut in pending:
            prev_id = cut.get("prev_cut_id")
            if prev_id is None or str(prev_id) in approved_ids:
                ready.append(cut)
        return ready

    def dispatch_ready(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for cut in self.select_ready_cuts():
            project_slug = cut.get("project_slug") or cut.get("shot_spec", {}).get("project_slug", "")
            thread_id = cut["langgraph_thread_id"]
            out = run_or_resume_cut(
                self.compiled_graph,
                thread_id=thread_id,
                initial_input={"project_slug": project_slug, "cut_id": str(cut["id"])},
            )
            results.append({"cut_id": str(cut["id"]), "thread_id": thread_id, "result": out})
        return results


class CutDispatcher:
    """
    Hybrid PostgreSQL SKIP LOCKED dispatcher coordinating:
      1) Priority execution of queued human Command(resume=...) actions
      2) Sequential continuity lanes (match_last_frame / reverse_shot) gated on prev approval
      3) Parallel execution of independent cuts bounded by max_workers
    """

    def __init__(
        self,
        *,
        pools: StudioPools | None = None,
        studio_db_uri: str | None = None,
        langgraph_db_uri: str | None = None,
        repo_factory: Callable[[Any], Any],
        critic_fn: Callable[..., dict[str, Any]],
        post_process_fn: Callable[..., dict[str, Any]],
        render_2d_fn: Callable[..., dict[str, Any]] | None = None,
        max_workers: int = 4,
        lease_minutes: int = 30,
        poll_interval_sec: int = 5,
        auto_retry_draft: bool | None = None,
    ) -> None:
        self.pools = pools
        self.studio_db_uri = studio_db_uri
        self.langgraph_db_uri = langgraph_db_uri
        self._checkpointer = None
        if pools is not None:
            from langgraph.checkpoint.postgres import PostgresSaver

            self._checkpointer = PostgresSaver(pools.langgraph_pool)
        self.repo_factory = repo_factory
        self.critic_fn = critic_fn
        self.post_process_fn = post_process_fn
        self.render_2d_fn = render_2d_fn
        self.max_workers = max_workers
        self.lease_ttl = timedelta(minutes=lease_minutes)
        self.poll_interval_sec = poll_interval_sec
        self.auto_retry_draft = (
            Settings.from_env().auto_retry_draft if auto_retry_draft is None else auto_retry_draft
        )
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"

        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="cut-worker")
        self._active_lock = threading.Lock()
        self._active_futures: set[Future[None]] = set()
        self._stop_event = threading.Event()

    def _borrow_studio_conn(self):
        if self.pools is not None:
            return self.pools.studio_pool.connection()
        import psycopg

        assert self.studio_db_uri is not None
        return psycopg.connect(self.studio_db_uri, autocommit=False)

    def stop(self) -> None:
        self._stop_event.set()

    def _free_slots(self) -> int:
        with self._active_lock:
            done = {f for f in self._active_futures if f.done()}
            self._active_futures -= done
            return max(0, self.max_workers - len(self._active_futures))

    def _track_future(self, fut: Future[None]) -> None:
        with self._active_lock:
            self._active_futures.add(fut)

    # ------------------------------------------------------------------
    # Claim Queries (SKIP LOCKED, outer-join safe)
    # ------------------------------------------------------------------
    def _claim_next_resume(self, conn: Any) -> dict[str, Any] | None:
        from psycopg.rows import dict_row

        lease_until = datetime.now(timezone.utc) + self.lease_ttl
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT
                      rc.id AS cmd_id,
                      rc.cut_id,
                      rc.expected_gate,
                      rc.decision,
                      rc.prompt_delta,
                      rc.reviewer_id,
                      c.langgraph_thread_id,
                      c.status AS cut_status,
                      p.slug AS project_slug
                    FROM studio.cut_resume_commands rc
                    JOIN studio.cuts c ON c.project_id = rc.project_id AND c.id = rc.cut_id
                    JOIN studio.projects p ON p.id = rc.project_id
                    WHERE rc.status = 'pending'
                      AND (c.claimed_by IS NULL OR c.lease_expires_at < now())
                    ORDER BY rc.created_at ASC
                    LIMIT 1
                    FOR UPDATE OF rc, c SKIP LOCKED
                    """
                )
                row = cur.fetchone()
                if not row:
                    return None
                cur.execute(
                    "UPDATE studio.cut_resume_commands SET status = 'processing' WHERE id = %s",
                    (row["cmd_id"],),
                )
                cur.execute(
                    """
                    UPDATE studio.cuts
                    SET claimed_by = %s, lease_expires_at = %s, updated_at = now()
                    WHERE id = %s
                    """,
                    (self.worker_id, lease_until, row["cut_id"]),
                )
                return row

    def _claim_next_ready_cut(self, conn: Any) -> dict[str, Any] | None:
        from psycopg.rows import dict_row

        lease_until = datetime.now(timezone.utc) + self.lease_ttl
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                # NOTE: 'FOR UPDATE OF c' avoids locking the nullable LEFT JOIN side (prev).
                # Sequential chain links jump ahead (priority 0) before independent cuts (1).
                cur.execute(
                    """
                    SELECT
                      c.id AS cut_id,
                      c.project_id,
                      c.episode_id,
                      c.continuity,
                      c.prev_cut_id,
                      c.langgraph_thread_id,
                      p.slug AS project_slug,
                      prev.extracted_last_frame AS prev_last_frame_asset_id
                    FROM studio.cuts c
                    JOIN studio.projects p ON p.id = c.project_id
                    LEFT JOIN studio.cuts prev
                      ON prev.project_id = c.project_id AND prev.id = c.prev_cut_id
                    WHERE c.status = 'pending'
                      AND (c.claimed_by IS NULL OR c.lease_expires_at < now())
                      AND (
                        c.continuity = 'independent'
                        OR c.prev_cut_id IS NULL
                        OR (
                          prev.status = 'approved'
                          AND (c.continuity <> 'match_last_frame' OR prev.extracted_last_frame IS NOT NULL)
                        )
                      )
                    ORDER BY
                      CASE WHEN c.prev_cut_id IS NOT NULL THEN 0 ELSE 1 END,
                      c.seq_order ASC
                    LIMIT 1
                    FOR UPDATE OF c SKIP LOCKED
                    """
                )
                row = cur.fetchone()
                if not row:
                    return None
                cur.execute(
                    """
                    UPDATE studio.cuts
                    SET status = 'keyframe_gen',
                        claimed_by = %s,
                        lease_expires_at = %s,
                        updated_at = now()
                    WHERE id = %s
                    """,
                    (self.worker_id, lease_until, row["cut_id"]),
                )
                return row

    def _release_lease(self, conn: Any, cut_id: str, *, failed: bool = False) -> None:
        with conn.transaction():
            with conn.cursor() as cur:
                if failed:
                    cur.execute(
                        """
                        UPDATE studio.cuts
                        SET status = 'needs_human_fix',
                            claimed_by = NULL,
                            lease_expires_at = NULL,
                            updated_at = now()
                        WHERE id = %s
                        """,
                        (cut_id,),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE studio.cuts
                        SET claimed_by = NULL, lease_expires_at = NULL, updated_at = now()
                        WHERE id = %s AND claimed_by = %s
                        """,
                        (cut_id, self.worker_id),
                    )

    # ------------------------------------------------------------------
    # Thread-Isolated Graph Runners
    # ------------------------------------------------------------------
    def _build_runtime(self, studio_conn: Any, checkpointer: Any) -> Any:
        cfg = ProviderConfig.from_env()
        store = S3AssetClient.from_env()
        provider = KlingVideoProvider(
            cfg=cfg,
            store=store,
            draft_expiry_lookup=make_draft_expiry_lookup(studio_conn),
        )
        repo = self.repo_factory(studio_conn)
        return build_cut_graph(
            provider,
            repo,
            self.critic_fn,
            self.post_process_fn,
            render_2d_fn=self.render_2d_fn,
            auto_retry_draft=self.auto_retry_draft,
        ).compile(checkpointer=checkpointer)

    def _run_new_cut(self, claim: dict[str, Any]) -> None:
        cut_id = claim["cut_id"]
        thread_id = claim["langgraph_thread_id"]
        logger.info("Starting cut %s (thread=%s, continuity=%s)", cut_id, thread_id, claim["continuity"])
        with self._borrow_studio_conn() as studio_conn:
            failed = False
            try:
                if self._checkpointer is not None:
                    graph = self._build_runtime(studio_conn, self._checkpointer)
                    graph.invoke(
                        {"project_slug": claim["project_slug"], "cut_id": str(cut_id)},
                        config={"configurable": {"thread_id": thread_id}},
                    )
                else:
                    from langgraph.checkpoint.postgres import PostgresSaver

                    assert self.langgraph_db_uri is not None
                    with PostgresSaver.from_conn_string(self.langgraph_db_uri) as checkpointer:
                        graph = self._build_runtime(studio_conn, checkpointer)
                        graph.invoke(
                            {"project_slug": claim["project_slug"], "cut_id": str(cut_id)},
                            config={"configurable": {"thread_id": thread_id}},
                        )
            except Exception:
                failed = True
                logger.exception("Unhandled error starting cut %s", cut_id)
            finally:
                self._release_lease(studio_conn, cut_id, failed=failed)

    def _run_resume_cut(self, claim: dict[str, Any]) -> None:
        from langgraph.types import Command

        cmd_id = claim["cmd_id"]
        cut_id = claim["cut_id"]
        thread_id = claim["langgraph_thread_id"]
        expected_gate = claim["expected_gate"]
        logger.info(
            "Resuming cut %s gate=%s decision=%s reviewer=%s",
            cut_id, expected_gate, claim["decision"], claim["reviewer_id"],
        )
        with self._borrow_studio_conn() as studio_conn:
            failed = False
            err_msg: str | None = None
            try:
                def _invoke(cp: Any) -> None:
                    graph = self._build_runtime(studio_conn, cp)
                    config = {"configurable": {"thread_id": thread_id}}
                    snapshot = graph.get_state(config)
                    pending_gates = [
                        intr.value.get("gate")
                        for task in (snapshot.tasks or ())
                        for intr in (getattr(task, "interrupts", None) or ())
                        if isinstance(getattr(intr, "value", None), dict)
                    ]
                    if expected_gate not in pending_gates:
                        raise RuntimeError(
                            f"Stale resume command: expected gate {expected_gate!r}, found {pending_gates!r}"
                        )
                    resume_payload = {
                        "decision": claim["decision"],
                        "prompt_delta": claim["prompt_delta"],
                        "reviewer_id": claim["reviewer_id"],
                    }
                    graph.invoke(Command(resume=resume_payload), config=config)

                if self._checkpointer is not None:
                    _invoke(self._checkpointer)
                else:
                    from langgraph.checkpoint.postgres import PostgresSaver

                    assert self.langgraph_db_uri is not None
                    with PostgresSaver.from_conn_string(self.langgraph_db_uri) as checkpointer:
                        _invoke(checkpointer)
            except Exception as exc:
                failed = True
                err_msg = str(exc)[:1000]
                logger.exception("Resume command %s failed for cut %s", cmd_id, cut_id)
            finally:
                with studio_conn.transaction():
                    with studio_conn.cursor() as cur:
                        cur.execute(
                            """
                            UPDATE studio.cut_resume_commands
                            SET status = %s, error_message = %s, processed_at = now()
                            WHERE id = %s
                            """,
                            ("failed" if failed else "done", err_msg, cmd_id),
                        )
                self._release_lease(studio_conn, cut_id, failed=failed)

    # ------------------------------------------------------------------
    # Main Loop (Plugs into worker_main.py)
    # ------------------------------------------------------------------
    def tick(self) -> int:
        dispatched = 0
        slots = self._free_slots()
        if slots == 0:
            return 0

        with self._borrow_studio_conn() as conn:
            # Pass 0: Ingest any verified fal.ai webhooks stored in studio.webhook_events
            if self.pools is not None:
                try:
                    cfg = ProviderConfig.from_env()
                    store = S3AssetClient.from_env()
                    provider = KlingVideoProvider(
                        cfg=cfg,
                        store=store,
                        draft_expiry_lookup=make_draft_expiry_lookup(conn),
                    )
                    ingest_pending_webhook_events(conn, provider, self.repo_factory(conn))
                except Exception:
                    logger.debug("Skipping webhook ingest pass in tick", exc_info=True)

            # Pass 1: Drain queued director approvals / retries first
            while slots > 0:
                resume_claim = self._claim_next_resume(conn)
                if not resume_claim:
                    break
                self._track_future(self._executor.submit(self._run_resume_cut, resume_claim))
                slots -= 1
                dispatched += 1

            # Pass 2: Dispatch newly unlocked sequential links & independent parallel cuts
            while slots > 0:
                cut_claim = self._claim_next_ready_cut(conn)
                if not cut_claim:
                    break
                self._track_future(self._executor.submit(self._run_new_cut, cut_claim))
                slots -= 1
                dispatched += 1

        return dispatched

    def run_forever(self) -> None:
        if self._checkpointer is not None:
            self._checkpointer.setup()
        else:
            from langgraph.checkpoint.postgres import PostgresSaver

            assert self.langgraph_db_uri is not None
            with PostgresSaver.from_conn_string(self.langgraph_db_uri) as checkpointer:
                checkpointer.setup()

        logger.info("Dispatcher %s online (max_workers=%d)", self.worker_id, self.max_workers)
        try:
            while not self._stop_event.is_set():
                try:
                    self.tick()
                except Exception:
                    logger.exception("Dispatcher tick error")
                self._stop_event.wait(self.poll_interval_sec)
        finally:
            logger.info("Shutting down dispatcher executor; waiting for active renders...")
            self._executor.shutdown(wait=True)
            if self.pools is not None:
                self.pools.close()
