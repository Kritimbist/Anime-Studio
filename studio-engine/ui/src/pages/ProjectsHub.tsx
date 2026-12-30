import { useState } from "react";
import { Film, Plus, X } from "lucide-react";
import { useCreateProject, useProjects } from "../api/hooks";
import { useStudioStore } from "../store/studioStore";

function slugify(input: string): string {
  return input
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 48);
}

export default function ProjectsHub() {
  const { data: projects = [], isLoading } = useProjects();
  const createProject = useCreateProject();
  const { setProjectSlug, setActiveTab } = useStudioStore();

  const [modalOpen, setModalOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [slug, setSlug] = useState("");
  const [slugEdited, setSlugEdited] = useState(false);
  const [aspectRatio, setAspectRatio] = useState("16:9");
  const [fps, setFps] = useState(24);
  const [budget, setBudget] = useState(75);
  const [provider, setProvider] = useState("mock");
  const [err, setErr] = useState<string | null>(null);

  const handleOpen = (pSlug: string) => {
    setProjectSlug(pSlug);
    setActiveTab("script");
  };

  const handleCreate = async () => {
    setErr(null);
    try {
      const created = await createProject.mutateAsync({
        title: title.trim(),
        slug: (slug || slugify(title)).trim(),
        target_aspect_ratio: aspectRatio,
        target_fps: fps,
        default_ep_budget_usd: budget,
        default_video_provider: provider,
      });
      setModalOpen(false);
      setTitle("");
      setSlug("");
      setSlugEdited(false);
      setProjectSlug(created.slug);
      setActiveTab("script");
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Failed to create project");
    }
  };

  return (
    <div className="mx-auto max-w-6xl p-6 space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold text-zinc-100">Projects Hub</h1>
          <p className="text-xs text-zinc-400">
            Isolated anime series workspaces with separate Bibles, Settei, and budget ledgers.
          </p>
        </div>
        <button
          onClick={() => setModalOpen(true)}
          className="inline-flex items-center gap-1.5 rounded-md bg-indigo-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-indigo-500"
        >
          <Plus className="h-4 w-4" />
          New Project
        </button>
      </div>

      {isLoading ? (
        <p className="text-xs text-zinc-500">Loading projects…</p>
      ) : projects.length === 0 ? (
        <div className="rounded-xl border border-dashed border-zinc-800 bg-zinc-900/40 py-16 text-center space-y-3">
          <Film className="mx-auto h-8 w-8 text-zinc-600" />
          <p className="text-sm text-zinc-300">No anime projects yet</p>
          <button
            onClick={() => setModalOpen(true)}
            className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
          >
            Create your first series
          </button>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {projects.map((p) => (
            <button
              key={p.id}
              onClick={() => handleOpen(p.slug)}
              className="group overflow-hidden rounded-xl border border-zinc-800 bg-zinc-900/70 text-left transition hover:border-indigo-500/60"
            >
              <div className="aspect-video w-full bg-zinc-950 overflow-hidden flex items-center justify-center">
                {p.style_plate_url ? (
                  <img
                    src={p.style_plate_url}
                    alt={p.title}
                    className="h-full w-full object-cover transition group-hover:scale-[1.02]"
                  />
                ) : (
                  <Film className="h-8 w-8 text-zinc-700" />
                )}
              </div>
              <div className="p-4 space-y-1.5">
                <div className="flex items-center justify-between gap-2">
                  <h2 className="truncate text-sm font-semibold text-zinc-100">{p.title}</h2>
                  <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[10px] text-zinc-300">
                    v{p.active_bible_version ?? 1}
                  </span>
                </div>
                <p className="font-mono text-[11px] text-zinc-500">{p.slug}</p>
                <div className="flex items-center justify-between pt-2 text-[11px] text-zinc-400">
                  <span>{p.episode_count} episode(s)</span>
                  <span className="tabular-nums">${(p.total_spent_usd ?? 0).toFixed(2)} spent</span>
                </div>
              </div>
            </button>
          ))}
        </div>
      )}

      {modalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <div className="w-full max-w-md rounded-xl border border-zinc-800 bg-zinc-950 p-5 space-y-4 shadow-2xl">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold text-zinc-100">Create Anime Project</h2>
              <button onClick={() => setModalOpen(false)} className="text-zinc-400 hover:text-zinc-200">
                <X className="h-4 w-4" />
              </button>
            </div>
            {err && <p className="rounded bg-rose-950/60 border border-rose-900 p-2 text-xs text-rose-300">{err}</p>}
            <div className="space-y-3 text-xs">
              <label className="block space-y-1">
                <span className="text-zinc-400">Series Title</span>
                <input
                  value={title}
                  onChange={(e) => {
                    setTitle(e.target.value);
                    if (!slugEdited) setSlug(slugify(e.target.value));
                  }}
                  placeholder="Rainy Rooftop Drama"
                  className="w-full rounded border border-zinc-800 bg-zinc-900 px-2.5 py-1.5 text-zinc-100"
                />
              </label>
              <label className="block space-y-1">
                <span className="text-zinc-400">Project Slug</span>
                <input
                  value={slug}
                  onChange={(e) => {
                    setSlugEdited(true);
                    setSlug(e.target.value.toLowerCase());
                  }}
                  placeholder="rainy_rooftop_drama"
                  className="w-full rounded border border-zinc-800 bg-zinc-900 px-2.5 py-1.5 font-mono text-zinc-100"
                />
              </label>
              <div className="grid grid-cols-3 gap-2">
                <label className="block space-y-1">
                  <span className="text-zinc-400">Aspect</span>
                  <select
                    value={aspectRatio}
                    onChange={(e) => setAspectRatio(e.target.value)}
                    className="w-full rounded border border-zinc-800 bg-zinc-900 px-2 py-1.5 text-zinc-100"
                  >
                    <option value="16:9">16:9</option>
                    <option value="21:9">21:9</option>
                    <option value="9:16">9:16</option>
                  </select>
                </label>
                <label className="block space-y-1">
                  <span className="text-zinc-400">FPS</span>
                  <input
                    type="number"
                    value={fps}
                    onChange={(e) => setFps(Number(e.target.value))}
                    className="w-full rounded border border-zinc-800 bg-zinc-900 px-2 py-1.5 text-zinc-100"
                  />
                </label>
                <label className="block space-y-1">
                  <span className="text-zinc-400">Ep Cap ($)</span>
                  <input
                    type="number"
                    value={budget}
                    onChange={(e) => setBudget(Number(e.target.value))}
                    className="w-full rounded border border-zinc-800 bg-zinc-900 px-2 py-1.5 text-zinc-100"
                  />
                </label>
              </div>
              <label className="block space-y-1">
                <span className="text-zinc-400">Default Video Provider</span>
                <select
                  value={provider}
                  onChange={(e) => setProvider(e.target.value)}
                  className="w-full rounded border border-zinc-800 bg-zinc-900 px-2.5 py-1.5 text-zinc-100"
                >
                  <option value="mock">mock ($0 test mode)</option>
                  <option value="fal">fal</option>
                  <option value="runware">runware</option>
                  <option value="kie">kie</option>
                </select>
              </label>
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <button
                onClick={() => setModalOpen(false)}
                className="rounded-md border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300"
              >
                Cancel
              </button>
              <button
                disabled={!title.trim() || createProject.isPending}
                onClick={handleCreate}
                className="rounded-md bg-indigo-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
              >
                {createProject.isPending ? "Creating…" : "Create Project"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

