import { BookOpen, Clapperboard, FileText, Gavel, LayoutGrid, Music } from "lucide-react";
import type { StageTabId } from "../api/types";
import { useCuts, useEpisodes } from "../api/hooks";
import { useStudioStore } from "../store/studioStore";

const TABS: Array<{ id: StageTabId; label: string; icon: typeof FileText }> = [
  { id: "script", label: "1. Script", icon: FileText },
  { id: "bible", label: "2. Bible & Settei", icon: BookOpen },
  { id: "storyboard", label: "3. Storyboard", icon: Clapperboard },
  { id: "production", label: "4. Production", icon: LayoutGrid },
  { id: "director", label: "5. Director Gate", icon: Gavel },
  { id: "audio", label: "6. Audio & Master", icon: Music },
];

export default function StageTabs() {
  const { activeTab, setActiveTab, projectSlug, episodeId } = useStudioStore();
  const { data: episodes = [] } = useEpisodes(projectSlug);
  const { data: cuts = [] } = useCuts(episodeId);

  const activeEp = episodes.find((e) => e.id === episodeId);
  const reviewCount = activeEp?.review_count ?? 0;
  const approvedCount = cuts.filter((c) => c.status === "approved").length;

  return (
    <nav className="flex items-center gap-1 overflow-x-auto border-b border-zinc-800 bg-zinc-950/80 px-4">
      {TABS.map((t) => {
        const Icon = t.icon;
        const active = activeTab === t.id;
        return (
          <button
            key={t.id}
            onClick={() => setActiveTab(t.id)}
            className={`flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2.5 text-xs font-medium transition ${
              active
                ? "border-indigo-400 text-zinc-100"
                : "border-transparent text-zinc-400 hover:text-zinc-200"
            }`}
          >
            <Icon className="h-3.5 w-3.5" />
            <span>{t.label}</span>
            {t.id === "storyboard" && cuts.length > 0 && (
              <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[10px] text-zinc-300">
                {cuts.length}
              </span>
            )}
            {t.id === "director" && reviewCount > 0 && (
              <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] text-amber-300">
                {reviewCount}
              </span>
            )}
            {t.id === "audio" && cuts.length > 0 && (
              <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
                {approvedCount}/{cuts.length}
              </span>
            )}
          </button>
        );
      })}
    </nav>
  );
}

