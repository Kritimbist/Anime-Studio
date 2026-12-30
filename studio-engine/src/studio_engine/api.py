from __future__ import annotations

from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from studio_engine.graph.studio_graph import run_or_resume_cut
from studio_engine.repo.base import StudioRepo


class ResumeRequest(BaseModel):
    decision: Literal["approve", "retry_video", "regen_keyframe", "route_kling_4_0", "abort"]
    reviewer_id: str = "director"
    prompt_delta: str = ""


def create_app(compiled_graph: Any, repo: StudioRepo) -> FastAPI:
    app = FastAPI(title="Anime Studio Engine Review API", version="0.1.0")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/gates")
    def list_pending_gates() -> dict[str, list[dict[str, Any]]]:
        cuts = repo.list_cuts_by_status(["keyframe_review", "draft_review"])
        return {
            "gates": [
                {
                    "cut_id": str(c["id"]),
                    "thread_id": c["langgraph_thread_id"],
                    "status": c["status"],
                    "active_model": c.get("active_model"),
                }
                for c in cuts
            ]
        }

    @app.post("/gates/{thread_id}/resume")
    def resume_gate(thread_id: str, body: ResumeRequest) -> dict[str, Any]:
        try:
            out = run_or_resume_cut(
                compiled_graph,
                thread_id=thread_id,
                resume_payload=body.model_dump(),
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        interrupted = "__interrupt__" in out
        return {
            "thread_id": thread_id,
            "interrupted": interrupted,
            "state": {k: v for k, v in out.items() if k != "__interrupt__"},
        }

    return app

