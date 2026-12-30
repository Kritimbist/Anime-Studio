---
name: anime-studio-orchestrator
description: >-
  Master orchestrator for the AI-native Anime Studio pipeline. Enforces stateless
  multi-project isolation (projects/{project_slug}/), linear department handoffs,
  canonical JSON state/cut schemas, the One-Cut Vertical Slice rule, 14-day Kling
  draft_id expiry tracking, and phase-gate approvals across Pre-production,
  Production, Parallel Assets, and Post-production. Activate when starting,
  planning, resuming, auditing, or routing any anime project or episode.
---

# Anime Studio Orchestrator

Treat every anime production stage as a **deterministic department worker** wired around shared project state—never an open peer-to-peer chat swarm (which burns ~15× more tokens and degrades continuity).

## 1. Stateless Studio & Canonical Project Layout
Every agent stays stateless and loads style/lore dynamically via `project_slug` so series never bleed styles into each other.

```text
projects/{project_slug}/
├── bible/
│   ├── style_plate.png        # Single locked flat-ink character on painted BG lighting/line reference
│   ├── palette.json           # 6–8 dominant hex colors per scene mood
│   ├── visual_rules.md        # Line weight, flat cel shading, lens/era constraints
│   └── audio_rules.md         # Accent, voice profile, BGM ducking, SFX style, -14 LUFS target
├── settei/
│   └── chars/{char_id}/       # Front / 3/4 / side turnaround, face close-ups, anchor_tags.json
├── environments/              # Reusable painted 2K/4K BG plates (generated once per location)
├── episodes/{ep_id}/
│   ├── e_konte.json           # Japanese e-konte shot list & timing contract
│   ├── keyframes/             # Composed Start/End frames from Kling Image 4.0
│   ├── drafts_480p/           # Kling 4.5 848x480 drafts
│   ├── finals_1080p/          # Approved 1888x1072 -> 1920x1080 masters
│   └── cut_log.json           # Prompts, model versions, draft_id, 14-day expiry, seeds, cost ledger
├── renders/                   # Previz animatic + final episode exports
├── budget.json                # Session/episode credit cap, spent_credits, active_task_ids
└── pipeline_state.json        # Phase/cut state machine & gate approvals
```

- **Cut ID format:** `S{scene:02d}_C{cut:03d}` (e.g., `S01_C001`).
- **Default technical spec:** `16:9`, `24fps` CFR (`848x480` draft → `1920x1080` master, `-14 LUFS` EBU R128 stereo). Overridable per project in `pipeline_state.json` (e.g., `9:16` vertical shorts).
- **Parallelization boundary:** Fan out **independent** work in parallel (`settei/` turnarounds, `environments/` BG plates, SFX/BGM/CGI plates, non-dependent B-roll cuts). Keep **sequential continuity chains** (match cuts, dialogue reverse-shots where Cut B Start depends on Cut A End) in a single ordered lane.

## 2. State & Ledger Schemas (Query Targeted Keys Only)
Never full-read large JSON ledgers; inspect/update specific keys via `rg -n` or a short `python3 -c` snippet.

### `pipeline_state.json`
```json
{
  "project_slug": "example-series",
  "active_episode": "ep01",
  "tech_spec": { "aspect_ratio": "16:9", "fps": 24, "draft_res": "848x480", "master_res": "1920x1080", "target_lufs": -14 },
  "vertical_slice_locked": false,
  "gates": {
    "stillomatic_approved": false,
    "coc_keyframe_lock_approved": false,
    "final_cut_approved": false
  },
  "phase_status": {
    "preproduction": "pending",
    "direction": "pending",
    "assets": "pending",
    "animation": "pending",
    "postproduction": "pending"
  },
  "cuts": {
    "S01_C001": { "stage": "layout", "depends_on": null, "rework_count": 0, "approved": false }
  }
}
```

### `cut_log.json` (Provenance, Cost & 14-Day Expiry Tracker)
```json
{
  "cuts": {
    "S01_C001": {
      "model_keyframe": "kling-image-4.0",
      "model_video": "kling-video-v4_5_preview",
      "fallback_reason": null,
      "prompt_hash": "",
      "prompt_blocks": {},
      "seed": null,
      "start_frame": "keyframes/S01_C001_start.png",
      "end_frame": "keyframes/S01_C001_end.png",
      "draft_id": null,
      "draft_file": "drafts_480p/S01_C001_draft.mp4",
      "draft_created_at": null,
      "draft_expires_at": null,
      "final_file": "finals_1080p/S01_C001_1080p.mp4",
      "cost_draft": 0.0,
      "cost_final": 0.0,
      "currency": "credits_or_usd",
      "qa_status": "pending",
      "qa_notes": ""
    }
  }
}
```
- **14-day `draft_id` expiry rule:** Always compute `draft_expires_at = draft_created_at + 14 days` (fal and ComfyUI partner draft-to-final links expire after 14 days). Flag any approved draft within 72 hours of expiry before starting new work.
- **`budget.json` rule:** Maintain `budget.json` per project following global `kling-credit-guard` (`session_limit_credits`, `spent_credits`, `warn_threshold_percent: 75`, `active_task_ids`, `history`). Hard-stop if `spent_credits + estimated_cost > session_limit_credits`.

