import { CheckCircle2, X, XCircle } from "lucide-react";
import { useSystemStatus } from "../api/hooks";
import { useStudioStore } from "../store/studioStore";

function HealthRow({ label, value, ok }: { label: string; value: string; ok?: boolean }) {
  return (
    <div className="flex items-center justify-between border-b border-zinc-800/80 py-2.5 text-xs">
      <span className="text-zinc-400">{label}</span>
      <span className="inline-flex items-center gap-1.5 font-mono text-zinc-200">
        {ok === true && <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />}
        {ok === false && <XCircle className="h-3.5 w-3.5 text-rose-400" />}
        {value}
      </span>
    </div>
  );
}

export default function SettingsDrawer() {
  const { settingsDrawerOpen, setSettingsDrawerOpen } = useStudioStore();
  const { data: status } = useSystemStatus();

  if (!settingsDrawerOpen) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/50">
      <aside className="flex h-full w-full max-w-sm flex-col border-l border-zinc-800 bg-zinc-950 shadow-2xl">
        <div className="flex items-center justify-between border-b border-zinc-800 px-4 py-3">
          <h2 className="text-sm font-semibold text-zinc-100">System Health & Settings</h2>
          <button
            onClick={() => setSettingsDrawerOpen(false)}
            className="rounded p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="p-4 space-y-1">
          <p className="mb-2 text-[11px] uppercase tracking-wider text-zinc-500">Runtime Status (Read-Only)</p>
          <HealthRow label="Video Provider Backend" value={status?.provider_backend ?? "…"} />
          <HealthRow label="Text-LLM Provider" value={status?.llm_provider ?? "…"} />
          <HealthRow label="PostgreSQL Pool" value={status?.db_ok ? "connected" : "down"} ok={status?.db_ok} />
          <HealthRow label="MinIO / Object Store" value={status?.minio_ok ? "connected" : "down"} ok={status?.minio_ok} />
          <HealthRow
            label="fal.ai Webhook Auth"
            value={status?.webhook_configured ? "configured" : "not set"}
            ok={status?.webhook_configured}
          />
          <HealthRow
            label="Last Webhook Event"
            value={status?.last_webhook_at ? new Date(status.last_webhook_at).toLocaleString() : "none"}
          />
          <HealthRow label="FFmpeg x264 Threads" value={String(status?.x264_threads ?? 4)} />
          <HealthRow label="Auto-Retry Draft" value={status?.auto_retry_draft ? "ON" : "OFF (Safe)"} ok={!status?.auto_retry_draft} />

          <div className="pt-4">
            <p className="mb-2 text-[11px] uppercase tracking-wider text-zinc-500">Pricing Reference</p>
            <HealthRow label="Image 4.0 (2K still)" value={`$${(status?.image_4_0_rate_usd ?? 0.04).toFixed(3)}/img`} />
            <HealthRow label="Kling 4.5 Draft (480p)" value={`$${(status?.draft_480p_rate_usd_per_sec ?? 0.066).toFixed(3)}/s`} />
            <HealthRow label="Kling 4.5 Final (1080p)" value={`$${(status?.final_1080p_rate_usd_per_sec ?? 0.246).toFixed(3)}/s`} />
          </div>
          <p className="pt-4 text-[11px] text-zinc-500">
            API secrets stay server-side in environment variables and are never exposed to the browser.
          </p>
        </div>
      </aside>
    </div>
  );
}

