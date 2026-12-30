from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from studio_engine.providers.base import VideoProvider
from studio_engine.repo.base import StudioRepo


class CutState(TypedDict, total=False):
    project_id: str
    project_slug: str
    episode_id: str
    episode_slug: str
    cut_id: str
    cut_code_key: str
    shot_spec: dict[str, Any]
    bible: dict[str, Any]
    prev_last_frame_s3: str | None

    active_model: Literal["kling_4_5_preview", "kling_4_0"]
    start_frame_s3: str | None
    end_frame_s3: str | None
    keyframe_attempts: int
    max_keyframe_attempts: int

    draft_job_id: str | None
    provider_draft_id: str | None
    draft_s3_key: str | None
    draft_expires_at: str | None  # ISO-8601 UTC
    draft_attempts: int
    max_draft_attempts: int

    prompt_delta: str
    critic_decision: Literal["approve", "retry_video", "regen_keyframe", "route_kling_4_0", "exhausted"]
    critic_drift_score: float
    critic_findings: list[str]

    human_decision: Literal["approve", "retry_video", "regen_keyframe", "route_kling_4_0", "abort"]
    preflight_status: Literal["ok", "draft_expired", "budget_exceeded"]
    final_s3_key: str | None
    composited_s3_key: str | None
    extracted_last_frame_s3: str | None


DRAFT_EXPIRY_SAFETY_BUFFER = timedelta(hours=6)


def estimate_cost_usd(duration_sec: float, stage: Literal["draft_480p", "final_1080p"]) -> float:
    # Conservative upper-bound rates based on Dec 2026 published preview ranges
    rate = 0.066 if stage == "draft_480p" else 0.246
    return round(duration_sec * rate, 4)


