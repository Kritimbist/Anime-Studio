from __future__ import annotations

from contextlib import contextmanager
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from studio_engine.routers import (
    audio_master_router,
    bible_settei_router,
    projects_script_router,
    storyboard_jobs_router,
)


class _FakeCursor:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = responses
        self._last: Any = None
        self.rowcount = 1
        self.executed: list[tuple[str, Any]] = []

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self.executed.append((sql, params))
        if self._responses:
            self._last = self._responses.pop(0)

    def fetchone(self) -> Any:
        if isinstance(self._last, list):
            return self._last[0] if self._last else None
        return self._last

    def fetchall(self) -> list[Any]:
        if isinstance(self._last, list):
            return self._last
        return [self._last] if self._last is not None else []


class _FakeConn:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    @contextmanager
    def transaction(self):
        yield

    def cursor(self, row_factory: Any = None):
        del row_factory
        return self._cursor


class _FakePool:
    def __init__(self, responses: list[Any]) -> None:
        self.cursor = _FakeCursor(responses)

    @contextmanager
    def connection(self):
        yield _FakeConn(self.cursor)


class _FakeStore:
    bucket = "test-bucket"

    def __init__(self) -> None:
        self.uploaded: dict[str, bytes] = {}

    def upload_bytes(self, data: bytes, s3_key: str, content_type: str) -> str:
        del content_type
        self.uploaded[s3_key] = data
        return "0" * 64

    def presign_get_url(self, s3_key: str, expires_in: int = 3600) -> str:
        return f"mock://{self.bucket}/{s3_key}?exp={expires_in}"


def _make_test_app(responses: list[Any]) -> tuple[TestClient, _FakePool, _FakeStore]:
    app = FastAPI()
    app.include_router(projects_script_router)
    app.include_router(bible_settei_router)
    app.include_router(storyboard_jobs_router)
    app.include_router(audio_master_router)

    pool = _FakePool(responses)
    store = _FakeStore()

    class _Pools:
        studio_pool = pool

    app.state.pools = _Pools()
    app.state.store = store
    return TestClient(app), pool, store


@pytest.mark.unit
def test_system_status_endpoint() -> None:
    client, _pool, _store = _make_test_app([{"1": 1}, {"last_at": None}])
    resp = client.get("/api/system/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["db_ok"] is True
    assert body["minio_ok"] is True
    assert body["provider_backend"] == "mock"
    assert body["auto_retry_draft"] is False


@pytest.mark.unit
def test_create_project_validates_slug_and_seeds_bible() -> None:
    client, _pool, _store = _make_test_app([])
    bad = client.post("/api/projects", json={"title": "Bad", "slug": "INVALID SLUG!"})
    assert bad.status_code == 400

    client_ok, pool_ok, _ = _make_test_app([
        {
            "id": "p1",
            "slug": "rainy_rooftop",
            "title": "Rainy Rooftop",
            "target_aspect_ratio": "16:9",
            "target_fps": 24,
            "default_video_provider": "mock",
            "default_ep_budget_usd": 75.0,
            "created_at": "2026-12-30T00:00:00Z",
            "updated_at": "2026-12-30T00:00:00Z",
        }
    ])
    ok = client_ok.post("/api/projects", json={"title": "Rainy Rooftop", "slug": "rainy_rooftop"})
    assert ok.status_code == 201
    assert ok.json()["active_bible_version"] == 1
    assert any("project_bibles" in sql for sql, _ in pool_ok.cursor.executed)


@pytest.mark.unit
def test_upload_document_and_enqueue_scenes() -> None:
    client, _pool, store = _make_test_app([
        {"id": "p1"},
        {"id": "a1"},
        {"id": "d1", "filename": "ep1.md", "mime_type": "text/markdown", "created_at": "2026-12-30T00:00:00Z"},
        {"id": "c1", "chapter_index": 1, "title": "Chapter 1", "word_count": 3, "episode_id": None, "created_at": "2026-12-30T00:00:00Z"},
    ])
    resp = client.post(
        "/api/projects/demo/documents",
        files={"file": ("ep1.md", b"# Chapter 1\n\nRain falls softly.", "text/markdown")},
    )
    assert resp.status_code == 201
    assert len(store.uploaded) == 1
    assert len(resp.json()["chapters"]) == 1

    bad_ext = client.post(
        "/api/projects/demo/documents",
        files={"file": ("bad.pdf", b"%PDF", "application/pdf")},
    )
    assert bad_ext.status_code == 400


@pytest.mark.unit
def test_delete_cut_guard_and_launch() -> None:
    client_block, _p, _s = _make_test_app([{"status": "approved"}])
    res_block = client_block.delete("/api/cuts/cut-1")
    assert res_block.status_code == 409

    client_launch, _p2, _s2 = _make_test_app([[{"id": "cut-1"}, {"id": "cut-2"}]])
    res_launch = client_launch.post("/api/episodes/ep-1/launch", json={})
    assert res_launch.status_code == 200
    assert res_launch.json()["launched_count"] == 2


@pytest.mark.unit
def test_assemble_rejects_unapproved_when_not_partial() -> None:
    client, _p, _s = _make_test_app([
        {"id": "ep-1", "project_id": "p1"},
        [{"scene_code": "S01", "cut_code": "C001", "status": "draft"}],
    ])
    res = client.post(
        "/api/episodes/ep-1/assemble",
        json={"allow_partial": False, "lock_episode": True, "x264_threads": 4},
    )
    assert res.status_code == 409
    assert "S01-C001" in res.json()["detail"]

    res_bad = client.post(
        "/api/episodes/ep-1/assemble",
        json={"allow_partial": True, "lock_episode": True, "x264_threads": 4},
    )
    assert res_bad.status_code == 400

