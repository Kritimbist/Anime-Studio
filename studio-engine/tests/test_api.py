from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from studio_engine.api import create_app
from studio_engine.critic.gemini import MockCritic
from studio_engine.graph.studio_graph import build_cut_graph, run_or_resume_cut
from studio_engine.providers.mock import MockVideoProvider
from studio_engine.repo.memory import InMemoryStudioRepo

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "examples" / "rainy_rooftop_ep01_ekonte.json"


def _dummy_pp(**kwargs: Any) -> dict[str, Any]:
    ck = kwargs["cut_code_key"]
    return {
        "composited_asset_id": f"a_{ck}",
        "last_frame_asset_id": f"l_{ck}",
        "composited_s3_key": f"mock/comp/{ck}.mp4",
        "last_frame_s3_key": f"mock/last/{ck}.png",
    }


def test_review_api_health_gates_and_resume() -> None:
    raw = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
    repo = InMemoryStudioRepo()
    repo.seed_episode(
        project_id="proj-1",
        project_slug="rainy_rooftop_drama",
        episode_id="ep-1",
        episode_slug="ep01",
        bible={"palette_json": {}, "visual_rules_md": "Flat cel"},
    )
    thread_id = repo.seed_cut(
        cut_id="cut-14",
        project_id="proj-1",
        project_slug="rainy_rooftop_drama",
        episode_id="ep-1",
        episode_slug="ep01",
        shot_spec=raw["cuts"][0],
    )
    graph = build_cut_graph(MockVideoProvider(), repo, MockCritic(), _dummy_pp).compile(
        checkpointer=MemorySaver()
    )
    run_or_resume_cut(graph, thread_id, {"project_slug": "rainy_rooftop_drama", "cut_id": "cut-14"})

    client = TestClient(create_app(graph, repo))
    assert client.get("/health").json() == {"status": "ok"}

    gates = client.get("/gates").json()["gates"]
    assert len(gates) == 1
    assert gates[0]["thread_id"] == thread_id
    assert gates[0]["status"] == "keyframe_review"

    r1 = client.post(f"/gates/{thread_id}/resume", json={"decision": "approve", "reviewer_id": "dir"})
    assert r1.status_code == 200
    assert r1.json()["interrupted"] is True

    r2 = client.post(f"/gates/{thread_id}/resume", json={"decision": "approve", "reviewer_id": "dir"})
    assert r2.status_code == 200
    assert r2.json()["interrupted"] is False
    assert repo.cuts["cut-14"]["status"] == "approved"

