from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import MemorySaver

from studio_engine.critic.gemini import MockCritic
from studio_engine.dispatcher import EpisodeDispatcher, find_expiring_drafts
from studio_engine.graph.studio_graph import build_cut_graph, run_or_resume_cut
from studio_engine.providers.mock import MockVideoProvider
from studio_engine.repo.memory import InMemoryStudioRepo

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "examples" / "rainy_rooftop_ep01_ekonte.json"


def _dummy_post_process(
    *,
    project_id: str,
    project_slug: str,
    episode_slug: str,
    cut_code_key: str,
    input_s3_key: str,
    post_cfg: dict[str, Any],
) -> dict[str, Any]:
    _ = (project_id, project_slug, episode_slug, input_s3_key, post_cfg)
    return {
        "composited_asset_id": f"asset_comp_{cut_code_key}",
        "last_frame_asset_id": f"asset_last_{cut_code_key}",
        "composited_s3_key": f"mock/comp/{cut_code_key}.mp4",
        "last_frame_s3_key": f"mock/last/{cut_code_key}.png",
    }


def _seed(budget_cap_usd: float = 75.0) -> tuple[InMemoryStudioRepo, str, str]:
    raw = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
    repo = InMemoryStudioRepo()
    repo.seed_episode(
        project_id="proj-1",
        project_slug="rainy_rooftop_drama",
        episode_id="ep-1",
        episode_slug="ep01",
        bible={"palette_json": {}, "visual_rules_md": "Flat cel"},
        budget_cap_usd=budget_cap_usd,
    )
    t1 = repo.seed_cut(
        cut_id="cut-14",
        project_id="proj-1",
        project_slug="rainy_rooftop_drama",
        episode_id="ep-1",
        episode_slug="ep01",
        shot_spec=raw["cuts"][0],
    )
    t2 = repo.seed_cut(
        cut_id="cut-15",
        project_id="proj-1",
        project_slug="rainy_rooftop_drama",
        episode_id="ep-1",
        episode_slug="ep01",
        shot_spec=raw["cuts"][1],
        prev_cut_id="cut-14",
    )
    return repo, t1, t2


def test_happy_path_interrupt_resume_and_dispatcher() -> None:
    repo, t1, t2 = _seed()
    provider = MockVideoProvider()
    critic = MockCritic()
    graph = build_cut_graph(provider, repo, critic, _dummy_post_process).compile(
        checkpointer=MemorySaver()
    )

    # Before cut-14 is approved, only cut-14 is ready
    ready = EpisodeDispatcher(repo, graph).select_ready_cuts()
    assert [c["id"] for c in ready] == ["cut-14"]

    out = run_or_resume_cut(graph, t1, {"project_slug": "rainy_rooftop_drama", "cut_id": "cut-14"})
    assert "__interrupt__" in out
    assert repo.cuts["cut-14"]["status"] == "keyframe_review"

    out = run_or_resume_cut(graph, t1, resume_payload={"decision": "approve", "reviewer_id": "dir"})
    assert "__interrupt__" in out
    assert repo.cuts["cut-14"]["status"] == "draft_review"

    out = run_or_resume_cut(graph, t1, resume_payload={"decision": "approve", "reviewer_id": "dir"})
    assert "__interrupt__" not in out
    assert repo.cuts["cut-14"]["status"] == "approved"
    assert out["extracted_last_frame_s3"] == "mock/last/S02-C014.png"

    # Now downstream chained cut-15 unlocks
    ready_after = EpisodeDispatcher(repo, graph).select_ready_cuts()
    assert [c["id"] for c in ready_after] == ["cut-15"]
    assert t2 == "rainy_rooftop_drama:ep01:S02-C015"


def test_default_zero_auto_retry_on_critic_drift() -> None:
    repo, t1, _ = _seed()
    provider = MockVideoProvider()
    retry_verdict = {
        "decision": "retry_video",
        "defect_origin": "motion",
        "drift_score": 0.40,
        "dimension_scores": {k: 0.40 for k in ["identity_settei", "outfit_prop", "anatomy_temporal", "style_palette", "keyframe_lock"]},
        "anchor_checks": [],
        "findings": [],
        "triggered_fallbacks": [],
        "patch_prompt_delta": "Lock watch lid closed until 3.5s.",
        "summary": "Premature watch open.",
    }
    critic = MockCritic([retry_verdict])
    graph = build_cut_graph(provider, repo, critic, _dummy_post_process, auto_retry_draft=False).compile(
        checkpointer=MemorySaver()
    )

    run_or_resume_cut(graph, t1, {"project_slug": "rainy_rooftop_drama", "cut_id": "cut-14"})
    out = run_or_resume_cut(graph, t1, resume_payload={"decision": "approve"})

    # Pauses at draft_human_gate after exactly 1 draft call (0 auto video re-rolls)
    assert "__interrupt__" in out
    assert repo.cuts["cut-14"]["status"] == "draft_review"
    assert sum(1 for c in provider.calls if c["op"] == "submit_draft_480p") == 1


