SET search_path TO studio, public;

CREATE TABLE IF NOT EXISTS studio.webhook_events (
  id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  provider          TEXT NOT NULL,                          -- 'fal'
  remote_request_id TEXT NOT NULL,
  gateway_status    TEXT NOT NULL,                          -- 'OK' | 'ERROR'
  payload_json      JSONB,
  error_message     TEXT,
  status            TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'processing', 'done', 'failed')),
  received_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  processed_at      TIMESTAMPTZ,
  UNIQUE (provider, remote_request_id)
);

CREATE INDEX IF NOT EXISTS idx_webhook_events_pending
  ON studio.webhook_events (received_at ASC)
  WHERE status = 'pending';

-- Fast lookup from fal.ai request_id back to composite provider_task_id
CREATE INDEX IF NOT EXISTS idx_jobs_remote_request_id
  ON studio.generation_jobs (split_part(provider_task_id, '|', 7))
  WHERE status IN ('queued', 'running') AND provider_task_id IS NOT NULL;

