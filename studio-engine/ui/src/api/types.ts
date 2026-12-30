export type StageTabId =
  | "hub"
  | "script"
  | "bible"
  | "storyboard"
  | "production"
  | "director"
  | "audio";

export interface SystemStatus {
  provider_backend: string;
  llm_provider: string;
  webhook_configured: boolean;
  last_webhook_at: string | null;
  db_ok: boolean;
  minio_ok: boolean;
  x264_threads: number;
  auto_retry_draft: boolean;
  final_1080p_rate_usd_per_sec: number;
  image_4_0_rate_usd: number;
  draft_480p_rate_usd_per_sec: number;
}

export interface ProjectSummary {
  id: string;
  slug: string;
  title: string;
  target_aspect_ratio: string;
  target_fps?: number;
  default_video_provider: string;
  default_ep_budget_usd?: number;
  active_bible_version: number | null;
  episode_count: number;
  total_spent_usd?: number;
  style_plate_url?: string | null;
  updated_at?: string;
}

export interface EpisodeSummary {
  id: string;
  ep_number: number;
  slug: string;
  title: string;
  status: string;
  budget_cap_usd: number;
  spent_usd: number;
  total_cuts: number;
  review_count: number;
  approved_count: number;
  error_count: number;
  expiring_draft_count: number;
}

export interface ChapterItem {
  id: string;
  document_id: string | null;
  document_filename?: string | null;
  episode_id: string | null;
  episode_slug?: string | null;
  ep_number?: number | null;
  chapter_index: number;
  title: string;
  content_md: string;
  word_count: number;
  created_at: string;
  updated_at: string;
}

export interface SceneItem {
  id: string;
  project_id: string;
  episode_id: string;
  chapter_id: string | null;
  scene_code: string;
  seq_order: number;
  title: string;
  summary_md: string;
  source_excerpt_md: string;
  location_hint: string;
  time_of_day: string;
  est_duration_sec: number;
  cut_count?: number;
}

export interface ProjectBible {
  id: string;
  project_id: string;
  version: number;
  is_active: boolean;
  style_plate_asset_id: string | null;
  style_plate_url: string | null;
  palette_json: Record<string, string[]>;
  visual_rules_md: string;
  audio_rules_md: string;
  negative_rules_md: string;
}

export interface SetteiAsset {
  asset_id: string;
  role: string;
  sort_order: number;
  s3_key: string;
  url: string;
}

export interface SetteiEntity {
  id: string;
  kind: "character" | "prop" | "environment";
  entity_code: string;
  display_name: string;
  anchor_phrases: string[];
  voice_profile: Record<string, unknown> | null;
  notes_md: string;
  assets: SetteiAsset[];
}

export interface SetteiCandidate {
  kind: "character" | "prop" | "environment";
  entity_code: string;
  display_name: string;
  anchor_phrases: string[];
  voice_profile: Record<string, unknown> | null;
  notes_md: string;
}

export interface CutListItem {
  id: string;
  scene_code: string;
  cut_code: string;
  seq_order: number;
  continuity: "independent" | "match_last_frame" | "reverse_shot";
  prev_cut_id: string | null;
  status: string;
  active_model: string;
  keyframe_attempts: number;
  max_keyframe_attempts: number;
  draft_attempts: number;
  max_draft_attempts: number;
  duration_sec: number;
  shot_category: string | null;
  render_mode: "kling_video" | "still_ken_burns" | "parallax_2_5d";
  max_drift_score: number;
  shot_spec_json: Record<string, any>;
  start_frame_url: string | null;
  end_frame_url: string | null;
  lane_root_id: string;
  lane_depth: number;
  lane_path: string;
  prev_cut_code: string | null;
  prev_cut_status: string | null;
  lane_state:
    | "draft"
    | "awaiting_review"
    | "approved"
    | "error"
    | "running"
    | "blocked_upstream_error"
    | "waiting_upstream"
    | "ready";
  latest_drift_score: number | null;
  latest_critic_decision: string | null;
  draft_hours_left: number | null;
  pending_command_status: string | null;
}

export interface UiJob {
  id: string;
  project_id: string;
  episode_id: string | null;
  job_type: string;
  payload_json: Record<string, any>;
  result_json: Record<string, any> | null;
  status: "pending" | "running" | "succeeded" | "failed";
  error_message: string | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
}

export interface GenerationJob {
  id: string;
  cut_id: string;
  scene_code: string;
  cut_code: string;
  job_stage: string;
  provider: string;
  model_name: string;
  provider_task_id: string | null;
  status: string;
  estimated_cost_usd: number | null;
  actual_cost_usd: number | null;
  draft_expires_at: string | null;
  error_message: string | null;
  submitted_at: string | null;
  completed_at: string | null;
}

export interface BgmStem {
  cue_id: string;
  s3_key: string;
  start_cut: string;
  end_cut: string;
  start_offset_sec: number;
  end_pad_sec: number;
  gain_db: number;
  fade_in_sec: number;
  fade_out_sec: number;
  loop: boolean;
}

export interface DialogueStem {
  stem_id: string;
  speaker_code: string;
  s3_key: string;
  anchor_cut: string;
  offset_sec: number;
  gain_db: number;
}

export interface AudioPlan {
  schema_version: string;
  project_slug: string;
  episode_slug: string;
  mix_settings: {
    target_lufs: number;
    target_tp: number;
    target_lra: number;
    duck_threshold: number;
    duck_ratio: number;
    duck_attack_ms: number;
    duck_release_ms: number;
    duck_knee: number;
    boundary_fade_ms: number;
    record_tc_start: string;
  };
  bgm_stems: BgmStem[];
  dialogue_stems: DialogueStem[];
}

export interface AudioStemAsset {
  asset_id: string;
  s3_key: string;
  filename: string;
  mime_type: string;
  duration_sec: number | null;
  url: string;
}

export interface DeliverableAsset {
  id: string;
  kind: "episode_master" | "episode_edl" | "episode_manifest";
  s3_key: string;
  filename: string;
  sha256_hex: string;
  mime_type: string;
  width_px: number | null;
  height_px: number | null;
  duration_sec: number | null;
  fps: number | null;
  loudness_lufs: number | null;
  created_at: string;
  url: string;
}

