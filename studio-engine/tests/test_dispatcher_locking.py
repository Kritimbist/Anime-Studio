from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import psycopg
import pytest
from psycopg.errors import UniqueViolation

from studio_engine.dispatcher import CutDispatcher
from tests.conftest import seed_minimal_project


def _insert_cut(
    conn: psycopg.Connection,
    *,
    project_id: str,
    episode_id: str,
    scene_code: str,
    cut_code: str,
    seq_order: int,
    continuity: str = "independent",
    prev_cut_id: str | None = None,
    status: str = "pending",
    extracted_last_frame: str | None = None,
    claimed_by: str | None = None,
    lease_expires_at: datetime | None = None,
) -> str:
    thread_id = f"test:ep01:{scene_code}-{cut_code}"
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO studio.cuts (
              project_id, episode_id, scene_code, cut_code, seq_order,
              continuity, prev_cut_id, shot_spec_json, status,
              extracted_last_frame, claimed_by, lease_expires_at, langgraph_thread_id
            )
            VALUES (%s, %s, %s, %s, %s, %s::studio.continuity_mode, %s, '{"duration_sec": 2}'::jsonb,
                    %s::studio.cut_status, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                project_id, episode_id, scene_code, cut_code, seq_order,
                continuity, prev_cut_id, status, extracted_last_frame,
                claimed_by, lease_expires_at, thread_id,
            ),
        )
        return str(cur.fetchone()[0])


def _make_dispatcher(db_uri: str, *, max_workers: int = 2) -> CutDispatcher:
    return CutDispatcher(
        studio_db_uri=db_uri,
        langgraph_db_uri=db_uri,
        repo_factory=lambda _c: MagicMock(),
        critic_fn=lambda **_k: {},
        post_process_fn=lambda **_k: {},
        max_workers=max_workers,
    )


@pytest.mark.db
def test_skip_locked_skips_in_flight_row_without_blocking(clean_db: str) -> None:
    with psycopg.connect(clean_db, autocommit=False) as setup_conn:
        ids = seed_minimal_project(setup_conn)
        with setup_conn.transaction():
            c1 = _insert_cut(
                setup_conn, project_id=ids["project_id"], episode_id=ids["episode_id"],
                scene_code="S01", cut_code="C001", seq_order=1,
            )
            c2 = _insert_cut(
                setup_conn, project_id=ids["project_id"], episode_id=ids["episode_id"],
                scene_code="S01", cut_code="C002", seq_order=2,
            )

    disp = _make_dispatcher(clean_db)
    with psycopg.connect(clean_db, autocommit=False) as lock_conn:
        with lock_conn.cursor() as cur:
            cur.execute("SELECT id FROM studio.cuts WHERE id = %s FOR UPDATE", (c1,))
            assert cur.fetchone() is not None

        with psycopg.connect(clean_db, autocommit=False) as worker_conn:
            claim = disp._claim_next_ready_cut(worker_conn)
            assert claim is not None
            assert str(claim["cut_id"]) == c2
        lock_conn.rollback()


@pytest.mark.db
def test_concurrent_workers_claim_unique_cuts(clean_db: str) -> None:
    with psycopg.connect(clean_db, autocommit=False) as conn:
        ids = seed_minimal_project(conn)
        with conn.transaction():
            expected = {
                _insert_cut(
                    conn, project_id=ids["project_id"], episode_id=ids["episode_id"],
                    scene_code="S01", cut_code=f"C00{i}", seq_order=i,
                )
                for i in range(1, 5)
            }

    def _claim_all() -> list[str]:
        disp = _make_dispatcher(clean_db)
        claimed: list[str] = []
        with psycopg.connect(clean_db, autocommit=False) as wconn:
            while True:
                row = disp._claim_next_ready_cut(wconn)
                if not row:
                    break
                claimed.append(str(row["cut_id"]))
        return claimed

    with ThreadPoolExecutor(max_workers=2) as pool:
        r1, r2 = list(pool.map(lambda _: _claim_all(), range(2)))

    combined = r1 + r2
    assert len(combined) == len(set(combined)) == 4
    assert set(combined) == expected


