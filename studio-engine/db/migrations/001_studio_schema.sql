-- =====================================================================
-- 0. SCHEMAS, ENUMS & EXTENSIONS
-- =====================================================================
CREATE SCHEMA IF NOT EXISTS langgraph;
CREATE SCHEMA IF NOT EXISTS studio;
SET search_path TO studio, public;

CREATE TYPE asset_type AS ENUM (
  'style_plate', 'char_turnaround', 'char_face', 'prop_ref', 'bg_plate',
  'keyframe_start', 'keyframe_end', 'draft_video', 'final_video',
  'composited_cut', 'last_frame_extract', 'audio_stem'
);

CREATE TYPE entity_type AS ENUM ('character', 'prop', 'environment');

CREATE TYPE episode_status AS ENUM (
  'planning', 'ekonte_review', 'in_production', 'compositing', 'locked'
);

CREATE TYPE continuity_mode AS ENUM (
  'independent', 'match_last_frame', 'reverse_shot'
);

CREATE TYPE cut_status AS ENUM (
  'pending', 'keyframe_gen', 'keyframe_review', 'draft_gen',
  'critic_eval', 'draft_review', 'final_gen', 'post_process',
  'approved', 'needs_human_fix', 'expired_draft'
);

CREATE TYPE job_stage AS ENUM (
  'keyframe_start', 'keyframe_end', 'draft_480p', 'final_1080p', 'fallback_4_0'
);

CREATE TYPE job_status AS ENUM (
  'queued', 'running', 'succeeded', 'failed', 'expired', 'canceled'
);

CREATE TYPE review_gate AS ENUM (
  'ekonte_gate', 'keyframe_gate', 'draft_critic', 'draft_human_gate', 'final_qc'
);

CREATE TYPE review_decision AS ENUM (
  'approve', 'retry_video', 'regen_keyframe', 'route_kling_4_0', 'abort'
);

