# studio-engine

Reusable Python 3.12 runtime behind **Anime Studio**: composite-scoped PostgreSQL 16 persistence, Pydantic v2 `e_konte.json` v1.0.0 validation, LangGraph per-cut state machine, gateway-agnostic Kling adapter, Gemini Continuity Critic, deterministic FFmpeg post-processor & multi-cut episode assembler, FastAPI Director Review API, and Vite + React Review UI.

## Database Migrations

Applied automatically by `docker-compose.yml` via `/docker-entrypoint-initdb.d`:

1. [`db/migrations/001_studio_schema.sql`](db/migrations/001_studio_schema.sql) — `langgraph` and `studio` schemas, enums, composite `(project_id, id)` foreign keys, active-bible & active-job dedupe indexes, and `idx_jobs_expiring_drafts`.
2. [`db/migrations/002_dispatcher_migration.sql`](db/migrations/002_dispatcher_migration.sql) — worker lease columns (`claimed_by`, `lease_expires_at`) on `studio.cuts` and durable `studio.cut_resume_commands` table.
3. [`db/migrations/003_assembly_migration.sql`](db/migrations/003_assembly_migration.sql) — additive `episode_master`, `episode_edl`, and `episode_manifest` values on `studio.asset_type` (run outside a transaction block).

## CLI Commands

```bash
studio-engine validate-ekonte examples/rainy_rooftop_ep01_ekonte.json
studio-engine init-db --migration db/migrations/001_studio_schema.sql
studio-engine run-cut <project_slug> <cut_id> --thread-id <thread_id>
studio-engine resume-cut <thread_id> --decision approve --reviewer-id director_01
studio-engine dispatch-episode
studio-engine check-expiring --within-hours 48
studio-engine assemble-episode --project <slug> --episode <ep> --audio-plan examples/rainy_rooftop_ep01_audio_plan.json [--x264-threads 1] [--allow-partial] [--lock-episode]
```

## Non-Blocking Director Review API (`api_main.py`)

Runs on `http://127.0.0.1:8000` (never executes FFmpeg or holds Kling API keys; enqueues human gate actions into `studio.cut_resume_commands` for the worker dispatcher):

| Method & Path | Purpose |
| --- | --- |
| `GET /api/health` | Database connectivity check |
| `GET /api/projects` | Isolated projects + active bible version |
| `GET /api/projects/{project_slug}/episodes` | Budget meter, status counts, expiring draft count |
| `GET /api/episodes/{episode_id}/cuts` | Recursive execution-lane CTE (`lane_state`, `lane_path`, drift score) |
| `GET /api/cuts/{cut_id}` | Browser-reachable presigned media URLs, live interrupt payload, audit history |
| `POST /api/cuts/{cut_id}/resume` | Validates allowed gate decisions, enqueues resume command (`202` / `409`) |

## Key Safety & Quality Defaults

- `PROVIDER_BACKEND=mock` — zero paid API calls until you configure live gateway endpoints and keys in `.env`.
- `AUTO_RETRY_DRAFT=false` — `critic_eval_draft` always pauses at `draft_human_gate` before any paid video re-roll.
- `DEFAULT_TARGET_LUFS=-14.0` — overridable per cut in `e_konte.json` or per episode in `audio_plan.json` (e.g., `-16.0` web, `-23.0` broadcast).
- `S3_PUBLIC_ENDPOINT_URL` — dedicated boto3 presign client so signed MinIO URLs preserve SigV4 signatures when fetched by browsers or cloud APIs.
- `X264_THREADS=1` — bit-exact deterministic SHA-256 outputs across repeated encodes.

## Pytest Markers

| Marker | Description |
| --- | --- |
| `unit` | Pure-Python tests (validators, critic policy, mock Kling transport, timecodes) |
| `ffmpeg` | Requires local `ffmpeg`/`ffprobe` (cadence decimation, last-frame parity, loudness, DFT ducking, assembly) |
| `db` | Requires PostgreSQL 16 via `TEST_DATABASE_URL` (`SKIP LOCKED` dispatcher, `PostgresStudioRepo`, DB assembly) |
| `smoke` | End-to-end multi-cut determinism and guardrail checks |

```bash
pytest -v -m "not db"
TEST_DATABASE_URL="postgresql://studio:studio_dev_password@127.0.0.1:5432/anime_studio_test" pytest -v
```