def test_opt_in_auto_retry_draft_retries_before_human_gate() -> None:
    repo, t1, _ = _seed()
    provider = MockVideoProvider()
    retry_verdict = {
        "decision": "retry_video",
        "defect_origin": "motion",
        "drift_score": 0.40,
        "dimension_scores": {k: 0.40 for k in ["identity_settei", "outfit_prop", "anatomy_temporal", "style_palette", "keyframe_lock"]},
        "anchor_checks": [],
        "findings": [],
        "triggered_fallbacks": [],
        "patch_prompt_delta": "Lock watch lid closed until 3.5s.",
        "summary": "Premature watch open.",
    }
    critic = MockCritic([retry_verdict])  # second call defaults to approve
    graph = build_cut_graph(provider, repo, critic, _dummy_post_process, auto_retry_draft=True).compile(
        checkpointer=MemorySaver()
    )

    run_or_resume_cut(graph, t1, {"project_slug": "rainy_rooftop_drama", "cut_id": "cut-14"})
    out = run_or_resume_cut(graph, t1, resume_payload={"decision": "approve"})

    assert "__interrupt__" in out
    assert sum(1 for c in provider.calls if c["op"] == "submit_draft_480p") == 2


def test_fallback_routing_to_kling_4_0() -> None:
    repo, t1, _ = _seed()
    provider = MockVideoProvider()
    critic = MockCritic()
    graph = build_cut_graph(provider, repo, critic, _dummy_post_process).compile(
        checkpointer=MemorySaver()
    )

    run_or_resume_cut(graph, t1, {"project_slug": "rainy_rooftop_drama", "cut_id": "cut-14"})
    run_or_resume_cut(graph, t1, resume_payload={"decision": "approve"})
    out = run_or_resume_cut(graph, t1, resume_payload={"decision": "route_kling_4_0"})

    assert "__interrupt__" in out
    assert out["active_model"] == "kling_4_0"
    assert repo.cuts["cut-14"]["active_model"] == "kling_4_0"


def test_expired_draft_regenerates_before_final_and_expiring_query() -> None:
    repo, t1, _ = _seed()
    provider = MockVideoProvider()
    critic = MockCritic()
    graph = build_cut_graph(provider, repo, critic, _dummy_post_process).compile(
        checkpointer=MemorySaver()
    )
    cfg = {"configurable": {"thread_id": t1}}

    run_or_resume_cut(graph, t1, {"project_slug": "rainy_rooftop_drama", "cut_id": "cut-14"})
    run_or_resume_cut(graph, t1, resume_payload={"decision": "approve"})

    # Force draft expiry inside the 6h safety buffer
    soon = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    graph.update_state(cfg, {"draft_expires_at": soon})
    job_id = repo.cuts["cut-14"]["active_draft_job_id"]
    repo.jobs[job_id]["draft_expires_at"] = soon

    assert len(find_expiring_drafts(repo, within_hours=48)) == 1

    out = run_or_resume_cut(graph, t1, resume_payload={"decision": "approve"})
    assert "__interrupt__" in out
    assert sum(1 for c in provider.calls if c["op"] == "submit_draft_480p") == 2


def test_budget_exceeded_escalates_safely() -> None:
    repo, t1, _ = _seed(budget_cap_usd=0.10)
    provider = MockVideoProvider()
    critic = MockCritic()
    graph = build_cut_graph(provider, repo, critic, _dummy_post_process).compile(
        checkpointer=MemorySaver()
    )

    run_or_resume_cut(graph, t1, {"project_slug": "rainy_rooftop_drama", "cut_id": "cut-14"})
    out = run_or_resume_cut(graph, t1, resume_payload={"decision": "approve"})

    assert "__interrupt__" not in out
    assert out["preflight_status"] == "budget_exceeded"
    assert repo.cuts["cut-14"]["status"] == "needs_human_fix"
    assert sum(1 for c in provider.calls if c["op"] == "submit_draft_480p") == 0