def build_cut_graph(
    provider: VideoProvider,
    repo: StudioRepo,
    critic_fn: Callable[..., dict[str, Any]],
    post_process_fn: Callable[..., dict[str, Any]],
    *,
    render_2d_fn: Callable[..., dict[str, Any]] | None = None,
    auto_retry_draft: bool = False,
) -> StateGraph:
    """
    Builds the single-cut LangGraph state machine.

    auto_retry_draft=False (default) enforces kling-credit-guard strictly:
    critic_eval_draft ALWAYS routes to gate_draft_approval so a human decides
    before any paid video re-roll fires.
    """

    def load_context(state: CutState) -> dict[str, Any]:
        bundle = repo.load_cut_bundle(state["project_slug"], state["cut_id"])
        spec = bundle["shot_spec"]
        return {
            "project_id": bundle.get("project_id", ""),
            "episode_id": bundle["episode_id"],
            "episode_slug": bundle.get("episode_slug", ""),
            "cut_code_key": bundle.get("cut_code_key", f"{spec['scene_code']}-{spec['cut_code']}"),
            "shot_spec": spec,
            "bible": bundle["bible"],
            "prev_last_frame_s3": bundle.get("prev_last_frame_s3"),
            "active_model": bundle.get("active_model", "kling_4_5_preview"),
            "keyframe_attempts": bundle.get("keyframe_attempts", 0),
            "max_keyframe_attempts": bundle.get("max_keyframe_attempts", 3),
            "draft_attempts": bundle.get("draft_attempts", 0),
            "max_draft_attempts": bundle.get("max_draft_attempts", 3),
            "prompt_delta": state.get("prompt_delta", ""),
        }

    def generate_keyframes(state: CutState) -> dict[str, Any]:
        spec = state["shot_spec"]
        inherit = bool(
            spec.get("continuity", {}).get("inherit_last_frame_as_start")
            and state.get("prev_last_frame_s3")
        )
        repo.set_cut_status(state["cut_id"], "keyframe_gen")

        kf = provider.generate_keyframes(
            spec=spec,
            refs={
                "bible": state["bible"],
                "inherit_start_s3": state.get("prev_last_frame_s3") if inherit else None,
            },
            delta=state.get("prompt_delta", ""),
        )
        attempts = state.get("keyframe_attempts", 0) + 1
        repo.set_cut_status(state["cut_id"], "keyframe_review", keyframe_attempts=attempts)
        return {
            "start_frame_s3": state["prev_last_frame_s3"] if inherit else kf["start_s3_key"],
            "end_frame_s3": kf.get("end_s3_key"),
            "keyframe_attempts": attempts,
        }

    def gate_keyframe_approval(state: CutState) -> dict[str, Any]:
        # Pure interrupt node: zero API calls or DB writes above interrupt()
        resp = interrupt(
            {
                "gate": "keyframe_gate",
                "cut_id": state["cut_id"],
                "start_frame_s3": state.get("start_frame_s3"),
                "end_frame_s3": state.get("end_frame_s3"),
                "allowed_decisions": ["approve", "regen_keyframe", "abort"],
            }
        )
        decision = resp["decision"]
        note = resp.get("prompt_delta", state.get("prompt_delta", ""))
        repo.record_review(
            state["cut_id"],
            {
                "gate": "keyframe_gate",
                "reviewer_type": "human",
                "reviewer_id": resp.get("reviewer_id", "director"),
                "decision": decision,
                "patch_prompt_delta": note,
            },
        )
        return {"human_decision": decision, "prompt_delta": note}

    def generate_draft_480p(state: CutState) -> dict[str, Any]:
        spec = state["shot_spec"]
        est = estimate_cost_usd(spec["duration_sec"], "draft_480p")
        if not repo.reserve_budget(state["episode_id"], est):
            return {"preflight_status": "budget_exceeded"}

        repo.set_cut_status(state["cut_id"], "draft_gen")
        submitted = provider.submit_draft_480p(
            model=state["active_model"],
            spec=spec,
            frames={"start": state["start_frame_s3"], "end": state.get("end_frame_s3")},
            delta=state.get("prompt_delta", ""),
        )
        # Persist provider_task_id BEFORE polling so crashes do not re-submit & double-bill
        job_id = repo.record_job_submitted(
            {
                "cut_id": state["cut_id"],
                "episode_id": state["episode_id"],
                "job_stage": "fallback_4_0" if state["active_model"] == "kling_4_0" else "draft_480p",
                "model_name": "kling-4.0" if state["active_model"] == "kling_4_0" else "kling-4.5-preview",
                "provider_task_id": submitted["task_id"],
                "estimated_cost_usd": est,
            }
        )

        result = provider.poll_until_done(submitted["task_id"], interval_sec=15)
        expires_at = (
            (datetime.now(timezone.utc) + timedelta(days=14)).isoformat()
            if state["active_model"] == "kling_4_5_preview"
            else None
        )
        repo.record_job_completed(job_id, {**result, "draft_expires_at": expires_at})

        attempts = state.get("draft_attempts", 0) + 1
        repo.set_cut_status(
            state["cut_id"],
            "critic_eval",
            draft_attempts=attempts,
            active_draft_job_id=job_id,
        )
        return {
            "preflight_status": "ok",
            "draft_job_id": job_id,
            "provider_draft_id": result.get("draft_id"),
            "draft_s3_key": result["s3_key"],
            "draft_expires_at": expires_at,
            "draft_attempts": attempts,
        }

    def critic_eval_draft(state: CutState) -> dict[str, Any]:
        verdict = critic_fn(
            draft_s3_key=state["draft_s3_key"],
            spec=state["shot_spec"],
            bible=state["bible"],
            start_frame_s3=state["start_frame_s3"],
        )
        repo.record_review(
            state["cut_id"],
            {
                "gate": "draft_critic",
                "generation_job_id": state["draft_job_id"],
                "reviewer_type": "vision_llm",
                "reviewer_id": verdict["model"],
                "decision": verdict["decision"],
                "drift_score": verdict["drift_score"],
                "findings_json": verdict.get("findings_structured", verdict["findings"]),
                "patch_prompt_delta": verdict.get("patch_prompt_delta", ""),
            },
        )

        decision = verdict["decision"]
        if decision == "retry_video" and state["draft_attempts"] >= state["max_draft_attempts"]:
            decision = "exhausted"
        if decision == "regen_keyframe" and state["keyframe_attempts"] >= state["max_keyframe_attempts"]:
            decision = "exhausted"
        if decision == "route_kling_4_0" and state["active_model"] == "kling_4_0":
            decision = "exhausted"

        merged_delta = (
            f"{state.get('prompt_delta', '')}\n{verdict.get('patch_prompt_delta', '')}".strip()
        )
        if not auto_retry_draft or decision in {"approve", "exhausted"}:
            # Set status BEFORE entering the pure interrupt node
            repo.set_cut_status(state["cut_id"], "draft_review")

        return {
            "critic_decision": decision,
            "critic_drift_score": verdict["drift_score"],
            "critic_findings": verdict["findings"],
            "prompt_delta": merged_delta if decision != "approve" else state.get("prompt_delta", ""),
        }

    def switch_to_kling_4_0(state: CutState) -> dict[str, Any]:
        repo.set_cut_status(state["cut_id"], "draft_gen", active_model="kling_4_0")
        return {"active_model": "kling_4_0", "draft_attempts": 0}

    def gate_draft_approval(state: CutState) -> dict[str, Any]:
        # Pure interrupt node: zero API calls or DB writes above interrupt()
        spec = state["shot_spec"]
        resp = interrupt(
            {
                "gate": "draft_human_gate",
                "cut_id": state["cut_id"],
                "active_model": state["active_model"],
                "draft_s3_key": state.get("draft_s3_key"),
                "draft_expires_at": state.get("draft_expires_at"),
                "critic_decision": state.get("critic_decision"),
                "critic_drift_score": state.get("critic_drift_score"),
                "critic_findings": state.get("critic_findings", []),
                "estimated_final_usd": estimate_cost_usd(spec["duration_sec"], "final_1080p"),
                "allowed_decisions": [
                    "approve",
                    "retry_video",
                    "regen_keyframe",
                    "route_kling_4_0",
                    "abort",
                ],
            }
        )
        decision = resp["decision"]
        note = resp.get("prompt_delta", state.get("prompt_delta", ""))
        repo.record_review(
            state["cut_id"],
            {
                "gate": "draft_human_gate",
                "generation_job_id": state.get("draft_job_id"),
                "reviewer_type": "human",
                "reviewer_id": resp.get("reviewer_id", "director"),
                "decision": decision,
                "patch_prompt_delta": note,
            },
        )
        return {"human_decision": decision, "prompt_delta": note}

    def preflight_final_upgrade(state: CutState) -> dict[str, Any]:
        # 1. Check 14-day draft_id expiry with 6h safety buffer on Kling 4.5 Preview
        if state["active_model"] == "kling_4_5_preview":
            exp_iso = state.get("draft_expires_at")
            if not exp_iso or not state.get("provider_draft_id"):
                repo.set_cut_status(state["cut_id"], "expired_draft")
                return {"preflight_status": "draft_expired"}
            exp_dt = datetime.fromisoformat(exp_iso)
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            if exp_dt - DRAFT_EXPIRY_SAFETY_BUFFER <= datetime.now(timezone.utc):
                repo.set_cut_status(state["cut_id"], "expired_draft")
                return {"preflight_status": "draft_expired"}

        # 2. Check & reserve separate 1080p conversion budget
        est_final = estimate_cost_usd(state["shot_spec"]["duration_sec"], "final_1080p")
        if not repo.reserve_budget(state["episode_id"], est_final):
            return {"preflight_status": "budget_exceeded"}
        return {"preflight_status": "ok"}

    def generate_final_1080p(state: CutState) -> dict[str, Any]:
        repo.set_cut_status(state["cut_id"], "final_gen")
        spec = state["shot_spec"]
        submitted = provider.submit_final_1080p(
            model=state["active_model"],
            draft_handle=state.get("provider_draft_id"),
            spec=spec,
            frames={"start": state["start_frame_s3"], "end": state.get("end_frame_s3")},
            delta=state.get("prompt_delta", ""),
        )
        job_id = repo.record_job_submitted(
            {
                "cut_id": state["cut_id"],
                "episode_id": state["episode_id"],
                "job_stage": "final_1080p",
                "model_name": "kling-4.0" if state["active_model"] == "kling_4_0" else "kling-4.5-preview",
                "source_draft_job_id": state.get("draft_job_id"),
                "provider_task_id": submitted["task_id"],
                "estimated_cost_usd": estimate_cost_usd(spec["duration_sec"], "final_1080p"),
            }
        )
        result = provider.poll_until_done(submitted["task_id"], interval_sec=20)
        repo.record_job_completed(job_id, result)
        return {"final_s3_key": result["s3_key"]}

    def post_process_cut(state: CutState) -> dict[str, Any]:
        repo.set_cut_status(state["cut_id"], "post_process")
        out = post_process_fn(
            project_id=state["project_id"],
            project_slug=state["project_slug"],
            episode_slug=state["episode_slug"],
            cut_code_key=state["cut_code_key"],
            input_s3_key=state["final_s3_key"],
            post_cfg=state["shot_spec"]["post_process"],
        )
        repo.set_cut_status(
            state["cut_id"],
            "approved",
            composited_asset_id=out["composited_asset_id"],
            extracted_last_frame=out["last_frame_asset_id"],
        )
        return {
            "composited_s3_key": out["composited_s3_key"],
            "extracted_last_frame_s3": out["last_frame_s3_key"],
        }

    def render_2d_motion(state: CutState) -> dict[str, Any]:
        if render_2d_fn is None:
            raise RuntimeError("render_2d_fn is required for still_ken_burns / parallax_2_5d cuts")
        spec = state["shot_spec"]
        routing = spec.get("routing", {})
        render_mode = routing.get("render_mode", "still_ken_burns")
        motion_cfg = routing.get("motion_2d") or {}
        repo.set_cut_status(state["cut_id"], "post_process")
        out = render_2d_fn(
            render_mode=render_mode,
            start_frame_s3=state["start_frame_s3"],
            duration_sec=float(spec["duration_sec"]),
            motion_cfg=motion_cfg,
            project_id=state["project_id"],
            project_slug=state["project_slug"],
            episode_slug=state["episode_slug"],
            cut_code_key=state["cut_code_key"],
        )
        repo.set_cut_status(
            state["cut_id"],
            "approved",
            composited_asset_id=out["composited_asset_id"],
            extracted_last_frame=out["last_frame_asset_id"],
        )
        return {
            "composited_s3_key": out["composited_s3_key"],
            "extracted_last_frame_s3": out["last_frame_s3_key"],
        }

    def escalate_human(state: CutState) -> dict[str, Any]:
        repo.set_cut_status(state["cut_id"], "needs_human_fix")
        return {}

    # ---------------- Routers ----------------
    def route_after_kf_gate(state: CutState) -> str:
        decision = state["human_decision"]
        if decision == "approve":
            render_mode = state["shot_spec"].get("routing", {}).get("render_mode", "kling_video")
            if render_mode in {"still_ken_burns", "parallax_2_5d"} and render_2d_fn is not None:
                return "render_2d_motion"
            return "generate_draft_480p"
        return {
            "regen_keyframe": "generate_keyframes",
            "abort": "escalate_human",
        }[decision]

    def route_after_draft_gen(state: CutState) -> str:
        return "escalate_human" if state.get("preflight_status") == "budget_exceeded" else "critic_eval_draft"

    def route_after_critic(state: CutState) -> str:
        if not auto_retry_draft:
            return "gate_draft_approval"
        return {
            "approve": "gate_draft_approval",
            "exhausted": "gate_draft_approval",
            "retry_video": "generate_draft_480p",
            "regen_keyframe": "generate_keyframes",
            "route_kling_4_0": "switch_to_kling_4_0",
        }[state["critic_decision"]]

    def route_after_draft_gate(state: CutState) -> str:
        return {
            "approve": "preflight_final_upgrade",
            "retry_video": "generate_draft_480p",
            "regen_keyframe": "generate_keyframes",
            "route_kling_4_0": "switch_to_kling_4_0",
            "abort": "escalate_human",
        }[state["human_decision"]]

    def route_after_preflight(state: CutState) -> str:
        status = state.get("preflight_status")
        if status == "draft_expired":
            return "generate_draft_480p"
        if status == "budget_exceeded":
            return "escalate_human"
        return "generate_final_1080p"

    # ---------------- Wire Graph ----------------
    builder = StateGraph(CutState)
    for name, fn in [
        ("load_context", load_context),
        ("generate_keyframes", generate_keyframes),
        ("gate_keyframe_approval", gate_keyframe_approval),
        ("generate_draft_480p", generate_draft_480p),
        ("critic_eval_draft", critic_eval_draft),
        ("switch_to_kling_4_0", switch_to_kling_4_0),
        ("gate_draft_approval", gate_draft_approval),
        ("preflight_final_upgrade", preflight_final_upgrade),
        ("generate_final_1080p", generate_final_1080p),
        ("post_process_cut", post_process_cut),
        ("render_2d_motion", render_2d_motion),
        ("escalate_human", escalate_human),
    ]:
        builder.add_node(name, fn)

    builder.add_edge(START, "load_context")
    builder.add_edge("load_context", "generate_keyframes")
    builder.add_edge("generate_keyframes", "gate_keyframe_approval")
    builder.add_conditional_edges("gate_keyframe_approval", route_after_kf_gate)
    builder.add_conditional_edges("generate_draft_480p", route_after_draft_gen)
    builder.add_conditional_edges("critic_eval_draft", route_after_critic)
    builder.add_edge("switch_to_kling_4_0", "generate_draft_480p")
    builder.add_conditional_edges("gate_draft_approval", route_after_draft_gate)
    builder.add_conditional_edges("preflight_final_upgrade", route_after_preflight)
    builder.add_edge("generate_final_1080p", "post_process_cut")
    builder.add_edge("post_process_cut", END)
    builder.add_edge("render_2d_motion", END)
    builder.add_edge("escalate_human", END)

    return builder


def run_or_resume_cut(
    compiled_graph: Any,
    thread_id: str,
    initial_input: dict[str, Any] | None = None,
    resume_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    config = {"configurable": {"thread_id": thread_id}}
    if resume_payload is not None:
        return compiled_graph.invoke(Command(resume=resume_payload), config=config)
    return compiled_graph.invoke(initial_input or {}, config=config)

