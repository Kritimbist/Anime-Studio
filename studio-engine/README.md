# studio-engine

Reusable Python 3.12 runtime behind **Anime Studio**: composite-scoped PostgreSQL 16 persistence, Pydantic v2 `e_konte.json` v1.0.0 validation, `.docx`/`.md`/`.txt` ingestion & chapter splitting, multi-provider Text-LLM (`mock|gemini|openai|anthropic`), LangGraph per-cut state machine, gateway-agnostic Kling adapter, `UiJobRunner` (`SKIP LOCKED`), Gemini Continuity Critic, deterministic FFmpeg post-processor & multi-cut episode assembler, modular FastAPI routers, and the **Studio OS** Vite + React 19 web workspace.

## Database Migrations

Applied automatically by `docker-compose.yml` via `/docker-entrypoint-initdb.d`:

1. [`db/migrations/001_studio_schema.sql`](db/migrations/001_studio_schema.sql) — `langgraph` and `studio` schemas, enums, composite `(project_id, id)` foreign keys, active-bible & active-job dedupe indexes, and `idx_jobs_expiring_drafts`.
2. [`db/migrations/002_dispatcher_migration.sql`](db/migrations/002_dispatcher_migration.sql) — worker lease columns (`claimed_by`, `lease_expires_at`) on `studio.cuts` and durable `studio.cut_resume_commands` table.
3. [`db/migrations/003_assembly_migration.sql`](db/migrations/003_assembly_migration.sql) — additive `episode_master`, `episode_edl`, and `episode_manifest` values on `studio.asset_type` (run outside a transaction block).
4. [`db/migrations/004_webhook_migration.sql`](db/migrations/004_webhook_migration.sql) — `studio.webhook_events` queue and `idx_jobs_remote_request_id` lookup index for asynchronous `fal.ai` webhook ingestion.
5. [`db/migrations/005_ui_ingest_migration.sql`](db/migrations/005_ui_ingest_migration.sql) — additive `'source_document'` (`studio.asset_type`) and `'draft'` (`studio.cut_status`) enum values plus `source_documents`, `chapters`, `scenes`, `audio_plans`, and `ui_jobs` tables for Studio OS.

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

## Non-Blocking Studio OS & Director Review API (`api_main.py` + `routers/`)

Runs on `http://127.0.0.1:8000`. Never executes FFmpeg, LLM parsing, or paid Kling calls inside request handlers — heavy tasks return `202 Accepted` and enqueue into `studio.ui_jobs` (claimed via `FOR UPDATE SKIP LOCKED` by `UiJobRunner` in `worker_main.py`) or `studio.cut_resume_commands` (claimed by `CutDispatcher`):

| Method & Path | Purpose |
| --- | --- |
| `GET /api/health` | Database connectivity check |
| `GET /api/projects` | Isolated projects + active bible version, style plate URL, and spend |
| `GET /api/projects/{project_slug}/episodes` | Budget meter, status counts, expiring draft count |
| `GET /api/episodes/{episode_id}/cuts` | Recursive execution-lane CTE (`lane_state`, `lane_path`, ShotSpec, keyframes, drift score) |
| `GET /api/cuts/{cut_id}` | Browser-reachable presigned media URLs, live interrupt payload, audit history |
| `POST /api/cuts/{cut_id}/resume` | Validates allowed gate decisions, enqueues resume command (`202` / `409`) |
| `POST /api/webhooks/fal` | Ed25519 JWKS signature verification; queues verified callbacks into `studio.webhook_events` |

Modular `APIRouter` groups mounted in `api_main.py`:
- `routers/projects_script.py` — Projects, episodes, `/api/system/status`, `.docx`/`.md`/`.txt` uploads, chapters, scenes (`split_scenes`).
- `routers/bible_settei.py` — Project Bible versioning, Style Plate gen/upload, *Settei* extraction, CRUD, and sample sheet gen/upload.
- `routers/storyboard_jobs.py` — `CutShotSpec`-validated cuts CRUD, `generate_ekonte`, sample frames, 2D motion preview, `draft` → `pending` launch, `ui_jobs` & `generation_jobs` feeds.
- `routers/audio_master.py` — `audio_plan.json` CRUD, WAV/MP3 stem uploads, Rough-Cut Daily vs. Lock Final Master assembly, and deliverables listing.

## Key Safety & Quality Defaults

- `PROVIDER_BACKEND=mock` — zero paid API calls until you configure live gateway endpoints and keys in `.env`.
- `LLM_PROVIDER=mock|gemini|openai|anthropic` — defaults to `mock` (`$0` deterministic `MockScriptLLM`) whenever `PROVIDER_BACKEND=mock` or the matching API key is missing.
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

