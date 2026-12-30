import { useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Link2, Play, Sliders, Sparkles, Trash2, Upload, X } from "lucide-react";
import { apiFetch, apiUpload } from "../api/client";
import { useCuts, useScenes, useSystemStatus, useUiJobs } from "../api/hooks";
import type { CutListItem } from "../api/types";
import CostConfirmButton from "../components/CostConfirmButton";
import { useStudioStore } from "../store/studioStore";

const PROMPT_CHAR_LIMIT = 10000;

export default function StoryboardTab() {
  const qc = useQueryClient();
  const { projectSlug, episodeId, setJobsDrawerOpen, openLightbox } = useStudioStore();
  const { data: scenes = [] } = useScenes(episodeId);
  const { data: cuts = [] } = useCuts(episodeId);
  const { data: status } = useSystemStatus();
  const { data: uiJobs = [] } = useUiJobs(projectSlug);
  const isMock = (status?.provider_backend ?? "mock") === "mock";

  const [selectedSceneId, setSelectedSceneId] = useState<string>("");
  const [drawerCut, setDrawerCut] = useState<CutListItem | null>(null);
  const [specDraft, setSpecDraft] = useState<string>("");
  const [specErr, setSpecErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const uploadRef = useRef<HTMLInputElement>(null);
  const [uploadTarget, setUploadTarget] = useState<{ cutId: string; slot: "start" | "end" } | null>(null);

  if (!episodeId) return <p className="p-8 text-xs text-zinc-500">Select or create an episode first.</p>;

  const activeScene = scenes.find((s) => s.id === selectedSceneId) ?? scenes[0] ?? null;
  const visibleCuts = activeScene
    ? cuts.filter((c) => c.scene_code === activeScene.scene_code)
    : cuts;
  const missingFrameCuts = visibleCuts.filter((c) => !c.start_frame_url || (c.render_mode === "kling_video" && !c.end_frame_url));
  const draftCutsCount = cuts.filter((c) => c.status === "draft").length;
  const imgRate = status?.image_4_0_rate_usd ?? 0.04;

  const autoGenerateCuts = async () => {
    if (!activeScene) {
      setNotice("Create or generate a scene in Tab 1 first.");
      return;
    }
    await apiFetch(`/api/episodes/${episodeId}/cuts/generate`, {
      method: "POST",
      body: JSON.stringify({ scene_id: activeScene.id }),
    });
    qc.invalidateQueries({ queryKey: ["ui-jobs", projectSlug] });
    setJobsDrawerOpen(true);
  };

  const genSampleFrame = async (cutId: string, slot: "start" | "end") => {
    await apiFetch(`/api/cuts/${cutId}/sample-frame`, {
      method: "POST",
      body: JSON.stringify({ slot }),
    });
    qc.invalidateQueries({ queryKey: ["ui-jobs", projectSlug] });
    setJobsDrawerOpen(true);
  };

  const genAllMissing = async () => {
    for (const c of missingFrameCuts) {
      if (!c.start_frame_url) await genSampleFrame(c.id, "start");
      if (c.render_mode === "kling_video" && !c.end_frame_url) await genSampleFrame(c.id, "end");
    }
  };

  const launchCuts = async (cutIds?: string[]) => {
    const res = await apiFetch<{ launched_count: number }>(`/api/episodes/${episodeId}/launch`, {
      method: "POST",
      body: JSON.stringify({ cut_ids: cutIds }),
    });
    setNotice(`Launched ${res.launched_count} cut(s) into worker queue.`);
    qc.invalidateQueries({ queryKey: ["cuts", episodeId] });
  };

  const preview2d = async (cut: CutListItem) => {
    await apiFetch(`/api/cuts/${cut.id}/preview-2d`, {
      method: "POST",
      body: JSON.stringify({
        render_mode: cut.render_mode === "parallax_2_5d" ? "parallax_2_5d" : "still_ken_burns",
      }),
    });
    qc.invalidateQueries({ queryKey: ["ui-jobs", projectSlug] });
    setJobsDrawerOpen(true);
  };

  const updateCutSpec = async (cut: CutListItem, nextSpec: Record<string, any>) => {
    await apiFetch(`/api/cuts/${cut.id}`, {
      method: "PATCH",
      body: JSON.stringify({ shot_spec_json: nextSpec }),
    });
    qc.invalidateQueries({ queryKey: ["cuts", episodeId] });
  };

  const handleSaveDrawerSpec = async () => {
    if (!drawerCut) return;
    setSpecErr(null);
    try {
      const parsed = JSON.parse(specDraft);
      await updateCutSpec(drawerCut, parsed);
      setDrawerCut(null);
    } catch (e) {
      setSpecErr(e instanceof Error ? e.message : "Invalid ShotSpec JSON");
    }
  };

  const handleDeleteCut = async (cutId: string) => {
    try {
      await apiFetch(`/api/cuts/${cutId}`, { method: "DELETE" });
      qc.invalidateQueries({ queryKey: ["cuts", episodeId] });
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "Cannot delete cut");
    }
  };

  const handleUploadFile = async (file: File) => {
    if (!uploadTarget) return;
    const fd = new FormData();
    fd.append("slot", uploadTarget.slot);
    fd.append("file", file);
    await apiUpload(`/api/cuts/${uploadTarget.cutId}/sample-frame/upload`, fd);
    qc.invalidateQueries({ queryKey: ["cuts", episodeId] });
  };

  const countRefSlots = (spec: Record<string, any>): number => {
    const refs = spec.references ?? {};
    return 1 + (refs.bg_plate_code ? 1 : 0) + (refs.characters?.length ?? 0) + (refs.props?.length ?? 0);
  };

  const countPromptChars = (spec: Record<string, any>): number => {
    const b = spec.kling_4_5_prompt_blocks ?? {};
    return Object.values(b).map((v) => String(v ?? "")).join("\n\n").length;
  };

  return (
    <div className="mx-auto max-w-6xl p-5 space-y-4">
      <input
        ref={uploadRef}
        type="file"
        accept="image/*"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) void handleUploadFile(f);
          e.target.value = "";
        }}
      />

      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-zinc-800 bg-zinc-900/60 p-3">
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={activeScene?.id ?? ""}
            onChange={(e) => setSelectedSceneId(e.target.value)}
            className="rounded border border-zinc-800 bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-200"
          >
            <option value="">All Scenes ({cuts.length} cuts)</option>
            {scenes.map((s) => (
              <option key={s.id} value={s.id}>
                [{s.scene_code}] {s.title}
              </option>
            ))}
          </select>
          <button
            onClick={autoGenerateCuts}
            disabled={!activeScene}
            className="inline-flex items-center gap-1 rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
          >
            <Sparkles className="h-3.5 w-3.5" /> Auto-Generate Cuts
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {missingFrameCuts.length > 0 && (
            <CostConfirmButton
              label={`Gen Missing Frames (${missingFrameCuts.length})`}
              estUsd={missingFrameCuts.length * imgRate * 2}
              isMock={isMock}
              className="border border-zinc-700 bg-zinc-900 text-zinc-200 hover:bg-zinc-800"
              onClick={genAllMissing}
            />
          )}
          <button
            onClick={() => void launchCuts()}
            disabled={draftCutsCount === 0}
            className="inline-flex items-center gap-1 rounded bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-40"
          >
            <Play className="h-3.5 w-3.5" /> Launch Episode ({draftCutsCount} draft)
          </button>
        </div>
      </div>

      {notice && (
        <p className="rounded-lg border border-indigo-500/30 bg-indigo-500/10 px-3 py-2 text-xs text-indigo-200">
          {notice}
        </p>
      )}

      {visibleCuts.length === 0 ? (
        <p className="py-12 text-center text-xs text-zinc-500">
          No storyboard cuts yet. Select a scene and click Auto-Generate Cuts.
        </p>
      ) : (
        <div className="space-y-3">
          {visibleCuts.map((cut) => {
            const spec = cut.shot_spec_json ?? {};
            const refsCount = countRefSlots(spec);
            const promptLen = countPromptChars(spec);
            const previewJob = uiJobs.find(
              (j) =>
                j.job_type === "preview_2d_motion" &&
                j.status === "succeeded" &&
                j.payload_json?.cut_id === cut.id &&
                j.result_json?.url
            );

            return (
              <div key={cut.id} className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="font-mono font-semibold text-indigo-300">
                      {cut.scene_code}-{cut.cut_code}
                    </span>
                    <span className="text-zinc-400">
                      {cut.duration_sec}s • {cut.shot_category ?? "shot"}
                    </span>
                    <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[10px] text-zinc-300">
                      {cut.status}
                    </span>
                    {cut.continuity !== "independent" && (
                      <span className="inline-flex items-center gap-1 rounded bg-sky-500/15 px-1.5 py-0.5 text-[10px] text-sky-300">
                        <Link2 className="h-3 w-3" /> {cut.continuity} {cut.prev_cut_code ? `← ${cut.prev_cut_code}` : ""}
                      </span>
                    )}
                    <span
                      className={`rounded px-1.5 py-0.5 text-[10px] ${
                        refsCount > 10
                          ? "bg-rose-500/20 text-rose-300"
                          : refsCount >= 8
                          ? "bg-amber-500/20 text-amber-300"
                          : "bg-zinc-800 text-zinc-400"
                      }`}
                    >
                      @{refsCount}/10 refs
                    </span>
                    {promptLen >= 8500 && (
                      <span className="inline-flex items-center gap-1 text-[10px] text-amber-300">
                        <AlertTriangle className="h-3 w-3" /> {promptLen}/{PROMPT_CHAR_LIMIT} chars
                      </span>
                    )}
                  </div>

                  <div className="flex items-center gap-2">
                    <select
                      value={cut.render_mode}
                      onChange={(e) => {
                        const mode = e.target.value;
                        void updateCutSpec(cut, {
                          ...spec,
                          routing: { ...(spec.routing ?? {}), render_mode: mode },
                        });
                      }}
                      className="rounded border border-zinc-700 bg-zinc-950 px-2 py-1 text-[11px] text-zinc-200"
                    >
                      <option value="kling_video">kling_video</option>
                      <option value="still_ken_burns">still_ken_burns ($0)</option>
                      <option value="parallax_2_5d">parallax_2_5d ($0)</option>
                    </select>

                    <select
                      value={spec.post_process?.decimate_fps ?? 12}
                      onChange={(e) => {
                        const fps = Number(e.target.value);
                        const pattern = fps === 8 ? "on_threes" : fps === 12 ? "on_twos" : "on_ones";
                        void updateCutSpec(cut, {
                          ...spec,
                          post_process: { ...(spec.post_process ?? {}), decimate_fps: fps, hold_pattern: pattern },
                        });
                      }}
                      className="rounded border border-zinc-700 bg-zinc-950 px-2 py-1 text-[11px] text-zinc-200"
                    >
                      <option value={8}>8 fps (on 3s)</option>
                      <option value={12}>12 fps (on 2s)</option>
                      <option value={24}>24 fps (on 1s)</option>
                    </select>

                    <button
                      onClick={() => {
                        setDrawerCut(cut);
                        setSpecDraft(JSON.stringify(spec, null, 2));
                        setSpecErr(null);
                      }}
                      className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 px-2 py-1 text-[11px] text-zinc-300 hover:bg-zinc-800"
                    >
                      <Sliders className="h-3 w-3" /> ShotSpec
                    </button>

                    {(cut.status === "draft" || cut.status === "pending") && (
                      <button
                        onClick={() => void handleDeleteCut(cut.id)}
                        className="rounded p-1 text-zinc-500 hover:text-rose-400"
                        title="Delete cut"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-3 md:grid-cols-12">
                  {/* Start & End Frame Slots */}
                  <div className="md:col-span-5 grid grid-cols-2 gap-2">
                    {(["start", "end"] as const).map((slot) => {
                      const url = slot === "start" ? cut.start_frame_url : cut.end_frame_url;
                      const inherited = slot === "start" && cut.continuity === "match_last_frame";
                      return (
                        <div key={slot} className="space-y-1">
                          <div className="aspect-video overflow-hidden rounded-lg border border-zinc-800 bg-zinc-950 flex items-center justify-center">
                            {url ? (
                              <img
                                src={url}
                                alt={`${cut.cut_code} ${slot}`}
                                className="h-full w-full cursor-zoom-in object-cover"
                                onClick={() => openLightbox(url, `${cut.scene_code}-${cut.cut_code} (${slot})`)}
                              />
                            ) : (
                              <span className="px-2 text-center text-[10px] text-zinc-600">
                                {inherited ? "Inherited from prev" : `No ${slot} frame`}
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-1">
                            <CostConfirmButton
                              label={`Gen ${slot}`}
                              estUsd={imgRate}
                              isMock={isMock}
                              className="flex-1 justify-center bg-zinc-800 px-2 py-1 text-[10px] text-zinc-200 hover:bg-zinc-700"
                              onClick={() => genSampleFrame(cut.id, slot)}
                            />
                            <button
                              onClick={() => {
                                setUploadTarget({ cutId: cut.id, slot });
                                uploadRef.current?.click();
                              }}
                              className="rounded border border-zinc-800 bg-zinc-900 p-1 text-zinc-400 hover:text-zinc-100"
                              title={`Upload ${slot} frame`}
                            >
                              <Upload className="h-3 w-3" />
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>

                  {/* Prompt Preview + Actions */}
                  <div className="md:col-span-7 flex flex-col justify-between gap-2 text-xs">
                    <div className="space-y-1">
                      <p className="text-[11px] text-zinc-400">
                        <span className="text-zinc-500">Motion:</span>{" "}
                        {spec.kling_4_5_prompt_blocks?.start_to_end_motion_and_camera ?? "—"}
                      </p>
                      <p className="text-[11px] text-zinc-400">
                        <span className="text-zinc-500">Anchors:</span>{" "}
                        {spec.kling_4_5_prompt_blocks?.subject_and_prop_anchors ?? "—"}
                      </p>
                    </div>

                    {previewJob?.result_json?.url && (
                      <video
                        src={String(previewJob.result_json.url)}
                        controls
                        loop
                        muted
                        className="max-h-36 rounded border border-zinc-800 bg-black"
                      />
                    )}

                    <div className="flex flex-wrap items-center justify-end gap-2">
                      {cut.render_mode !== "kling_video" && (
                        <button
                          onClick={() => void preview2d(cut)}
                          className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/10 px-2.5 py-1 text-[11px] text-sky-300 hover:bg-sky-500/20"
                        >
                          <Play className="h-3 w-3" /> Preview 2D Motion ($0)
                        </button>
                      )}
                      {cut.status === "draft" && (
                        <button
                          onClick={() => void launchCuts([cut.id])}
                          className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-500"
                        >
                          <Play className="h-3 w-3" /> Run This Cut
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* ShotSpec JSON Drawer */}
      {drawerCut && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/50">
          <aside className="flex h-full w-full max-w-xl flex-col border-l border-zinc-800 bg-zinc-950 p-4 space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-zinc-100">
                ShotSpec — {drawerCut.scene_code}-{drawerCut.cut_code}
              </h3>
              <button onClick={() => setDrawerCut(null)} className="text-zinc-400 hover:text-zinc-100">
                <X className="h-4 w-4" />
              </button>
            </div>
            <p className="text-[11px] text-zinc-500">
              Validated against CutShotSpec on save. Prompt blocks: {specDraft.length} chars (cap {PROMPT_CHAR_LIMIT}).
            </p>
            {specErr && <p className="rounded bg-rose-950/60 border border-rose-900 p-2 text-xs text-rose-300">{specErr}</p>}
            <textarea
              value={specDraft}
              onChange={(e) => setSpecDraft(e.target.value)}
              className="flex-1 rounded-lg border border-zinc-800 bg-zinc-900 p-3 font-mono text-[11px] text-zinc-200 outline-none"
            />
            <div className="flex justify-end gap-2">
              <button onClick={() => setDrawerCut(null)} className="rounded border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300">
                Cancel
              </button>
              <button onClick={handleSaveDrawerSpec} className="rounded bg-indigo-600 px-3.5 py-1.5 text-xs font-medium text-white">
                Save ShotSpec
              </button>
            </div>
          </aside>
        </div>
      )}
    </div>
  );
}

