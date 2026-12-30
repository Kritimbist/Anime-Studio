# Anime Studio

An AI-native, multi-project anime production studio combining **deterministic Antigravity department skills** with **`studio-engine`**, a reusable Python 3.12 backend (PostgreSQL 16 composite scoping, LangGraph per-cut state machine, Kling provider adapter, `.docx`/`.md`/`.txt` script ingestion, multi-provider Text-LLM adapters, deterministic FFmpeg post-processor & multi-cut episode assembler, Continuity Critic, modular FastAPI API), and **Studio OS** — a zero-CLI, 6-stage React 19 + TanStack Query + Zustand + Tailwind v4 web workspace (`ProjectsHub` → `1. Script & Story` → `2. Bible & Settei` → `3. Storyboard (E-konte)` → `4. Production Board` → `5. Director Gate` → `6. Audio & Master`).

## Architecture Overview

- **Multi-project isolation:** Composite `(project_id, id)` foreign keys in PostgreSQL keep series bibles, *settei*, reusable BG plates, and budgets strictly isolated across shows.
- **Dual-model visual pipeline:**
  - **Nano Banana (`image-generator`)** for 0-credit rough exploration & layout blocking.
  - **Kling Image 4.0** for locked *Settei* turnarounds, `style_plate.png`, BG plates, and composed Start/End *Genga* keyframes (≤10 `@` reference slots, Series Mode).
  - **Kling 4.5 Preview** for motion/in-betweening (`848×480` draft → `1888×1072` `24 fps` upgrade via `draft_to_final` with a 14-day expiry tracker and 6h safety buffer), with **Kling 4.0 fallback** for multimodal reference / >2-keyframe shots.
- **Human-in-the-loop safety:** One LangGraph `thread_id` per cut with pure `interrupt()` approval gates (`keyframe_gate`, `draft_human_gate`) and `auto_retry_draft=False` by default (0 automatic paid video re-rolls).
- **Deterministic FFmpeg finishing (*Satsuei* / MAPPA Polish):** `1888×1072 → 1920×1080` Lanczos geometry normalization, anime frame-hold decimation (`8 fps` *on threes*, `12 fps` *on twos* in `24 fps` CFR), two-pass BS.1770 / EBU R128 loudness normalization, exact last-frame PNG extraction, sample-exact `48 kHz / 24 fps` (`2,000 samples/frame`) multi-cut episode assembly with sidechain BGM ducking, and CMX 3600 24 fps NDF EDL export.

## Repository Layout

```text
.
├── GEMINI.md                              # Always-on project memory & skill routing table
├── .agents/skills/                        # Department skills for Antigravity
│   ├── anime-studio-orchestrator/
│   ├── anime-preproduction/
│   ├── anime-production-direction/        # 0-credit video firewall (Layout → Enshutsu → Sakkan → COC)
│   ├── anime-production-assets/           # Parallel track (CGI/VFX, BG plates, SFX/BGM/VO)
│   ├── anime-production-animation/        # Paid video & finishing (Genga → Douga → Shiage)
│   ├── anime-postproduction/              # Editing & Compositing (Satsuei / MAPPA Polish)
│   └── token-efficient-coding/
├── .github/workflows/ci.yml               # GitHub Actions: pytest (FFmpeg + Postgres 16), Compose, UI build
└── studio-engine/                         # Reusable Python engine, Docker Compose stack & Studio OS UI
    ├── db/migrations/                     # 001 studio schema, 002 dispatcher, 003 assembly, 004 webhooks, 005 UI/ingest
    ├── examples/                          # e_konte.json & audio_plan.json reference contracts
    ├── src/studio_engine/                 # Core package (schemas, storage, repo, providers, ingest, llm, routers, ui_jobs, critic, graph, API, CLI)
    ├── tests/                             # Unit, API route, FFmpeg cadence/determinism, DFT ducking, and Postgres DB tests
    ├── ui/                                # Studio OS: Vite + React 19 + TanStack Query + Zustand + Tailwind v4 web workspace
    ├── Dockerfile
    ├── docker-compose.yml
    └── README.md
```

## Quickstart

### 1. Docker Compose Stack (Mock Mode — 0 Credits)

```bash
cd studio-engine
cp .env.example .env
docker compose up -d --build
```

Services started: `postgres` (`127.0.0.1:5432`), `minio` (`127.0.0.1:9000` / console `:9001`), `minio-init`, `worker`, `watchdog`, and `api` (`127.0.0.1:8000`).

### 2. Studio OS Web UI (`studio-engine/ui`)

```bash
cd studio-engine/ui
npm install
VITE_API_BASE_URL=http://localhost:8000 npm run dev
```

Covers the full 6-stage zero-CLI flow (`ProjectsHub` → `1. Script & Story` → `2. Bible & Settei` → `3. Storyboard (E-konte)` → `4. Production Board` → `5. Director Gate` → `6. Audio & Master`) with a persistent `MOCK MODE ($0)` badge, cost-confirm buttons, background-paused 5s polling, and form-dirty protection.

### 3. Local CLI & Tests

```bash
cd studio-engine
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# Validate sample e_konte.json against all 5 pre-flight invariants
.venv/bin/studio-engine validate-ekonte examples/rainy_rooftop_ep01_ekonte.json

# Run unit + FFmpeg tests (no PostgreSQL required)
.venv/bin/pytest -v -m "not db"

# Run full CI-equivalent suite against a dedicated test PostgreSQL 16 DB
TEST_DATABASE_URL="postgresql://studio:studio_dev_password@127.0.0.1:5432/anime_studio_test" \
  .venv/bin/pytest -v
```

> Use a dedicated `anime_studio_test` database when running `@pytest.mark.db` tests — the session fixture resets `studio` and `langgraph` schemas via `DROP SCHEMA IF EXISTS ... CASCADE`.

## Continuous Integration

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs three checks on push and pull requests to `main`:
1. **`smoke-tests`**: full `pytest` suite with FFmpeg and a live `postgres:16-alpine` service container.
2. **`compose-validate`**: validates `studio-engine/docker-compose.yml` and builds the worker Docker image.
3. **`ui-build`**: installs and builds `studio-engine/ui/` (`tsc --noEmit && vite build`).

See [`studio-engine/README.md`](studio-engine/README.md) for detailed database, API, CLI, and gateway configuration docs.

