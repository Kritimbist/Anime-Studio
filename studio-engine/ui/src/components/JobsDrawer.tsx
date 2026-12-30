import { CheckCircle2, Clock, Loader2, RefreshCw, X, XCircle } from "lucide-react";
import { useUiJobs } from "../api/hooks";
import { useStudioStore } from "../store/studioStore";

function StatusBadge({ status }: { status: string }) {
  if (status === "succeeded")
    return (
      <span className="inline-flex items-center gap-1 rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
        <CheckCircle2 className="h-3 w-3" /> done
      </span>
    );
  if (status === "failed")
    return (
      <span className="inline-flex items-center gap-1 rounded bg-rose-500/15 px-1.5 py-0.5 text-[10px] text-rose-300">
        <XCircle className="h-3 w-3" /> failed
      </span>
    );
  if (status === "running")
    return (
      <span className="inline-flex items-center gap-1 rounded bg-indigo-500/20 px-1.5 py-0.5 text-[10px] text-indigo-300">
        <Loader2 className="h-3 w-3 animate-spin" /> running
      </span>
    );
  return (
    <span className="inline-flex items-center gap-1 rounded bg-zinc-800 px-1.5 py-0.5 text-[10px] text-zinc-300">
      <Clock className="h-3 w-3" /> pending
    </span>
  );
}

export default function JobsDrawer() {
  const { jobsDrawerOpen, setJobsDrawerOpen, projectSlug } = useStudioStore();
  const { data: jobs = [], refetch, isFetching } = useUiJobs(jobsDrawerOpen ? projectSlug : null);

  if (!jobsDrawerOpen) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/50">
      <aside className="flex h-full w-full max-w-md flex-col border-l border-zinc-800 bg-zinc-950 shadow-2xl">
        <div className="flex items-center justify-between border-b border-zinc-800 px-4 py-3">
          <div>
            <h2 className="text-sm font-semibold text-zinc-100">Async UI Jobs</h2>
            <p className="text-[11px] text-zinc-500">
              {projectSlug ? `Project: ${projectSlug}` : "No project selected"}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={() => refetch()}
              className="rounded p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100"
              title="Refresh"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? "animate-spin" : ""}`} />
            </button>
            <button
              onClick={() => setJobsDrawerOpen(false)}
              className="rounded p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-3 space-y-2">
          {jobs.length === 0 ? (
            <p className="py-10 text-center text-xs text-zinc-500">No background UI jobs yet.</p>
          ) : (
            jobs.map((job) => (
              <div key={job.id} className="rounded-lg border border-zinc-800 bg-zinc-900/70 p-3 space-y-1.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-xs font-medium text-zinc-200">{job.job_type}</span>
                  <StatusBadge status={job.status} />
                </div>
                <p className="text-[10px] text-zinc-500">
                  {new Date(job.created_at).toLocaleString()}
                </p>
                {job.error_message && (
                  <p className="rounded bg-rose-950/60 border border-rose-900/60 px-2 py-1 text-[11px] text-rose-300 break-words">
                    {job.error_message}
                  </p>
                )}
              </div>
            ))
          )}
        </div>
      </aside>
    </div>
  );
}

