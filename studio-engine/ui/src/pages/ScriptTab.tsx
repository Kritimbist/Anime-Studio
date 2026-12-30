import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowRight, FileText, Plus, Sparkles, Trash2, Upload } from "lucide-react";
import { apiFetch } from "../api/client";
import { useChapters, useCreateEpisode, useEpisodes, useScenes, useUploadDocument } from "../api/hooks";
import { useStudioStore } from "../store/studioStore";

export default function ScriptTab() {
  const qc = useQueryClient();
  const { projectSlug, episodeId, setEpisodeId, setActiveTab, setJobsDrawerOpen } = useStudioStore();
  const { data: chapters = [] } = useChapters(projectSlug);
  const { data: episodes = [] } = useEpisodes(projectSlug);
  const { data: scenes = [] } = useScenes(episodeId);
  const uploadDoc = useUploadDocument(projectSlug);
  const createEp = useCreateEpisode(projectSlug);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const [selectedChapterId, setSelectedChapterId] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState("");
  const [draftContent, setDraftContent] = useState("");
  const [isDirty, setIsDirty] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  const activeChapter = chapters.find((c) => c.id === selectedChapterId) ?? chapters[0] ?? null;

  useEffect(() => {
    if (!activeChapter) return;
    if (selectedChapterId !== activeChapter.id) {
      setSelectedChapterId(activeChapter.id);
      setDraftTitle(activeChapter.title);
      setDraftContent(activeChapter.content_md);
      setIsDirty(false);
    } else if (!isDirty) {
      setDraftTitle(activeChapter.title);
      setDraftContent(activeChapter.content_md);
    }
  }, [activeChapter, selectedChapterId, isDirty]);

  if (!projectSlug) {
    return <p className="p-8 text-xs text-zinc-500">Select or create a project first.</p>;
  }

  const handleFile = async (file: File) => {
    setMsg(null);
    try {
      await uploadDoc.mutateAsync(file);
      setMsg(`Uploaded ${file.name} and split into chapters.`);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "Upload failed");
    }
  };

  const handlePasteChapter = async () => {
    const ch = await apiFetch<{ id: string }>(`/api/projects/${projectSlug}/chapters`, {
      method: "POST",
      body: JSON.stringify({ title: "New Chapter", content_md: "", episode_id: episodeId }),
    });
    await qc.invalidateQueries({ queryKey: ["chapters", projectSlug] });
    setSelectedChapterId(ch.id);
    setDraftTitle("New Chapter");
    setDraftContent("");
    setIsDirty(false);
  };

  const handleSaveChapter = async () => {
    if (!activeChapter) return;
    await apiFetch(`/api/chapters/${activeChapter.id}`, {
      method: "PATCH",
      body: JSON.stringify({ title: draftTitle, content_md: draftContent }),
    });
    setIsDirty(false);
    setMsg("Saved chapter.");
    qc.invalidateQueries({ queryKey: ["chapters", projectSlug] });
  };

  const handleAssignEpisode = async (epId: string) => {
    if (!activeChapter) return;
    let targetEpId = epId || null;
    if (epId === "__new__") {
      const ep = await createEp.mutateAsync({ title: activeChapter.title });
      targetEpId = ep.id;
      setEpisodeId(ep.id);
    }
    await apiFetch(`/api/chapters/${activeChapter.id}`, {
      method: "PATCH",
      body: JSON.stringify({ episode_id: targetEpId }),
    });
    qc.invalidateQueries({ queryKey: ["chapters", projectSlug] });
    if (targetEpId) setEpisodeId(targetEpId);
  };

  const handleSplitScenes = async () => {
    if (!episodeId) {
      setMsg("Assign a chapter to an episode first.");
      return;
    }
    await apiFetch(`/api/episodes/${episodeId}/scenes/generate`, {
      method: "POST",
      body: JSON.stringify({ replace_existing: false }),
    });
    qc.invalidateQueries({ queryKey: ["ui-jobs", projectSlug] });
    setJobsDrawerOpen(true);
  };

  const handleDeleteScene = async (sceneId: string) => {
    await apiFetch(`/api/scenes/${sceneId}`, { method: "DELETE" });
    qc.invalidateQueries({ queryKey: ["scenes", episodeId] });
  };

  return (
    <div className="grid h-[calc(100vh-105px)] grid-cols-1 lg:grid-cols-12 divide-y lg:divide-y-0 lg:divide-x divide-zinc-800">
      {/* Left: Documents & Chapters */}
      <div className="lg:col-span-3 flex flex-col bg-zinc-950/60 overflow-hidden">
        <div className="p-3 border-b border-zinc-800 space-y-2">
          <input
            ref={fileInputRef}
            type="file"
            accept=".docx,.md,.txt"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void handleFile(f);
              e.target.value = "";
            }}
          />
          <button
            onClick={() => fileInputRef.current?.click()}
            disabled={uploadDoc.isPending}
            className="w-full inline-flex items-center justify-center gap-1.5 rounded-md border border-dashed border-zinc-700 bg-zinc-900/80 px-3 py-2.5 text-xs text-zinc-200 hover:border-indigo-500"
          >
            <Upload className="h-3.5 w-3.5 text-indigo-400" />
            {uploadDoc.isPending ? "Uploading…" : "Upload .docx / .md / .txt"}
          </button>
          <button
            onClick={handlePasteChapter}
            className="w-full inline-flex items-center justify-center gap-1.5 rounded-md border border-zinc-800 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-300 hover:bg-zinc-800"
          >
            <Plus className="h-3.5 w-3.5" /> Paste Chapter
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-2 space-y-1">
          {chapters.length === 0 ? (
            <p className="p-4 text-center text-xs text-zinc-500">No chapters yet.</p>
          ) : (
            chapters.map((ch) => (
              <button
                key={ch.id}
                onClick={() => {
                  setSelectedChapterId(ch.id);
                  setDraftTitle(ch.title);
                  setDraftContent(ch.content_md);
                  setIsDirty(false);
                }}
                className={`w-full rounded-lg border p-2.5 text-left transition ${
                  activeChapter?.id === ch.id
                    ? "border-indigo-500/60 bg-indigo-500/10"
                    : "border-transparent bg-zinc-900/40 hover:bg-zinc-900"
                }`}
              >
                <div className="flex items-center gap-1.5">
                  <FileText className="h-3.5 w-3.5 text-zinc-500 shrink-0" />
                  <span className="truncate text-xs font-medium text-zinc-200">{ch.title}</span>
                </div>
                <div className="mt-1 flex items-center justify-between text-[10px] text-zinc-500">
                  <span>{ch.word_count} words</span>
                  <span>{ch.episode_slug ? ch.episode_slug.toUpperCase() : "unassigned"}</span>
                </div>
              </button>
            ))
          )}
        </div>
      </div>

      {/* Center: Chapter Editor */}
      <div className="lg:col-span-5 flex flex-col overflow-hidden bg-zinc-950">
        {activeChapter ? (
          <>
            <div className="flex flex-wrap items-center gap-2 border-b border-zinc-800 p-3">
              <input
                value={draftTitle}
                onChange={(e) => {
                  setDraftTitle(e.target.value);
                  setIsDirty(true);
                }}
                className="flex-1 min-w-[140px] rounded border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-xs font-medium text-zinc-100"
              />
              <select
                value={activeChapter.episode_id ?? ""}
                onChange={(e) => void handleAssignEpisode(e.target.value)}
                className="rounded border border-zinc-800 bg-zinc-900 px-2 py-1 text-xs text-zinc-200"
              >
                <option value="">Assign Episode…</option>
                {episodes.map((ep) => (
                  <option key={ep.id} value={ep.id}>
                    EP{String(ep.ep_number).padStart(2, "0")} — {ep.title}
                  </option>
                ))}
                <option value="__new__">+ New Episode from Chapter</option>
              </select>
              <button
                onClick={handleSaveChapter}
                disabled={!isDirty}
                className="rounded bg-indigo-600 px-3 py-1 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
              >
                Save Text
              </button>
            </div>
            {msg && <p className="border-b border-zinc-800 bg-zinc-900/60 px-3 py-1.5 text-[11px] text-emerald-300">{msg}</p>}
            <textarea
              value={draftContent}
              onChange={(e) => {
                setDraftContent(e.target.value);
                setIsDirty(true);
              }}
              placeholder="Write or edit chapter/script prose here…"
              className="flex-1 resize-none bg-zinc-950 p-4 font-mono text-xs leading-relaxed text-zinc-200 outline-none"
            />
          </>
        ) : (
          <div className="flex flex-1 items-center justify-center text-xs text-zinc-500">
            Upload a novel/script or paste a chapter to start editing.
          </div>
        )}
      </div>

      {/* Right: Scene Breakdown */}
      <div className="lg:col-span-4 flex flex-col overflow-hidden bg-zinc-950/60">
        <div className="flex items-center justify-between border-b border-zinc-800 p-3">
          <div>
            <h3 className="text-xs font-semibold text-zinc-100">Scene Breakdown</h3>
            <p className="text-[10px] text-zinc-500">{scenes.length} scene(s) in active episode</p>
          </div>
          <button
            onClick={handleSplitScenes}
            disabled={!episodeId}
            className="inline-flex items-center gap-1 rounded bg-indigo-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
          >
            <Sparkles className="h-3.5 w-3.5" /> Split into Scenes
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-3 space-y-2">
          {scenes.length === 0 ? (
            <p className="py-10 text-center text-xs text-zinc-500">
              Assign a chapter to an episode and click Split into Scenes.
            </p>
          ) : (
            scenes.map((sc) => (
              <div key={sc.id} className="rounded-lg border border-zinc-800 bg-zinc-900/70 p-3 space-y-1.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-xs font-semibold text-indigo-300">
                    [{sc.scene_code}] {sc.title}
                  </span>
                  <button
                    onClick={() => void handleDeleteScene(sc.id)}
                    className="text-zinc-500 hover:text-rose-400"
                    title="Delete scene"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
                <p className="text-[11px] text-zinc-400">{sc.summary_md}</p>
                <div className="flex items-center justify-between pt-1 text-[10px] text-zinc-500">
                  <span>
                    ~{sc.est_duration_sec}s • {sc.location_hint || "LOC"} • {sc.time_of_day || "TIME"}
                  </span>
                  <button
                    onClick={() => setActiveTab("storyboard")}
                    className="inline-flex items-center gap-0.5 text-indigo-300 hover:text-indigo-200"
                  >
                    Storyboard <ArrowRight className="h-3 w-3" />
                  </button>
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}