@pytest.mark.db
def test_sequential_match_last_frame_gating_and_priority(clean_db: str) -> None:
    with psycopg.connect(clean_db, autocommit=False) as conn:
        ids = seed_minimal_project(conn)
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO studio.assets (project_id, kind, s3_bucket, s3_key, sha256_hex, mime_type)
                    VALUES (%s, 'last_frame_extract', 'b', 'lf/c001.png', repeat('a', 64), 'image/png')
                    RETURNING id
                    """,
                    (ids["project_id"],),
                )
                lf_asset_id = str(cur.fetchone()[0])

            prev_id = _insert_cut(
                conn, project_id=ids["project_id"], episode_id=ids["episode_id"],
                scene_code="S02", cut_code="C001", seq_order=1, status="draft_review",
            )
            chain_id = _insert_cut(
                conn, project_id=ids["project_id"], episode_id=ids["episode_id"],
                scene_code="S02", cut_code="C002", seq_order=2,
                continuity="match_last_frame", prev_cut_id=prev_id,
            )
            indep_id = _insert_cut(
                conn, project_id=ids["project_id"], episode_id=ids["episode_id"],
                scene_code="S02", cut_code="C003", seq_order=0, continuity="independent",
            )

    disp = _make_dispatcher(clean_db)
    with psycopg.connect(clean_db, autocommit=False) as conn:
        first = disp._claim_next_ready_cut(conn)
        assert str(first["cut_id"]) == indep_id
        assert disp._claim_next_ready_cut(conn) is None

        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("UPDATE studio.cuts SET status = 'approved' WHERE id = %s", (prev_id,))
        assert disp._claim_next_ready_cut(conn) is None

        with conn.transaction():
            _insert_cut(
                conn, project_id=ids["project_id"], episode_id=ids["episode_id"],
                scene_code="S02", cut_code="C004", seq_order=0, continuity="independent",
            )
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE studio.cuts SET extracted_last_frame = %s WHERE id = %s",
                    (lf_asset_id, prev_id),
                )
        prioritized = disp._claim_next_ready_cut(conn)
        assert str(prioritized["cut_id"]) == chain_id
        assert str(prioritized["prev_last_frame_asset_id"]) == lf_asset_id


@pytest.mark.db
def test_stale_lease_reclaim_unique_resume_and_tick_priority(clean_db: str) -> None:
    with psycopg.connect(clean_db, autocommit=False) as conn:
        ids = seed_minimal_project(conn)
        with conn.transaction():
            expired_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            stale_cut = _insert_cut(
                conn,
                project_id=ids["project_id"],
                episode_id=ids["episode_id"],
                scene_code="S03",
                cut_code="C001",
                seq_order=1,
                claimed_by="crashed_worker",
                lease_expires_at=expired_at,
            )
            review_cut = _insert_cut(
                conn,
                project_id=ids["project_id"],
                episode_id=ids["episode_id"],
                scene_code="S03",
                cut_code="C002",
                seq_order=2,
                status="draft_review",
            )
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO studio.cut_resume_commands (project_id, cut_id, expected_gate, decision, reviewer_id)
                    VALUES (%s, %s, 'draft_human_gate', 'approve', 'director_01')
                    """,
                    (ids["project_id"], review_cut),
                )

        with pytest.raises(UniqueViolation):
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO studio.cut_resume_commands (project_id, cut_id, expected_gate, decision, reviewer_id)
                        VALUES (%s, %s, 'draft_human_gate', 'retry_video', 'director_01')
                        """,
                        (ids["project_id"], review_cut),
                    )

    disp = _make_dispatcher(clean_db, max_workers=1)
    calls: list[tuple[str, str]] = []
    disp._run_resume_cut = lambda claim: calls.append(("resume", str(claim["cut_id"])))
    disp._run_new_cut = lambda claim: calls.append(("new", str(claim["cut_id"])))

    assert disp.tick() == 1
    disp._executor.shutdown(wait=True)
    assert calls == [("resume", review_cut)]

    disp2 = _make_dispatcher(clean_db, max_workers=1)
    with psycopg.connect(clean_db, autocommit=False) as conn:
        reclaimed = disp2._claim_next_ready_cut(conn)
        assert str(reclaimed["cut_id"]) == stale_cut

