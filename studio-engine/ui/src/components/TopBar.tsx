import { AlertTriangle, Briefcase, Film, Settings } from "lucide-react";
import { useEpisodes, useProjects, useSystemStatus, useUiJobs } from "../api/hooks";
import { useStudioStore } from "../store/studioStore";

export default function TopBar() {
  const {
    projectSlug,
    episodeId,
    reviewerId,
    setProjectSlug,
    setEpisodeId,
    setActiveTab,
    setReviewerId,
    setJobsDrawerOpen,
    setSettingsDrawerOpen,
  } = useStudioStore();

  const { data: projects = [] } = useProjects();
  const { data: episodes = [] } = useEpisodes(projectSlug);
  const { data: status } = useSystemStatus();
  const { data: uiJobs = [] } = useUiJobs(projectSlug);

  const activeEpisode = episodes.find((e) => e.id === episodeId) ?? null;
  const activeJobCount = uiJobs.filter((j) => j.status === "pending" || j.status === "running").length;
  const isMock = (status?.provider_backend ?? "mock") === "mock";
  const budgetPct = activeEpisode && activeEpisode.budget_cap_usd > 0
    ? Math.min(100, (activeEpisode.spent_usd / activeEpisode.budget_cap_usd) * 100)
    : 0;
  const overBudget = activeEpisode ? activeEpisode.spent_usd >= activeEpisode.budget_cap_usd : false;

  return (
    <header className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-zinc-800 bg-zinc-950 px-4">
      <div className="flex items-center gap-3 min-w-0">
        <button
          onClick={() => setActiveTab("hub")}
          className="flex items-center gap-2 text-sm font-semibold text-zinc-100 hover:text-indigo-300 transition shrink-0"
        >
          <Film className="h-4 w-4 text-indigo-400" />
          <span>Studio OS</span>
        </button>

        <span className="text-zinc-700">/</span>

        <select
          value={projectSlug ?? ""}
          onChange={(e) => setProjectSlug(e.target.value || null)}
          className="rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-xs text-zinc-200 max-w-[200px]"
        >
          <option value="">Select Project…</option>
          {projects.map((p) => (
            <option key={p.id} value={p.slug}>
              {p.title}
            </option>
          ))}
        </select>

        {projectSlug && (
          <select
            value={episodeId ?? ""}
            onChange={(e) => setEpisodeId(e.target.value || null)}
            className="rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-xs text-zinc-200 max-w-[180px]"
          >
            <option value="">Select Episode…</option>
            {episodes.map((ep) => (
              <option key={ep.id} value={ep.id}>
                EP{String(ep.ep_number).padStart(2, "0")} — {ep.title}
              </option>
            ))}
          </select>
        )}
      </div>

      <div className="flex items-center gap-2.5 shrink-0">
        <span
          className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium border ${
            isMock
              ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
              : "border-amber-500/40 bg-amber-500/10 text-amber-300"
          }`}
        >
          {isMock ? "MOCK MODE ($0)" : `LIVE: ${status?.provider_backend.toUpperCase()}`}
        </span>

        {activeEpisode && (
          <div className="hidden md:flex items-center gap-2 rounded-md border border-zinc-800 bg-zinc-900/70 px-2.5 py-1">
            <div className="w-20 h-1.5 rounded-full bg-zinc-800 overflow-hidden">
              <div
                className={`h-full transition-all ${overBudget ? "bg-rose-500" : budgetPct > 80 ? "bg-amber-500" : "bg-indigo-500"}`}
                style={{ width: `${budgetPct}%` }}
              />
            </div>
            <span className={`text-[11px] tabular-nums ${overBudget ? "text-rose-400" : "text-zinc-300"}`}>
              ${activeEpisode.spent_usd.toFixed(2)} / ${activeEpisode.budget_cap_usd.toFixed(0)}
            </span>
          </div>
        )}

        {activeEpisode && activeEpisode.expiring_draft_count > 0 && (
          <span
            title="Kling 4.5 drafts expiring within 48 hours"
            className="flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-300"
          >
            <AlertTriangle className="h-3 w-3" />
            {activeEpisode.expiring_draft_count}
          </span>
        )}

        <button
          onClick={() => setJobsDrawerOpen(true)}
          className="flex items-center gap-1.5 rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-xs text-zinc-200 hover:border-zinc-700"
        >
          <Briefcase className="h-3.5 w-3.5 text-zinc-400" />
          <span>Jobs</span>
          {activeJobCount > 0 && (
            <span className="rounded-full bg-indigo-500 px-1.5 text-[10px] font-semibold text-white">
              {activeJobCount}
            </span>
          )}
        </button>

        <input
          value={reviewerId}
          onChange={(e) => setReviewerId(e.target.value)}
          placeholder="Reviewer ID"
          title="Reviewer ID recorded in audit trail"
          className="hidden sm:block w-24 rounded-md border border-zinc-800 bg-zinc-900 px-2 py-1 text-xs text-zinc-200 placeholder:text-zinc-600"
        />

        <button
          onClick={() => setSettingsDrawerOpen(true)}
          title="Settings & System Health"
          className="rounded-md border border-zinc-800 bg-zinc-900 p-1.5 text-zinc-400 hover:text-zinc-100 hover:border-zinc-700"
        >
          <Settings className="h-3.5 w-3.5" />
        </button>
      </div>
    </header>
  );
}