-- =====================================================================
-- 1. PROJECTS, BIBLES & IMMUTABLE ASSET REGISTRY
-- =====================================================================
CREATE TABLE projects (
  id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  slug                   TEXT NOT NULL UNIQUE,           -- e.g., 'rainy_rooftop_drama'
  title                  TEXT NOT NULL,
  target_aspect_ratio    TEXT NOT NULL DEFAULT '16:9',
  target_fps             INT  NOT NULL DEFAULT 24,
  default_video_provider TEXT NOT NULL DEFAULT 'fal',    -- 'fal'|'runware'|'comfyui'|'kling_mcp'
  default_ep_budget_usd  NUMERIC(10, 2) NOT NULL DEFAULT 75.00,
  created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE assets (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id     UUID NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
  kind           asset_type NOT NULL,
  s3_bucket      TEXT NOT NULL,
  s3_key         TEXT NOT NULL,                          -- immutable versioned path
  sha256_hex     CHAR(64) NOT NULL,
  mime_type      TEXT NOT NULL,
  width_px       INT,
  height_px      INT,
  duration_sec   NUMERIC(6, 2),
  fps            NUMERIC(5, 2),
  loudness_lufs  NUMERIC(5, 2),                          -- measured via FFmpeg/ebur128
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (project_id, id),
  UNIQUE (project_id, s3_key)
);

CREATE TABLE project_bibles (
  id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id           UUID NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
  version              INT  NOT NULL,
  is_active            BOOLEAN NOT NULL DEFAULT false,
  style_plate_asset_id UUID,
  palette_json         JSONB NOT NULL,                   -- hex colors keyed by mood
  visual_rules_md      TEXT NOT NULL,
  audio_rules_md       TEXT NOT NULL,
  negative_rules_md    TEXT NOT NULL DEFAULT '',
  created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (project_id, version),
  FOREIGN KEY (project_id, style_plate_asset_id)
    REFERENCES assets(project_id, id) ON DELETE RESTRICT
);

-- Enforce at most one active bible per project
CREATE UNIQUE INDEX idx_active_bible_per_project
  ON project_bibles (project_id) WHERE is_active = true;

-- =====================================================================
-- 2. SETTEI (CHARACTERS, PROPS, ENVIRONMENTS)
-- =====================================================================
CREATE TABLE settei_entities (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id     UUID NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
  kind           entity_type NOT NULL,
  entity_code    TEXT NOT NULL,                          -- e.g., 'CHR-01', 'PRP-04', 'ENV-02'
  display_name   TEXT NOT NULL,
  anchor_phrases JSONB NOT NULL DEFAULT '[]'::jsonb,     -- repeated verbatim in cut prompts
  voice_profile  JSONB,                                  -- speaker tag, timbre, accent notes
  notes_md       TEXT NOT NULL DEFAULT '',
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (project_id, id),
  UNIQUE (project_id, entity_code)
);

CREATE TABLE settei_entity_assets (
  project_id UUID NOT NULL,
  entity_id  UUID NOT NULL,
  asset_id   UUID NOT NULL,
  role       TEXT NOT NULL,                              -- 'front'|'three_quarter'|'side'|'face_cu'|'bg_day'
  sort_order INT  NOT NULL DEFAULT 0,
  PRIMARY KEY (entity_id, asset_id),
  FOREIGN KEY (project_id, entity_id) REFERENCES settei_entities(project_id, id) ON DELETE CASCADE,
  FOREIGN KEY (project_id, asset_id)  REFERENCES assets(project_id, id) ON DELETE RESTRICT
);

-- =====================================================================
-- 3. EPISODES & CUTS (E-KONTE RUNTIME STATE)
-- =====================================================================
CREATE TABLE episodes (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id     UUID NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
  ep_number      INT  NOT NULL,
  slug           TEXT NOT NULL,                          -- e.g., 'ep01'
  title          TEXT NOT NULL,
  bible_id       UUID NOT NULL REFERENCES project_bibles(id) ON DELETE RESTRICT,
  script_md      TEXT NOT NULL DEFAULT '',
  budget_cap_usd NUMERIC(10, 2) NOT NULL,
  spent_usd      NUMERIC(10, 4) NOT NULL DEFAULT 0.0000, -- updated transactionally FOR UPDATE
  status         episode_status NOT NULL DEFAULT 'planning',
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (project_id, id),
  UNIQUE (project_id, ep_number)
);

CREATE TABLE cuts (
  id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id            UUID NOT NULL,
  episode_id            UUID NOT NULL,
  scene_code            TEXT NOT NULL,                   -- e.g., 'S02'
  cut_code              TEXT NOT NULL,                   -- e.g., 'C014'
  seq_order             INT  NOT NULL,
  prev_cut_id           UUID,                            -- NULL for independent parallel fan-out
  continuity            continuity_mode NOT NULL DEFAULT 'independent',
  shot_spec_json        JSONB NOT NULL,                  -- validated e_konte.json cut object
  status                cut_status NOT NULL DEFAULT 'pending',
  active_model          TEXT NOT NULL DEFAULT 'kling_4_5_preview', -- or 'kling_4_0'
  start_frame_asset_id  UUID,
  end_frame_asset_id    UUID,
  active_draft_job_id   UUID,                            -- FK added after generation_jobs
  final_asset_id        UUID,
  composited_asset_id   UUID,
  extracted_last_frame  UUID,
  keyframe_attempts     INT  NOT NULL DEFAULT 0,
  max_keyframe_attempts INT  NOT NULL DEFAULT 3,
  draft_attempts        INT  NOT NULL DEFAULT 0,
  max_draft_attempts    INT  NOT NULL DEFAULT 3,
  langgraph_thread_id   TEXT NOT NULL UNIQUE,            -- '{project_slug}:{ep_slug}:{scene}-{cut}'
  version               INT  NOT NULL DEFAULT 1,
  updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (project_id, id),
  UNIQUE (episode_id, scene_code, cut_code),
  FOREIGN KEY (project_id, episode_id)           REFERENCES episodes(project_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (project_id, prev_cut_id)          REFERENCES cuts(project_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (project_id, start_frame_asset_id) REFERENCES assets(project_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (project_id, end_frame_asset_id)   REFERENCES assets(project_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (project_id, final_asset_id)       REFERENCES assets(project_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (project_id, composited_asset_id)  REFERENCES assets(project_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (project_id, extracted_last_frame) REFERENCES assets(project_id, id) ON DELETE RESTRICT
);

-- =====================================================================
-- 4. GENERATION JOBS (IDEMPOTENCY, COST LEDGER, 14-DAY DRAFT EXPIRY)
-- =====================================================================
CREATE TABLE generation_jobs (
  id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id          UUID NOT NULL,
  episode_id          UUID NOT NULL,
  cut_id              UUID NOT NULL,
  job_stage           job_stage NOT NULL,
  provider            TEXT NOT NULL,
  model_name          TEXT NOT NULL,                     -- 'kling-image-4.0'|'kling-4.5-preview'|'kling-4.0'
  provider_task_id    TEXT,                              -- saved BEFORE polling for crash recovery
  provider_draft_id   TEXT,                              -- Kling 4.5 draft handle for 1080p upgrade
  draft_expires_at    TIMESTAMPTZ,                       -- typically submitted_at + 14 days
  source_draft_job_id UUID,
  prompt_hash         CHAR(64) NOT NULL,
  compiled_prompt     TEXT NOT NULL,
  request_payload     JSONB NOT NULL,
  output_asset_id     UUID,
  status              job_status NOT NULL DEFAULT 'queued',
  duration_sec        NUMERIC(5, 2),
  estimated_cost_usd  NUMERIC(10, 4) NOT NULL DEFAULT 0.0000,
  actual_cost_usd     NUMERIC(10, 4),
  error_message       TEXT,
  submitted_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_at        TIMESTAMPTZ,
  UNIQUE (project_id, id),
  FOREIGN KEY (project_id, episode_id)          REFERENCES episodes(project_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (project_id, cut_id)              REFERENCES cuts(project_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (project_id, output_asset_id)     REFERENCES assets(project_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (project_id, source_draft_job_id) REFERENCES generation_jobs(project_id, id) ON DELETE RESTRICT,
  CHECK (job_stage <> 'draft_480p' OR provider_draft_id IS NULL OR draft_expires_at IS NOT NULL)
);

ALTER TABLE cuts
  ADD CONSTRAINT fk_cuts_active_draft_job
  FOREIGN KEY (project_id, active_draft_job_id)
  REFERENCES generation_jobs(project_id, id) ON DELETE RESTRICT;

-- Prevents duplicate concurrent billing when a worker retries the same prompt
CREATE UNIQUE INDEX idx_jobs_active_dedupe
  ON generation_jobs (project_id, cut_id, job_stage, prompt_hash)
  WHERE status IN ('queued', 'running');

-- Fast lookup for drafts approaching the 14-day upgrade expiry window
CREATE INDEX idx_jobs_expiring_drafts
  ON generation_jobs (draft_expires_at)
  WHERE job_stage = 'draft_480p' AND status = 'succeeded' AND draft_expires_at IS NOT NULL;

-- =====================================================================
-- 5. CRITIC & HUMAN APPROVAL AUDIT LOG
-- =====================================================================
CREATE TABLE cut_reviews (
  id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id         UUID NOT NULL,
  cut_id             UUID NOT NULL,
  generation_job_id  UUID,
  gate               review_gate NOT NULL,
  reviewer_type      TEXT NOT NULL CHECK (reviewer_type IN ('vision_llm', 'human')),
  reviewer_id        TEXT NOT NULL,                      -- model name or user handle
  decision           review_decision NOT NULL,
  drift_score        NUMERIC(4, 3),                      -- 0.000 (exact) to 1.000 (severe drift)
  findings_json      JSONB NOT NULL DEFAULT '[]'::jsonb,
  patch_prompt_delta TEXT NOT NULL DEFAULT '',
  created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (project_id, cut_id)            REFERENCES cuts(project_id, id) ON DELETE CASCADE,
  FOREIGN KEY (project_id, generation_job_id) REFERENCES generation_jobs(project_id, id) ON DELETE RESTRICT
);

CREATE INDEX idx_cut_reviews_by_cut ON cut_reviews (cut_id, created_at DESC);

