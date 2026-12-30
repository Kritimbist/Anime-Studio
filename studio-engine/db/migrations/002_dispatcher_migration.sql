SET search_path TO studio, public;

-- Worker lease columns for safe concurrent dispatch across worker replicas
ALTER TABLE studio.cuts
  ADD COLUMN IF NOT EXISTS claimed_by       TEXT,
  ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_cuts_dispatch_ready
  ON studio.cuts (episode_id, seq_order)
  WHERE status = 'pending';

CREATE INDEX IF NOT EXISTS idx_cuts_stale_lease
  ON studio.cuts (lease_expires_at)
  WHERE claimed_by IS NOT NULL;

-- Durable queue for LangGraph Command(resume=...) actions sent by FastAPI
CREATE TABLE IF NOT EXISTS studio.cut_resume_commands (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id    UUID NOT NULL,
  cut_id        UUID NOT NULL,
  expected_gate TEXT NOT NULL CHECK (expected_gate IN ('keyframe_gate', 'draft_human_gate')),
  decision      review_decision NOT NULL,
  prompt_delta  TEXT NOT NULL DEFAULT '',
  reviewer_id   TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'processing', 'done', 'failed')),
  error_message TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  processed_at  TIMESTAMPTZ,
  FOREIGN KEY (project_id, cut_id) REFERENCES studio.cuts(project_id, id) ON DELETE CASCADE
);

-- Prevents queuing two conflicting approvals/retries on the same paused cut
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_pending_resume_per_cut
  ON studio.cut_resume_commands (cut_id)
  WHERE status IN ('pending', 'processing');

CREATE INDEX IF NOT EXISTS idx_resume_commands_pending
  ON studio.cut_resume_commands (created_at ASC)
  WHERE status = 'pending';

