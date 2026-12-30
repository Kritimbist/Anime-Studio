from __future__ import annotations

import json
from pathlib import Path

import typer

from studio_engine.config import Settings
from studio_engine.dispatcher import EpisodeDispatcher, find_expiring_drafts
from studio_engine.repo.postgres import PostgresStudioRepo
from studio_engine.schemas.ekonte import EKonteDocument, validate_ekonte_document

app = typer.Typer(name="studio-engine", help="Reusable AI-native Anime Studio engine CLI.")


@app.command("validate-ekonte")
def validate_ekonte_cmd(
    path: Path = typer.Argument(..., exists=True, readable=True, help="Path to e_konte.json"),
    max_prompt_chars: int = typer.Option(10000, help="Compiled 5-block prompt character ceiling"),
) -> None:
    """Validate an e_konte.json v1.0.0 file against all 5 pre-flight invariants."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    doc = EKonteDocument.model_validate(raw)
    errors = validate_ekonte_document(doc, max_prompt_chars=max_prompt_chars)
    if errors:
        typer.echo(f"INVALID ({len(errors)} error(s)):", err=True)
        for err in errors:
            typer.echo(f"  - {err}", err=True)
        raise typer.Exit(code=1)
    typer.echo(
        f"VALID: {doc.project_slug}/{doc.episode_slug} v{doc.schema_version} ({len(doc.cuts)} cut(s))"
    )


@app.command("init-db")
def init_db_cmd(
    migration: Path = typer.Option(
        Path("db/migrations/001_studio_schema.sql"),
        exists=True,
        help="Path to SQL migration file",
    ),
) -> None:
    """Apply the studio + langgraph PostgreSQL schema migration."""
    import psycopg

    settings = Settings.from_env()
    sql = migration.read_text(encoding="utf-8")
    with psycopg.connect(settings.studio_db_uri) as conn:
        conn.execute(sql)
        conn.commit()
    typer.echo(f"Applied migration: {migration}")


@app.command("check-expiring")
def check_expiring_cmd(
    within_hours: int = typer.Option(48, help="Flag drafts expiring within N hours"),
) -> None:
    """List succeeded Kling 4.5 480p drafts approaching the 14-day upgrade expiry window."""
    import psycopg

    settings = Settings.from_env()
    with psycopg.connect(settings.studio_db_uri, autocommit=False) as conn:
        repo = PostgresStudioRepo(conn, s3_bucket=settings.s3_bucket)
        expiring = find_expiring_drafts(repo, within_hours=within_hours)
    if not expiring:
        typer.echo(f"No drafts expiring within {within_hours}h.")
        return
    for job in expiring:
        typer.echo(f"{job['id']} cut={job['cut_id']} expires={job['draft_expires_at']}")


def _build_runtime(conn):
    from langgraph.checkpoint.postgres import PostgresSaver

    from studio_engine.critic.gemini import GeminiVisionCritic
    from studio_engine.graph.studio_graph import build_cut_graph
    from studio_engine.postprocess.worker import make_post_process_fn
    from studio_engine.providers.fal import FalVideoProvider
    from studio_engine.storage.store import LocalFsObjectStore, S3MinioObjectStore

    settings = Settings.from_env()
    repo = PostgresStudioRepo(conn, s3_bucket=settings.s3_bucket)
    store = (
        S3MinioObjectStore(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
        )
        if settings.storage_mode == "s3"
        else LocalFsObjectStore(settings.local_storage_dir)
    )
    provider = FalVideoProvider(api_key=settings.fal_api_key)
    critic = GeminiVisionCritic(api_key=settings.gemini_api_key, model_name=settings.gemini_critic_model)
    post_fn = make_post_process_fn(store=store, registrar=repo, x264_threads=settings.x264_threads)
    builder = build_cut_graph(
        provider, repo, critic, post_fn, auto_retry_draft=settings.auto_retry_draft
    )
    return settings, repo, builder, PostgresSaver


@app.command("run-cut")
def run_cut_cmd(
    project_slug: str = typer.Argument(...),
    cut_id: str = typer.Argument(...),
    thread_id: str = typer.Option(..., help="LangGraph thread_id for this cut"),
) -> None:
    """Start execution for a single cut thread until completion or human interrupt."""
    import psycopg

    from studio_engine.graph.studio_graph import run_or_resume_cut

    settings = Settings.from_env()
    with psycopg.connect(settings.studio_db_uri, autocommit=False) as conn:
        settings, _repo, builder, PostgresSaver = _build_runtime(conn)
        with PostgresSaver.from_conn_string(settings.langgraph_db_uri) as cp:
            cp.setup()
            graph = builder.compile(checkpointer=cp)
            out = run_or_resume_cut(
                graph,
                thread_id=thread_id,
                initial_input={"project_slug": project_slug, "cut_id": cut_id},
            )
    typer.echo(json.dumps({k: v for k, v in out.items() if k != "__interrupt__"}, indent=2, default=str))


@app.command("resume-cut")
def resume_cut_cmd(
    thread_id: str = typer.Argument(...),
    decision: str = typer.Option(..., help="approve|retry_video|regen_keyframe|route_kling_4_0|abort"),
    reviewer_id: str = typer.Option("director"),
    prompt_delta: str = typer.Option(""),
) -> None:
    """Resume a cut paused at keyframe_gate or draft_human_gate."""
    import psycopg

    from studio_engine.graph.studio_graph import run_or_resume_cut

    settings = Settings.from_env()
    with psycopg.connect(settings.studio_db_uri, autocommit=False) as conn:
        settings, _repo, builder, PostgresSaver = _build_runtime(conn)
        with PostgresSaver.from_conn_string(settings.langgraph_db_uri) as cp:
            graph = builder.compile(checkpointer=cp)
            out = run_or_resume_cut(
                graph,
                thread_id=thread_id,
                resume_payload={
                    "decision": decision,
                    "reviewer_id": reviewer_id,
                    "prompt_delta": prompt_delta,
                },
            )
    typer.echo(json.dumps({k: v for k, v in out.items() if k != "__interrupt__"}, indent=2, default=str))


@app.command("dispatch-episode")
def dispatch_episode_cmd() -> None:
    """Dispatch all pending cuts whose continuity dependencies are approved."""
    import psycopg

    settings = Settings.from_env()
    with psycopg.connect(settings.studio_db_uri, autocommit=False) as conn:
        settings, repo, builder, PostgresSaver = _build_runtime(conn)
        with PostgresSaver.from_conn_string(settings.langgraph_db_uri) as cp:
            cp.setup()
            graph = builder.compile(checkpointer=cp)
            results = EpisodeDispatcher(repo, graph).dispatch_ready()
    typer.echo(f"Dispatched {len(results)} cut(s).")


@app.command("assemble-episode")
def assemble_episode_cmd(
    project: str = typer.Option(..., "--project", help="Project slug"),
    episode: str = typer.Option(..., "--episode", help="Episode slug"),
    audio_plan: Path | None = typer.Option(None, "--audio-plan", exists=True, help="Path to audio_plan.json"),
    out_dir: Path | None = typer.Option(None, "--out-dir", help="Optional local export directory"),
    x264_threads: int = typer.Option(4, "--x264-threads", help="Use 1 for cross-host bit-exact SHA-256"),
    allow_partial: bool = typer.Option(False, "--allow-partial", help="Assemble approved cuts only"),
    lock_episode: bool = typer.Option(False, "--lock-episode", help="Set episode status='locked'"),
) -> None:
    """Assemble approved cuts into a sample-exact master MP4, CMX 3600 EDL, and manifest JSON."""
    from studio_engine.postprocess.assemble_episode import assemble_episode
    from studio_engine.storage.store import S3AssetClient

    settings = Settings.from_env()
    plan = json.loads(audio_plan.read_text(encoding="utf-8")) if audio_plan else {}
    store = S3AssetClient.from_env()
    result = assemble_episode(
        db_uri=settings.studio_db_uri,
        store=store,
        project_slug=project,
        episode_slug=episode,
        audio_plan=plan,
        x264_threads=x264_threads,
        allow_partial=allow_partial,
        lock_episode=lock_episode,
        local_out_dir=out_dir,
    )
    typer.echo(json.dumps(result, indent=2))


if __name__ == "__main__":
    app()

