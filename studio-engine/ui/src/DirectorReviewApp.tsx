import { useCallback, useEffect, useMemo, useRef, useState } from "react";

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";

type ReviewDecision =
  | "approve"
  | "retry_video"
  | "regen_keyframe"
  | "route_kling_4_0"
  | "abort";

type GateName = "keyframe_gate" | "draft_human_gate";

interface ProjectSummary {
  id: string;
  slug: string;
  title: string;
  active_bible_version: number | null;
  episode_count: number;
}

interface EpisodeSummary {
  id: string;
  ep_number: number;
  slug: string;
  title: string;
  budget_cap_usd: number;
  spent_usd: number;
  total_cuts: number;
  review_count: number;
  approved_count: number;
  error_count: number;
  expiring_draft_count: number;
}

interface CutListItem {
  id: string;
  scene_code: string;
  cut_code: string;
  seq_order: number;
  continuity: "independent" | "match_last_frame" | "reverse_shot";
  status: string;
  active_model: string;
  duration_sec: number;
  shot_category: string | null;
  max_drift_score: number;
  lane_root_id: string;
  lane_depth: number;
  lane_path: string;
  prev_cut_code: string | null;
  prev_cut_status: string | null;
  lane_state:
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

interface CriticFindingObj {
  category?: string;
  severity?: string;
  timestamp_sec?: number | null;
  origin?: string;
  description?: string;
}

interface ReviewEntry {
  id: string;
  gate: string;
  reviewer_type: "vision_llm" | "human";
  reviewer_id: string;
  decision: string;
  drift_score: number | null;
  findings_json: Array<CriticFindingObj | string>;
  patch_prompt_delta: string;
  created_at: string;
}

interface CutDetail {
  id: string;
  scene_code: string;
  cut_code: string;
  status: string;
  continuity: string;
  prev_cut_code: string | null;
  prev_cut_status: string | null;
  active_model: string;
  duration_sec: number;
  shot_category: string | null;
  max_drift_score: number;
  estimated_final_usd: number;
  keyframe_attempts: number;
  max_keyframe_attempts: number;
  draft_attempts: number;
  max_draft_attempts: number;
  draft_hours_left: number | null;
  active_gate: GateName | null;
  allowed_decisions: ReviewDecision[];
  media_urls: {
    style_plate: string | null;
    prev_last_frame: string | null;
    start_frame: string | null;
    end_frame: string | null;
    draft_video: string | null;
    composited_video: string | null;
  };
  latest_critic: ReviewEntry | null;
  reviews: ReviewEntry[];
  pending_command: {
    id: string;
    expected_gate: GateName;
    decision: ReviewDecision;
    status: string;
  } | null;
}

const LANE_BADGE_STYLES: Record<CutListItem["lane_state"], string> = {
  awaiting_review: "bg-amber-500/20 text-amber-300 border-amber-500/40",
  approved: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40",
  running: "bg-sky-500/20 text-sky-300 border-sky-500/40",
  ready: "bg-indigo-500/20 text-indigo-300 border-indigo-500/40",
  waiting_upstream: "bg-zinc-700/60 text-zinc-300 border-zinc-600",
  blocked_upstream_error: "bg-rose-500/20 text-rose-300 border-rose-500/40",
  error: "bg-rose-500/20 text-rose-300 border-rose-500/40",
};

const SEVERITY_STYLES: Record<string, string> = {
  critical: "bg-rose-500/20 text-rose-300 border-rose-500/40",
  major: "bg-amber-500/20 text-amber-300 border-amber-500/40",
  minor: "bg-sky-500/20 text-sky-300 border-sky-500/40",
  info: "bg-zinc-700 text-zinc-300 border-zinc-600",
};

export interface DirectorReviewAppProps {
  embeddedProjectSlug?: string | null;
  embeddedEpisodeId?: string | null;
  embeddedReviewerId?: string;
  onOpenLightbox?: (url: string, caption: string) => void;
}

export default function DirectorReviewApp({
  embeddedProjectSlug,
  embeddedEpisodeId,
  embeddedReviewerId,
  onOpenLightbox,
}: DirectorReviewAppProps = {}) {
  const isEmbedded = embeddedProjectSlug !== undefined || embeddedEpisodeId !== undefined;
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [selectedSlug, setSelectedSlug] = useState<string>(embeddedProjectSlug ?? "");
  const [episodes, setEpisodes] = useState<EpisodeSummary[]>([]);
  const [selectedEpisodeId, setSelectedEpisodeId] = useState<string>(embeddedEpisodeId ?? "");
  const [cuts, setCuts] = useState<CutListItem[]>([]);
  const [filterMode, setFilterMode] = useState<"all" | "review" | "blocked" | "approved">("all");
  const [selectedCutId, setSelectedCutId] = useState<string>("");
  const [detail, setDetail] = useState<CutDetail | null>(null);

  const [reviewerId, setReviewerId] = useState<string>(embeddedReviewerId ?? "director_01");
  const [promptDelta, setPromptDelta] = useState<string>("");
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [toast, setToast] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  // Prevents background 5s polls from overwriting unsaved prompt edits
  const lastSyncedCutIdRef = useRef<string>("");
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const approveBtnRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (embeddedProjectSlug !== undefined) setSelectedSlug(embeddedProjectSlug ?? "");
  }, [embeddedProjectSlug]);

  useEffect(() => {
    if (embeddedEpisodeId !== undefined) setSelectedEpisodeId(embeddedEpisodeId ?? "");
  }, [embeddedEpisodeId]);

  useEffect(() => {
    if (embeddedReviewerId !== undefined) setReviewerId(embeddedReviewerId || "director_01");
  }, [embeddedReviewerId]);

  const fetchProjects = useCallback(async () => {
    const res = await fetch(`${API_BASE}/api/projects`);
    if (!res.ok) return;
    const data: ProjectSummary[] = await res.json();
    setProjects(data);
    setSelectedSlug((prev) => prev || data[0]?.slug || "");
  }, []);

  const fetchEpisodes = useCallback(async (slug: string) => {
    if (!slug) return;
    const res = await fetch(`${API_BASE}/api/projects/${encodeURIComponent(slug)}/episodes`);
    if (!res.ok) return;
    const data: EpisodeSummary[] = await res.json();
    setEpisodes(data);
    setSelectedEpisodeId((prev) =>
      data.some((e) => e.id === prev) ? prev : data[0]?.id || ""
    );
  }, []);

  const fetchCuts = useCallback(async (episodeId: string) => {
    if (!episodeId) return;
    const res = await fetch(`${API_BASE}/api/episodes/${episodeId}/cuts`);
    if (!res.ok) return;
    const data: CutListItem[] = await res.json();
    setCuts(data);
    setSelectedCutId((prev) => {
      if (prev && data.some((c) => c.id === prev)) return prev;
      return data.find((c) => c.lane_state === "awaiting_review")?.id || data[0]?.id || "";
    });
  }, []);

  const fetchDetail = useCallback(async (cutId: string) => {
    if (!cutId) {
      setDetail(null);
      return;
    }
    const res = await fetch(`${API_BASE}/api/cuts/${cutId}`);
    if (!res.ok) return;
    const data: CutDetail = await res.json();
    setDetail(data);
    if (lastSyncedCutIdRef.current !== cutId) {
      lastSyncedCutIdRef.current = cutId;
      setPromptDelta(data.latest_critic?.patch_prompt_delta ?? "");
    }
  }, []);

  useEffect(() => {
    void fetchProjects();
  }, [fetchProjects]);

  useEffect(() => {
    void fetchEpisodes(selectedSlug);
  }, [selectedSlug, fetchEpisodes]);

  useEffect(() => {
    void fetchCuts(selectedEpisodeId);
  }, [selectedEpisodeId, fetchCuts]);

  useEffect(() => {
    void fetchDetail(selectedCutId);
  }, [selectedCutId, fetchDetail]);

  // Live 5s polling loop for running Kling jobs & unlocked sequential lanes
  useEffect(() => {
    if (!selectedEpisodeId) return;
    const id = window.setInterval(() => {
      void fetchEpisodes(selectedSlug);
      void fetchCuts(selectedEpisodeId);
      if (selectedCutId) void fetchDetail(selectedCutId);
    }, 5000);
    return () => window.clearInterval(id);
  }, [selectedSlug, selectedEpisodeId, selectedCutId, fetchEpisodes, fetchCuts, fetchDetail]);

  const activeEpisode = useMemo(
    () => episodes.find((e) => e.id === selectedEpisodeId) ?? null,
    [episodes, selectedEpisodeId]
  );

  const visibleCuts = useMemo(() => {
    return cuts.filter((c) => {
      if (filterMode === "review") return c.lane_state === "awaiting_review";
      if (filterMode === "blocked") {
        return c.lane_state === "waiting_upstream" || c.lane_state === "blocked_upstream_error";
      }
      if (filterMode === "approved") return c.lane_state === "approved";
      return true;
    });
  }, [cuts, filterMode]);

  const submitDecision = async (decision: ReviewDecision) => {
    if (!detail || !detail.active_gate) return;
    setSubmitting(true);
    setToast(null);
    try {
      const res = await fetch(`${API_BASE}/api/cuts/${detail.id}/resume`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          expected_gate: detail.active_gate,
          decision,
          prompt_delta: promptDelta,
          reviewer_id: reviewerId.trim() || "director_01",
        }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }));
        throw new Error(err.detail || "Failed to enqueue decision");
      }
      setToast({ kind: "ok", text: `Queued "${decision}" for worker (${detail.active_gate}).` });
      await Promise.all([fetchCuts(selectedEpisodeId), fetchDetail(detail.id)]);
    } catch (err) {
      setToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Failed to submit decision.",
      });
    } finally {
      setSubmitting(false);
    }
  };

  const budgetPct = activeEpisode
    ? Math.min(100, (activeEpisode.spent_usd / Math.max(0.01, activeEpisode.budget_cap_usd)) * 100)
    : 0;

  const driftScore = detail?.latest_critic?.drift_score ?? null;
  const maxDrift = detail?.max_drift_score ?? 0.25;
  const driftExceeded = driftScore !== null && driftScore > maxDrift;
  const decisionLocked = Boolean(detail?.pending_command) || !detail?.active_gate || submitting;

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (e.key === " ") {
        const v = videoRef.current;
        if (v) {
          e.preventDefault();
          if (v.paused) void v.play();
          else v.pause();
        }
      } else if (e.key === "j" || e.key === "J") {
        const idx = visibleCuts.findIndex((c) => c.id === selectedCutId);
        if (idx >= 0 && idx < visibleCuts.length - 1) setSelectedCutId(visibleCuts[idx + 1].id);
      } else if (e.key === "k" || e.key === "K") {
        const idx = visibleCuts.findIndex((c) => c.id === selectedCutId);
        if (idx > 0) setSelectedCutId(visibleCuts[idx - 1].id);
      } else if (e.key === "a" || e.key === "A") {
        approveBtnRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [visibleCuts, selectedCutId]);

  return (
    <div className={`${isEmbedded ? "h-[calc(100vh-105px)]" : "min-h-screen"} bg-zinc-950 text-zinc-100 flex flex-col font-sans`}>
      {!isEmbedded && (
      <header className="border-b border-zinc-800 bg-zinc-900/90 px-4 py-3 flex flex-wrap items-center gap-4">
        <div className="font-semibold tracking-tight text-zinc-50">
          Anime Studio <span className="text-zinc-400 font-normal">/ Director Gate</span>
        </div>

        <select
          className="bg-zinc-950 border border-zinc-700 rounded px-2.5 py-1.5 text-sm"
          value={selectedSlug}
          onChange={(e) => setSelectedSlug(e.target.value)}
        >
          {projects.map((p) => (
            <option key={p.id} value={p.slug}>
              {p.title} (Bible v{p.active_bible_version ?? "?"})
            </option>
          ))}
        </select>

        <select
          className="bg-zinc-950 border border-zinc-700 rounded px-2.5 py-1.5 text-sm"
          value={selectedEpisodeId}
          onChange={(e) => setSelectedEpisodeId(e.target.value)}
        >
          {episodes.map((ep) => (
            <option key={ep.id} value={ep.id}>
              Ep {ep.ep_number}: {ep.title} ({ep.review_count} review)
            </option>
          ))}
        </select>

        {activeEpisode && (
          <div className="flex items-center gap-3 ml-auto text-xs">
            {activeEpisode.expiring_draft_count > 0 && (
              <span className="px-2 py-1 rounded border border-amber-500/40 bg-amber-500/15 text-amber-300">
                {activeEpisode.expiring_draft_count} draft(s) expire under 48h
              </span>
            )}
            <div className="flex items-center gap-2">
              <span className="text-zinc-400">
                Budget: ${activeEpisode.spent_usd.toFixed(2)} / ${activeEpisode.budget_cap_usd.toFixed(2)}
              </span>
              <div className="w-24 h-2 bg-zinc-800 rounded overflow-hidden">
                <div
                  className={budgetPct > 85 ? "h-full bg-rose-500" : "h-full bg-emerald-500"}
                  style={{ width: `${budgetPct}%` }}
                />
              </div>
            </div>
            <input
              type="text"
              value={reviewerId}
              onChange={(e) => setReviewerId(e.target.value)}
              aria-label="Reviewer ID"
              placeholder="reviewer_id"
              className="w-28 bg-zinc-950 border border-zinc-700 rounded px-2 py-1 text-xs"
            />
          </div>
        )}
      </header>
      )}

      <div className="flex-1 grid grid-cols-1 lg:grid-cols-12 min-h-0">
        <aside className="lg:col-span-3 border-r border-zinc-800 flex flex-col min-h-0">
          <div className="p-2 border-b border-zinc-800 flex gap-1">
            {(["all", "review", "blocked", "approved"] as const).map((tab) => (
              <button
                key={tab}
                onClick={() => setFilterMode(tab)}
                className={`flex-1 py-1 text-xs rounded capitalize transition ${
                  filterMode === tab
                    ? "bg-zinc-100 text-zinc-900 font-medium"
                    : "bg-zinc-900 text-zinc-400 hover:bg-zinc-800"
                }`}
              >
                {tab}
              </button>
            ))}
          </div>

          <div className="flex-1 overflow-y-auto divide-y divide-zinc-800/80">
            {visibleCuts.map((cut) => {
              const selected = cut.id === selectedCutId;
              const isChain = cut.continuity !== "independent" || cut.lane_depth > 0;
              return (
                <button
                  key={cut.id}
                  onClick={() => setSelectedCutId(cut.id)}
                  className={`w-full text-left px-3 py-2.5 transition ${
                    selected ? "bg-zinc-800/90" : "hover:bg-zinc-900"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-sm font-semibold">
                      {cut.scene_code}-{cut.cut_code}
                    </span>
                    <span
                      className={`text-[10px] px-1.5 py-0.5 rounded border ${LANE_BADGE_STYLES[cut.lane_state]}`}
                    >
                      {cut.lane_state.replace(/_/g, " ")}
                    </span>
                  </div>

                  <div className="mt-1 flex items-center gap-2 text-[11px] text-zinc-400">
                    <span>{cut.duration_sec}s</span>
                    <span>•</span>
                    <span>{cut.active_model === "kling_4_0" ? "Kling 4.0" : "Kling 4.5"}</span>
                    {cut.latest_drift_score !== null && (
                      <>
                        <span>•</span>
                        <span
                          className={
                            cut.latest_drift_score > cut.max_drift_score
                              ? "text-rose-400 font-mono"
                              : "text-emerald-400 font-mono"
                          }
                        >
                          drift {cut.latest_drift_score.toFixed(2)}
                        </span>
                      </>
                    )}
                  </div>

                  <div className="mt-1 text-[10px] text-zinc-500 truncate">
                    {isChain ? `Chain: ${cut.lane_path}` : "Independent (parallel lane)"}
                  </div>
                  {cut.pending_command_status && (
                    <div className="mt-1 text-[10px] text-sky-400">
                      Worker action: {cut.pending_command_status}
                    </div>
                  )}
                </button>
              );
            })}
            {visibleCuts.length === 0 && (
              <div className="p-6 text-center text-xs text-zinc-500">No cuts match this filter.</div>
            )}
          </div>
        </aside>

        <main className="lg:col-span-5 border-r border-zinc-800 p-4 overflow-y-auto space-y-4">
          {!detail ? (
            <div className="text-sm text-zinc-500">Select a cut to inspect assets and critic scores.</div>
          ) : (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-lg font-semibold font-mono">
                    {detail.scene_code}-{detail.cut_code}
                    <span className="ml-2 text-xs font-sans font-normal text-zinc-400">
                      {detail.shot_category ?? "cut"} • {detail.duration_sec}s • {detail.continuity}
                    </span>
                  </h2>
                  <p className="text-xs text-zinc-400">
                    KF tries {detail.keyframe_attempts}/{detail.max_keyframe_attempts} • Draft tries{" "}
                    {detail.draft_attempts}/{detail.max_draft_attempts} • Model:{" "}
                    <span className="text-zinc-200">{detail.active_model}</span>
                  </p>
                </div>

                {detail.draft_hours_left !== null && (
                  <span
                    className={`text-xs px-2 py-1 rounded border ${
                      detail.draft_hours_left <= 48
                        ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                        : "border-zinc-700 bg-zinc-900 text-zinc-300"
                    }`}
                  >
                    {detail.draft_hours_left <= 0
                      ? "Draft expired"
                      : `Draft expires in ${Math.round(detail.draft_hours_left)}h`}
                  </span>
                )}
              </div>

              {(detail.media_urls.draft_video || detail.media_urls.composited_video) && (
                <div className="space-y-1.5">
                  <div className="text-xs uppercase tracking-wider text-zinc-400">
                    {detail.media_urls.composited_video ? "Composited Master" : "480p Draft Preview"}
                  </div>
                  <video
                    ref={videoRef}
                    key={detail.media_urls.composited_video || detail.media_urls.draft_video}
                    src={detail.media_urls.composited_video || detail.media_urls.draft_video || undefined}
                    controls
                    loop
                    playsInline
                    className="w-full rounded border border-zinc-800 bg-black aspect-video"
                  />
                </div>
              )}

              <div className="grid grid-cols-2 gap-3">
                <MediaCard label="Start Keyframe" url={detail.media_urls.start_frame} onZoom={onOpenLightbox} />
                <MediaCard label="End Keyframe" url={detail.media_urls.end_frame} onZoom={onOpenLightbox} />
                {detail.media_urls.prev_last_frame && (
                  <MediaCard
                    label={`Prev Last Frame (${detail.prev_cut_code ?? "upstream"})`}
                    url={detail.media_urls.prev_last_frame}
                    onZoom={onOpenLightbox}
                  />
                )}
                <MediaCard label="Project Style Plate" url={detail.media_urls.style_plate} onZoom={onOpenLightbox} />
              </div>
            </>
          )}
        </main>

        <section className="lg:col-span-4 p-4 overflow-y-auto space-y-4">
          {detail && (
            <>
              <div className="rounded-lg border border-zinc-800 bg-zinc-900/70 p-3 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-xs uppercase tracking-wider text-zinc-400">
                    Continuity Critic Drift
                  </span>
                  <span
                    className={`font-mono text-sm font-semibold ${
                      driftScore === null
                        ? "text-zinc-500"
                        : driftExceeded
                        ? "text-rose-400"
                        : "text-emerald-400"
                    }`}
                  >
                    {driftScore === null ? "pending" : `${driftScore.toFixed(3)} / ${maxDrift.toFixed(2)}`}
                  </span>
                </div>

                {driftScore !== null && (
                  <div className="relative h-2.5 bg-zinc-800 rounded overflow-hidden">
                    <div
                      className={driftExceeded ? "h-full bg-rose-500" : "h-full bg-emerald-500"}
                      style={{ width: `${Math.min(100, driftScore * 100)}%` }}
                    />
                    <div
                      className="absolute top-0 bottom-0 w-0.5 bg-zinc-100"
                      style={{ left: `${Math.min(100, maxDrift * 100)}%` }}
                      title={`max_drift_score: ${maxDrift}`}
                    />
                  </div>
                )}

                {detail.latest_critic && detail.latest_critic.findings_json.length > 0 && (
                  <ul className="space-y-1.5 pt-1">
                    {detail.latest_critic.findings_json.map((item, idx) => {
                      if (typeof item === "string") {
                        return (
                          <li key={idx} className="text-xs text-zinc-300 bg-zinc-950 rounded px-2 py-1.5">
                            {item}
                          </li>
                        );
                      }
                      const sev = (item.severity ?? "info").toLowerCase();
                      return (
                        <li
                          key={idx}
                          className="text-xs bg-zinc-950 border border-zinc-800 rounded px-2.5 py-1.5 space-y-0.5"
                        >
                          <div className="flex items-center gap-1.5">
                            <span
                              className={`text-[10px] uppercase px-1 rounded border ${
                                SEVERITY_STYLES[sev] ?? SEVERITY_STYLES.info
                              }`}
                            >
                              {sev}
                            </span>
                            {item.timestamp_sec !== null && item.timestamp_sec !== undefined && (
                              <button
                                type="button"
                                onClick={() => {
                                  const v = videoRef.current;
                                  if (v && item.timestamp_sec !== null && item.timestamp_sec !== undefined) {
                                    v.currentTime = item.timestamp_sec;
                                    void v.play();
                                  }
                                }}
                                title="Seek video to timestamp"
                                className="font-mono text-[10px] text-indigo-300 hover:underline"
                              >
                                t={item.timestamp_sec}s
                              </button>
                            )}
                            {item.origin && (
                              <span className="text-[10px] text-zinc-500">{item.origin}</span>
                            )}
                          </div>
                          <p className="text-zinc-200">{item.description}</p>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>

              <div className="rounded-lg border border-zinc-800 bg-zinc-900/70 p-3 space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs uppercase tracking-wider text-zinc-400">
                    Gate Decision
                  </span>
                  <span className="text-xs font-mono text-amber-300">
                    {detail.active_gate ?? detail.status}
                  </span>
                </div>

                <label className="block space-y-1">
                  <span className="text-[11px] text-zinc-400">
                    Prompt Patch Delta (sent on Retry / Regen)
                  </span>
                  <textarea
                    rows={3}
                    value={promptDelta}
                    onChange={(e) => setPromptDelta(e.target.value)}
                    disabled={decisionLocked}
                    placeholder="Keep right-ear stud locked across head lift..."
                    className="w-full rounded bg-zinc-950 border border-zinc-700 p-2 text-xs text-zinc-100 focus:outline-none focus:border-zinc-500 disabled:opacity-50"
                  />
                </label>

                {detail.pending_command && (
                  <div className="text-xs rounded border border-sky-500/40 bg-sky-500/10 text-sky-300 px-2.5 py-1.5">
                    Action <strong>{detail.pending_command.decision}</strong> is{" "}
                    {detail.pending_command.status} on worker.
                  </div>
                )}

                {toast && (
                  <div
                    className={`text-xs rounded border px-2.5 py-1.5 ${
                      toast.kind === "ok"
                        ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                        : "border-rose-500/40 bg-rose-500/10 text-rose-300"
                    }`}
                  >
                    {toast.text}
                  </div>
                )}

                <div className="grid grid-cols-1 gap-2">
                  {detail.allowed_decisions.includes("approve") && (
                    <button
                      ref={approveBtnRef}
                      disabled={decisionLocked}
                      onClick={() => void submitDecision("approve")}
                      className="w-full py-2 rounded bg-emerald-600 hover:bg-emerald-500 disabled:opacity-40 text-sm font-medium text-white transition focus:ring-2 focus:ring-emerald-300"
                    >
                      {detail.active_gate === "keyframe_gate"
                        ? "Approve Keyframes -> Generate 480p Draft"
                        : `Approve Draft -> 1080p Final (~$${detail.estimated_final_usd.toFixed(2)})`}
                    </button>
                  )}

                  {detail.allowed_decisions.includes("retry_video") && (
                    <button
                      disabled={decisionLocked}
                      onClick={() => void submitDecision("retry_video")}
                      className="w-full py-1.5 rounded bg-amber-600/80 hover:bg-amber-600 disabled:opacity-40 text-xs font-medium text-white transition"
                    >
                      Retry 480p Draft with Patch Delta
                    </button>
                  )}

                  {detail.allowed_decisions.includes("regen_keyframe") && (
                    <button
                      disabled={decisionLocked}
                      onClick={() => void submitDecision("regen_keyframe")}
                      className="w-full py-1.5 rounded bg-indigo-600/80 hover:bg-indigo-600 disabled:opacity-40 text-xs font-medium text-white transition"
                    >
                      Regenerate Keyframes (Image 4.0)
                    </button>
                  )}

                  {detail.allowed_decisions.includes("route_kling_4_0") && (
                    <button
                      disabled={decisionLocked}
                      onClick={() => void submitDecision("route_kling_4_0")}
                      className="w-full py-1.5 rounded bg-sky-600/80 hover:bg-sky-600 disabled:opacity-40 text-xs font-medium text-white transition"
                    >
                      Route Shot to Kling 4.0 (Multimodal Refs)
                    </button>
                  )}

                  {detail.allowed_decisions.includes("abort") && (
                    <button
                      disabled={decisionLocked}
                      onClick={() => void submitDecision("abort")}
                      className="w-full py-1.5 rounded border border-rose-500/40 text-rose-300 hover:bg-rose-500/15 disabled:opacity-40 text-xs transition"
                    >
                      Abort / Escalate to Manual Fix
                    </button>
                  )}
                </div>
              </div>

              <div className="space-y-1.5">
                <div className="text-xs uppercase tracking-wider text-zinc-500">Audit Trail</div>
                <div className="space-y-1 max-h-48 overflow-y-auto">
                  {detail.reviews.map((r) => (
                    <div
                      key={r.id}
                      className="text-[11px] bg-zinc-900 border border-zinc-800 rounded px-2.5 py-1.5 flex items-center justify-between gap-2"
                    >
                      <span className="truncate">
                        <span className="text-zinc-400">{r.gate}</span> • {r.reviewer_id}
                      </span>
                      <span className="font-mono text-zinc-200 shrink-0">{r.decision}</span>
                    </div>
                  ))}
                </div>
              </div>
            </>
          )}
        </section>
      </div>
    </div>
  );
}

function MediaCard({
  label,
  url,
  onZoom,
}: {
  label: string;
  url: string | null;
  onZoom?: (url: string, caption: string) => void;
}) {
  return (
    <div className="space-y-1">
      <div className="text-[11px] text-zinc-400 truncate">{label}</div>
      {url ? (
        <img
          src={url}
          alt={label}
          onClick={() => onZoom?.(url, label)}
          className={`w-full aspect-video object-cover rounded border border-zinc-800 bg-zinc-900 ${
            onZoom ? "cursor-zoom-in hover:border-indigo-500/60" : ""
          }`}
        />
      ) : (
        <div className="w-full aspect-video rounded border border-dashed border-zinc-800 bg-zinc-900/40 flex items-center justify-center text-[11px] text-zinc-600">
          Not generated
        </div>
      )}
    </div>
  );
}

