from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from studio_engine.api_main import _compute_hours_left, app


def test_api_main_routes_registered() -> None:
    paths = {route.path for route in app.routes}
    assert "/api/health" in paths
    assert "/api/projects" in paths
    assert "/api/projects/{project_slug}/episodes" in paths
    assert "/api/episodes/{episode_id}/cuts" in paths
    assert "/api/cuts/{cut_id}" in paths
    assert "/api/cuts/{cut_id}/resume" in paths
    assert "/api/webhooks/fal" in paths


def test_api_main_rejects_disallowed_gate_decision() -> None:
    client = TestClient(app)
    resp = client.post(
        "/api/cuts/cut-123/resume",
        json={
            "expected_gate": "keyframe_gate",
            "decision": "route_kling_4_0",
            "reviewer_id": "director_01",
        },
    )
    assert resp.status_code == 400
    assert "not allowed" in resp.json()["detail"]


def test_compute_hours_left() -> None:
    assert _compute_hours_left(None) is None
    soon = datetime.now(timezone.utc) + timedelta(hours=12)
    hours = _compute_hours_left(soon)
    assert hours is not None and 11.5 <= hours <= 12.5

