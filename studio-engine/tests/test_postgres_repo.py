from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import psycopg
import pytest

from studio_engine.repo.postgres import DuplicateActiveJobError, PostgresStudioRepo
from tests.conftest import seed_minimal_project


def _seed_cut_with_settei(conn: psycopg.Connection, *, slug: str = "rainy_rooftop_drama") -> dict[str, str]:
    ids = seed_minimal_project(conn, slug=slug)
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO studio.assets (project_id, kind, s3_bucket, s3_key, sha256_hex, mime_type)
                VALUES
                  (%s, 'style_plate', 'anime-studio-test', %s, repeat('1', 64), 'image/png'),
                  (%s, 'char_turnaround', 'anime-studio-test', %s, repeat('2', 64), 'image/png')
                RETURNING id
                """,
                (
                    ids["project_id"], f"projects/{slug}/bible/style.png",
                    ids["project_id"], f"projects/{slug}/settei/chr01.png",
                ),
            )
            style_id, char_asset_id = (str(r[0]) for r in cur.fetchall())
            cur.execute(
                "UPDATE studio.project_bibles SET style_plate_asset_id = %s WHERE id = %s",
                (style_id, ids["bible_id"]),
            )
            cur.execute(
                """
                INSERT INTO studio.settei_entities (project_id, kind, entity_code, display_name)
                VALUES (%s, 'character', 'CHR-01', 'Protagonist') RETURNING id
                """,
                (ids["project_id"],),
            )
            ent_id = str(cur.fetchone()[0])
            cur.execute(
                """
                INSERT INTO studio.settei_entity_assets (project_id, entity_id, asset_id, role, sort_order)
                VALUES (%s, %s, %s, 'front', 0)
                """,
                (ids["project_id"], ent_id, char_asset_id),
            )
            cur.execute(
                """
                INSERT INTO studio.cuts (
                  project_id, episode_id, scene_code, cut_code, seq_order,
                  shot_spec_json, langgraph_thread_id
                )
                VALUES (%s, %s, 'S02', 'C014', 1, '{"duration_sec": 10}'::jsonb, %s)
                RETURNING id
                """,
                (ids["project_id"], ids["episode_id"], f"{slug}:ep01:S02-C014"),
            )
            ids["cut_id"] = str(cur.fetchone()[0])
    return ids


@pytest.mark.db
def test_load_cut_bundle_enforces_project_isolation(clean_db: str) -> None:
    with psycopg.connect(clean_db, autocommit=False) as conn:
        ids = _seed_cut_with_settei(conn, slug="show_alpha")
        repo = PostgresStudioRepo(conn, s3_bucket="anime-studio-test")

        bundle = repo.load_cut_bundle("show_alpha", ids["cut_id"])
        assert bundle["bible"]["style_plate_s3_key"] == "projects/show_alpha/bible/style.png"
        assert bundle["bible"]["entity_assets"] == {"CHR-01": ["projects/show_alpha/settei/chr01.png"]}
        assert bundle["shot_spec"] == {"duration_sec": 10}

        with pytest.raises(LookupError):
            repo.load_cut_bundle("show_beta", ids["cut_id"])


@pytest.mark.db
def test_reserve_budget_concurrent_contention(clean_db: str) -> None:
    with psycopg.connect(clean_db, autocommit=False) as conn:
        ids = _seed_cut_with_settei(conn)

    def _try_reserve(_idx: int) -> bool:
        with psycopg.connect(clean_db, autocommit=False) as wconn:
            return PostgresStudioRepo(wconn).reserve_budget(ids["episode_id"], 30.00)

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(_try_reserve, range(5)))

    assert results.count(True) == 3
    assert results.count(False) == 2

    with psycopg.connect(clean_db, autocommit=False) as conn:
        budget = PostgresStudioRepo(conn).get_episode_budget(ids["episode_id"])
        assert budget["spent_usd"] == Decimal("90.0000")
        assert budget["remaining_usd"] == Decimal("10.0000")


@pytest.mark.db
def test_job_lifecycle_reconciliation_dedupe_and_refund(clean_db: str) -> None:
    with psycopg.connect(clean_db, autocommit=False) as conn:
        ids = _seed_cut_with_settei(conn)
        repo = PostgresStudioRepo(conn, s3_bucket="anime-studio-test")

        assert repo.reserve_budget(ids["episode_id"], 1.00) is True
        task_a = "mock|kling-4.5-preview|draft_480p|rainy_rooftop_drama|ep01|S02-C014|rem_a"
        task_b = "mock|kling-4.5-preview|draft_480p|rainy_rooftop_drama|ep01|S02-C014|rem_b"
        p_hash = hashlib.sha256(b"prompt-v1").hexdigest()

        job_id = repo.record_job_submitted({
            "cut_id": ids["cut_id"],
            "episode_id": ids["episode_id"],
            "job_stage": "draft_480p",
            "provider_task_id": task_a,
            "prompt_hash": p_hash,
            "compiled_prompt": "prompt-v1",
            "estimated_cost_usd": 1.00,
        })
        assert repo.record_job_submitted({
            "cut_id": ids["cut_id"],
            "episode_id": ids["episode_id"],
            "job_stage": "draft_480p",
            "provider_task_id": task_a,
            "prompt_hash": p_hash,
            "estimated_cost_usd": 1.00,
        }) == job_id

        with pytest.raises(DuplicateActiveJobError):
            repo.record_job_submitted({
                "cut_id": ids["cut_id"],
                "episode_id": ids["episode_id"],
                "job_stage": "draft_480p",
                "provider_task_id": task_b,
                "prompt_hash": p_hash,
                "estimated_cost_usd": 1.00,
            })

        vid_sha = "a" * 64
        repo.record_job_completed(job_id, {
            "s3_key": "projects/rainy_rooftop_drama/episodes/ep01/draft_480p/c14.mp4",
            "sha256_hex": vid_sha,
            "mime_type": "video/mp4",
            "draft_id": "draft_rem_a",
            "draft_expires_at": None,
            "actual_cost_usd": 0.66,
        })
        repo.record_job_completed(job_id, {"actual_cost_usd": 0.66})
        assert repo.get_episode_budget(ids["episode_id"])["spent_usd"] == Decimal("0.6600")

        assert repo.reserve_budget(ids["episode_id"], 2.46) is True
        fail_job_id = repo.record_job_submitted({
            "cut_id": ids["cut_id"],
            "episode_id": ids["episode_id"],
            "job_stage": "final_1080p",
            "provider_task_id": "mock|kling-4.5-preview|final_1080p|rainy_rooftop_drama|ep01|S02-C014|rem_f",
            "estimated_cost_usd": 2.46,
        })
        repo.record_job_failed(fail_job_id, "gateway timeout")
        repo.record_job_failed(fail_job_id, "duplicate signal")
        assert repo.get_episode_budget(ids["episode_id"])["spent_usd"] == Decimal("0.6600")

        rev_id = repo.record_review(ids["cut_id"], {
            "generation_job_id": job_id,
            "gate": "draft_critic",
            "reviewer_type": "vision_llm",
            "reviewer_id": "vision-qc-v1",
            "decision": "approve",
            "drift_score": 0.1426,
            "findings": ["[INFO][t=1.5s] Clean cuff line."],
        })
        assert rev_id
        repo.set_cut_status(ids["cut_id"], "draft_review", draft_attempts=1)
        with pytest.raises(ValueError, match="Disallowed update column"):
            repo.set_cut_status(ids["cut_id"], "draft_review", project_id=ids["project_id"])

