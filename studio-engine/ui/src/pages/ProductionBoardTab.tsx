import { useMemo, useState } from "react";
import { ArrowRight, GitBranch, Table2 } from "lucide-react";
import { useCuts, useGenerationJobs } from "../api/hooks";
import type { CutListItem } from "../api/types";
import { useStudioStore } from "../store/studioStore";

function laneBadge(state: CutListItem["lane_state"]): string {
  switch (state) {
    case "approved":
      return "bg-emerald-500/15 text-emerald-300 border-emerald-500/30";
    case "awaiting_review":
      return "bg-amber-500/15 text-amber-300 border-amber-500/30";
    case "running":
      return "bg-indigo-500/20 text-indigo-300 border-indigo-500/30";
    case "error":
    case "blocked_upstream_error":
      return "bg-rose-500/15 text-rose-300 border-rose-500/30";
    case "waiting_upstream":
      return "bg-sky-500/15 text-sky-300 border-sky-500/30";
    case "draft":
      return "bg-zinc-800 text-zinc-400 border-zinc-700";
    default:
      return "bg-zinc-800 text-zinc-200 border-zinc-700";
  }
}

export default function ProductionBoardTab() {
  const { episodeId, setActiveTab } = useStudioStore();
  const { data: cuts = [] } = useCuts(episodeId);
  const { data: genJobs = [] } = useGenerationJobs(episodeId);
  const [view, setView] = useState<"lanes" | "table">("lanes");

  const kpis = useMemo(() => {
    return {
      total: cuts.length,
      ready: cuts.filter((c) => c.lane_state === "ready").length,
      running: cuts.filter((c) => c.lane_state === "running").length,
      review: cuts.filter((c) => c.lane_state === "awaiting_review").length,
      approved: cuts.filter((c) => c.lane_state === "approved").length,
      errors: cuts.filter((c) => c.lane_state === "error" || c.lane_state === "blocked_upstream_error").length,
      expiring: cuts.filter((c) => c.draft_hours_left !== null && c.draft_hours_left <= 48 && c.draft_hours_left > 0).length,
    };
  }, [cuts]);

  const { independentCuts, chainLanes } = useMemo(() => {
    const byRoot = new Map<string, CutListItem[]>();
    for (const c of cuts) {
      const list = byRoot.get(c.lane_root_id) ?? [];
      list.push(c);
      byRoot.set(c.lane_root_id, list);
    }
    const indep: CutListItem[] = [];
    const chains: CutListItem[][] = [];
    for (const list of byRoot.values()) {
      list.sort((a, b) => a.lane_depth - b.lane_depth || a.seq_order - b.seq_order);
      if (list.length === 1 && list[0].continuity === "independent") {
        indep.push(list[0]);
      } else {
        chains.push(list);
      }
    }
    return { independentCuts: indep, chainLanes: chains };
  }, [cuts]);

  if (!episodeId) return <p className="p-8 text-xs text-zinc-500">Select an episode first.</p>;

  return (
    <div className="mx-auto max-w-6xl p-5 space-y-5">
      {/* KPI Strip */}
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 lg:grid-cols-7">
        {[
          ["Total", kpis.total, "text-zinc-100"],
          ["Ready", kpis.ready, "text-sky-300"],
          ["Running", kpis.running, "text-indigo-300"],
          ["Review", kpis.review, "text-amber-300"],
          ["Approved", kpis.approved, "text-emerald-300"],
          ["Errors", kpis.errors, "text-rose-300"],
          ["Expiring ≤48h", kpis.expiring, "text-amber-300"],
        ].map(([label, val, color]) => (
          <div key={String(label)} className="rounded-lg border border-zinc-800 bg-zinc-900/70 p-3">
            <p className="text-[10px] uppercase tracking-wider text-zinc-500">{label}</p>
            <p className={`mt-1 text-lg font-semibold tabular-nums ${color}`}>{val}</p>
          </div>
        ))}
      </div>

      {/* View Toggle */}
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-semibold text-zinc-100">Pipeline Lanes</h2>
        <div className="flex rounded-md border border-zinc-800 bg-zinc-900 p-0.5 text-xs">
          <button
            onClick={() => setView("lanes")}
            className={`inline-flex items-center gap-1 rounded px-2.5 py-1 ${view === "lanes" ? "bg-zinc-800 text-zinc-100" : "text-zinc-400"}`}
          >
            <GitBranch className="h-3.5 w-3.5" /> Lanes
          </button>
          <button
            onClick={() => setView("table")}
            className={`inline-flex items-center gap-1 rounded px-2.5 py-1 ${view === "table" ? "bg-zinc-800 text-zinc-100" : "text-zinc-400"}`}
          >
            <Table2 className="h-3.5 w-3.5" /> Table
          </button>
        </div>
      </div>

      {view === "lanes" ? (
        <div className="space-y-5">
          {chainLanes.length > 0 && (
            <section className="space-y-2">
              <h3 className="text-[11px] uppercase tracking-wider text-zinc-500">
                Sequential Continuity Chains
              </h3>
              <div className="space-y-2">
                {chainLanes.map((chain) => (
                  <div key={chain[0].lane_root_id} className="flex items-center gap-2 overflow-x-auto rounded-lg border border-zinc-800 bg-zinc-900/40 p-3">
                    {chain.map((c, idx) => (
                      <div key={c.id} className="flex items-center gap-2 shrink-0">
                        <button
                          onClick={() => setActiveTab(c.lane_state === "awaiting_review" ? "director" : "storyboard")}
                          className={`w-44 rounded-lg border p-2.5 text-left ${laneBadge(c.lane_state)}`}
                        >
                          <div className="flex items-center justify-between text-xs font-mono font-semibold">
                            <span>{c.scene_code}-{c.cut_code}</span>
                            <span>{c.duration_sec}s</span>
                          </div>
                          <p className="mt-1 text-[10px] opacity-85">{c.lane_state}</p>
                        </button>
                        {idx < chain.length - 1 && <ArrowRight className="h-4 w-4 text-zinc-600" />}
                      </div>
                    ))}
                  </div>
                ))}
              </div>
            </section>
          )}

          <section className="space-y-2">
            <h3 className="text-[11px] uppercase tracking-wider text-zinc-500">
              Independent Cuts (Parallel Fan-Out)
            </h3>
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
              {independentCuts.map((c) => (
                <button
                  key={c.id}
                  onClick={() => setActiveTab(c.lane_state === "awaiting_review" ? "director" : "storyboard")}
                  className={`rounded-lg border p-3 text-left ${laneBadge(c.lane_state)}`}
                >
                  <div className="flex items-center justify-between text-xs font-mono font-semibold">
                    <span>{c.scene_code}-{c.cut_code}</span>
                    <span>{c.duration_sec}s</span>
                  </div>
                  <p className="mt-1 text-[10px] opacity-85">
                    {c.lane_state} • {c.render_mode}
                  </p>
                  {c.latest_drift_score !== null && (
                    <p className="mt-0.5 text-[10px] tabular-nums opacity-75">
                      drift {c.latest_drift_score.toFixed(3)}
                    </p>
                  )}
                </button>
              ))}
            </div>
          </section>
        </div>
      ) : (
        <div className="overflow-x-auto rounded-xl border border-zinc-800">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 bg-zinc-900 text-[10px] uppercase tracking-wider text-zinc-500">
              <tr>
                <th className="p-2.5">Cut</th>
                <th className="p-2.5">Status</th>
                <th className="p-2.5">Lane State</th>
                <th className="p-2.5">Model / Mode</th>
                <th className="p-2.5">Attempts</th>
                <th className="p-2.5">Drift</th>
                <th className="p-2.5">Duration</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/80 bg-zinc-950">
              {cuts.map((c) => (
                <tr key={c.id} className="hover:bg-zinc-900/60">
                  <td className="p-2.5 font-mono text-indigo-300">{c.scene_code}-{c.cut_code}</td>
                  <td className="p-2.5 text-zinc-300">{c.status}</td>
                  <td className="p-2.5">
                    <span className={`rounded border px-1.5 py-0.5 text-[10px] ${laneBadge(c.lane_state)}`}>
                      {c.lane_state}
                    </span>
                  </td>
                  <td className="p-2.5 text-zinc-400">{c.render_mode === "kling_video" ? c.active_model : c.render_mode}</td>
                  <td className="p-2.5 text-zinc-400 tabular-nums">
                    KF {c.keyframe_attempts}/{c.max_keyframe_attempts} • D {c.draft_attempts}/{c.max_draft_attempts}
                  </td>
                  <td className="p-2.5 text-zinc-300 tabular-nums">
                    {c.latest_drift_score !== null ? c.latest_drift_score.toFixed(3) : "—"}
                  </td>
                  <td className="p-2.5 text-zinc-400 tabular-nums">{c.duration_sec}s</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Active Generation Jobs */}
      <section className="space-y-2">
        <h3 className="text-[11px] uppercase tracking-wider text-zinc-500">
          Recent Generation Jobs ({genJobs.length})
        </h3>
        {genJobs.length === 0 ? (
          <p className="text-xs text-zinc-500">No Kling/video generation jobs logged yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-xl border border-zinc-800">
            <table className="w-full text-left text-[11px]">
              <thead className="border-b border-zinc-800 bg-zinc-900 text-[10px] uppercase text-zinc-500">
                <tr>
                  <th className="p-2">Cut</th>
                  <th className="p-2">Stage</th>
                  <th className="p-2">Model</th>
                  <th className="p-2">Status</th>
                  <th className="p-2">Cost</th>
                  <th className="p-2">Error</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-800/80 bg-zinc-950">
                {genJobs.slice(0, 20).map((j) => (
                  <tr key={j.id}>
                    <td className="p-2 font-mono text-zinc-200">{j.scene_code}-{j.cut_code}</td>
                    <td className="p-2 text-zinc-400">{j.job_stage}</td>
                    <td className="p-2 text-zinc-400">{j.model_name}</td>
                    <td className="p-2 text-zinc-300">{j.status}</td>
                    <td className="p-2 tabular-nums text-zinc-300">
                      ${(j.actual_cost_usd ?? j.estimated_cost_usd ?? 0).toFixed(3)}
                    </td>
                    <td className="p-2 text-rose-400 max-w-xs truncate">{j.error_message ?? ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