### Reusable Python Engine (`studio-engine/`)
The deterministic engine implementation lives in `studio-engine/` (PostgreSQL 15+ composite-scoped schema, Pydantic v2 `e_konte.json` v1.0.0 validator, LangGraph cut state machine with `auto_retry_draft=False` default, FFmpeg post-processor, Gemini Continuity Critic, and FastAPI review API):
- **DB Migration:** `studio-engine/db/migrations/001_studio_schema.sql` (`studio` domain schema + isolated `langgraph` checkpointer schema; transactional `SELECT ... FOR UPDATE` episode budget reservation; `idx_jobs_active_dedupe`, `idx_jobs_expiring_drafts`).
- **CLI Commands:** `studio-engine init-db`, `validate-ekonte <path>`, `run-cut`, `resume-cut`, `dispatch-episode`, `check-expiring`.
- **Review API:** `GET /health`, `GET /gates`, `POST /gates/{thread_id}/resume`.
- **Infra:** `studio-engine/docker-compose.yml` (`postgres:16` + `minio`, local FS fallback via `STORAGE_MODE=local`).

## 3. End-to-End Skill Routing Table
| Phase / Track | Diagram Stages | Skill to Activate | Cost Tier |
|---|---|---|---|
| **Pre-production** | Scripting, Storyboard/Stillomatic, Character Concept, BG Concept, Colorscript | `anime-preproduction` (+ global `anime-previz-animatic`) | 0-credit ideation; paid Image 4.0 only for locked Bible/Settei/BG |
| **Production: Direction** | Layout, Enshutsu, Sakkan, COC | `anime-production-direction` | **0-credit video firewall** (stills only) |
| **Production: Parallel Assets** | CGI, BG environment, SFX/BGM | `anime-production-assets` | Local Python/FFmpeg + external audio + reusable BG plates |
| **Production: Animation** | Genga, Douga, Shiage | `anime-production-animation` (+ global `kling-credit-guard`) | Paid Kling 4.5 `480p` draft → `1080p` final |
| **Post-production** | Editing, Compositing (*Satsuei*) | `anime-postproduction` | Local FFmpeg/Python (0 API credits) |

**Model Division of Labor:**
- **Nano Banana (`image-generator`)**: Cheap/0-credit rough layouts, storyboards, visual exploration.
- **Kling Image 4.0**: Locked `style_plate.png`, `settei/` turnarounds, `environments/` BG plates, composed Start/End *Genga* keyframes (up to 10 `@` refs, Series Mode up to 10 consecutive images, 15k-token prompt, 2K/4K/8K).
- **Kling 4.5 Preview (`kling-video-v4_5_preview`)**: Primary motion/in-betweening engine (T2V, First-Frame, or First+Last Frame Keyframes mode; no Omni-Ref or intermediate keyframes; `848x480` draft → `1888x1072` 24fps "1080p").
- **Kling 4.0 fallback (`omni_ref_video` / multi-ref)**: Only when a shot needs multi-character reference conditioning (>2 keyframes / up to 15 refs) or video extension beyond 4.5 Preview limits.

## 4. Mandatory Pipeline Laws
1. **One-Cut Vertical Slice Rule:** Never batch-generate an episode before `vertical_slice_locked` is `true`. Run **1 representative cut** end-to-end (`e_konte.json` → Image 4.0 Start/End → Kling 4.5 `480p` → Continuity Critic → `1080p` final → `8`/`12fps` decimation + LUT), lock the look with the user, then proceed.
2. **Compose Stills Before Motion:** Never pass a raw gray-background turnaround directly to Kling 4.5 Preview. Always bake character + lighting + BG into composed Start/End keyframes first.
3. **Human-in-the-Loop Cadence:**
   - Auto-run 0-credit/cheap steps within a phase.
   - **Hard pause** at: (a) **Stillomatic Gate**, (b) **COC Keyframe Lock Gate**, (c) **before every single paid Kling video clip** (1 clip at a time per `kling-credit-guard`), and (d) **Final Cut Gate**.
4. **No Auto Video Re-rolls:** Max 2 automated still-correction passes per cut in Sakkan/COC; **0 automatic paid video re-rolls** in Genga/Douga.
5. **Token Hygiene:** Combine QA frames into **1 `<=1280px` RGB JPEG contact sheet** (`MediaResolution: "medium"`) per sweep. Use single-shot polling waits (`~35s` stills, `~75–90s` video).

## 5. Status & Handoff Output
When reporting orchestration state, emit only:
- **Project / Episode / Gate:** `<slug> / <ep_id> / <gate>`
- **Ready / Blocked cuts:** counts + IDs
- **Budget & Expiring Drafts:** `<spent>/<limit>` + any `draft_id` <72h from expiry
- **Next Action:** single skill to run or single approval prompt

