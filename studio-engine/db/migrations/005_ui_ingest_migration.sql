-- Additive UI / ingest / async ui_jobs migration for Studio OS.
-- Run each ALTER TYPE outside a multi-statement transaction block.
ALTER TYPE studio.asset_type ADD VALUE IF NOT EXISTS 'source_document';
ALTER TYPE studio.cut_status ADD VALUE IF NOT EXISTS 'draft';

SET search_path TO studio, public;

CREATE TABLE IF NOT EXISTS studio.source_documents (
  id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id         UUID NOT NULL REFERENCES studio.projects(id) ON DELETE CASCADE,
  filename           TEXT NOT NULL,
  mime_type          TEXT NOT NULL,
  asset_id           UUID NOT NULL,
  raw_text_extracted TEXT NOT NULL DEFAULT '',
  created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (project_id, id),
  FOREIGN KEY (project_id, asset_id) REFERENCES studio.assets(project_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS studio.chapters (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id    UUID NOT NULL,
  document_id   UUID,
  episode_id    UUID,
  chapter_index INT  NOT NULL,
  title         TEXT NOT NULL,
  content_md    TEXT NOT NULL,
  word_count    INT  NOT NULL DEFAULT 0,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (project_id, id),
  FOREIGN KEY (project_id, document_id) REFERENCES studio.source_documents(project_id, id) ON DELETE SET NULL,
  FOREIGN KEY (project_id, episode_id)  REFERENCES studio.episodes(project_id, id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS studio.scenes (
  id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id        UUID NOT NULL,
  episode_id        UUID NOT NULL,
  chapter_id        UUID,
  scene_code        TEXT NOT NULL,
  seq_order         INT  NOT NULL,
  title             TEXT NOT NULL,
  summary_md        TEXT NOT NULL DEFAULT '',
  source_excerpt_md TEXT NOT NULL DEFAULT '',
  location_hint     TEXT NOT NULL DEFAULT '',
  time_of_day       TEXT NOT NULL DEFAULT '',
  est_duration_sec  INT  NOT NULL DEFAULT 15,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (project_id, id),
  UNIQUE (episode_id, scene_code),
  FOREIGN KEY (project_id, episode_id) REFERENCES studio.episodes(project_id, id) ON DELETE CASCADE,
  FOREIGN KEY (project_id, chapter_id) REFERENCES studio.chapters(project_id, id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS studio.audio_plans (
  episode_id UUID PRIMARY KEY REFERENCES studio.episodes(id) ON DELETE CASCADE,
  project_id UUID NOT NULL REFERENCES studio.projects(id) ON DELETE CASCADE,
  plan_json  JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Unified async queue for UI-triggered LLM, sample-frame, 2D-motion, and assembly tasks
CREATE TABLE IF NOT EXISTS studio.ui_jobs (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id    UUID NOT NULL REFERENCES studio.projects(id) ON DELETE CASCADE,
  episode_id    UUID,
  job_type      TEXT NOT NULL CHECK (job_type IN (
                  'split_scenes', 'extract_settei', 'generate_ekonte',
                  'generate_style_plate', 'generate_settei_asset',
                  'generate_sample_frame', 'preview_2d_motion', 'assemble_episode'
                )),
  payload_json  JSONB NOT NULL DEFAULT '{}'::jsonb,
  result_json   JSONB,
  status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'running', 'succeeded', 'failed')),
  error_message TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  started_at    TIMESTAMPTZ,
  completed_at  TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_ui_jobs_pending
  ON studio.ui_jobs (created_at ASC)
  WHERE status = 'pending';

