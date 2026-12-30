import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Copy, Plus, Sparkles, Trash2, Upload, X } from "lucide-react";
import { apiFetch, apiUpload } from "../api/client";
import { useBible, useSettei, useSystemStatus, useUiJobs } from "../api/hooks";
import type { SetteiCandidate, SetteiEntity } from "../api/types";
import CostConfirmButton from "../components/CostConfirmButton";
import { useStudioStore } from "../store/studioStore";

export default function BibleSetteiTab() {
  const qc = useQueryClient();
  const { projectSlug, episodeId, setJobsDrawerOpen, openLightbox } = useStudioStore();
  const { data: bible } = useBible(projectSlug);
  const { data: entities = [] } = useSettei(projectSlug);
  const { data: status } = useSystemStatus();
  const { data: uiJobs = [] } = useUiJobs(projectSlug);
  const isMock = (status?.provider_backend ?? "mock") === "mock";

  const [visualRules, setVisualRules] = useState("");
  const [audioRules, setAudioRules] = useState("");
  const [negativeRules, setNegativeRules] = useState("");
  const [stylePrompt, setStylePrompt] = useState("Anime style plate, flat 2-tone cel shading, crisp ink linework, painterly dusk background.");
  const [bibleDirty, setBibleDirty] = useState(false);
  const [filterKind, setFilterKind] = useState<"all" | "character" | "prop" | "environment">("all");
  const [selectedEntity, setSelectedEntity] = useState<SetteiEntity | null>(null);
  const [newAnchor, setNewAnchor] = useState("");
  const [candidatesOpen, setCandidatesOpen] = useState(false);
  const [checkedCodes, setCheckedCodes] = useState<Record<string, boolean>>({});
  const styleUploadRef = useRef<HTMLInputElement>(null);
  const assetUploadRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (bible && !bibleDirty) {
      setVisualRules(bible.visual_rules_md || "");
      setAudioRules(bible.audio_rules_md || "");
      setNegativeRules(bible.negative_rules_md || "");
    }
  }, [bible, bibleDirty]);

  if (!projectSlug) return <p className="p-8 text-xs text-zinc-500">Select or create a project first.</p>;

  const latestExtract = uiJobs.find(
    (j) => j.job_type === "extract_settei" && j.status === "succeeded" && j.result_json?.candidates
  );
  const candidates: SetteiCandidate[] = (latestExtract?.result_json?.candidates as SetteiCandidate[] | undefined) ?? [];

  const filtered = filterKind === "all" ? entities : entities.filter((e) => e.kind === filterKind);
  const moodEntries = Object.entries(bible?.palette_json ?? {});

  const saveBible = async () => {
    await apiFetch(`/api/projects/${projectSlug}/bible`, {
      method: "PATCH",
      body: JSON.stringify({
        visual_rules_md: visualRules,
        audio_rules_md: audioRules,
        negative_rules_md: negativeRules,
      }),
    });
    setBibleDirty(false);
    qc.invalidateQueries({ queryKey: ["bible", projectSlug] });
  };

  const duplicateBible = async () => {
    await apiFetch(`/api/projects/${projectSlug}/bible/duplicate`, { method: "POST" });
    qc.invalidateQueries({ queryKey: ["bible", projectSlug] });
    qc.invalidateQueries({ queryKey: ["projects"] });
  };

  const genStylePlate = async () => {
    await apiFetch(`/api/projects/${projectSlug}/bible/style-plate/generate`, {
      method: "POST",
      body: JSON.stringify({ prompt: stylePrompt, set_active: true }),
    });
    qc.invalidateQueries({ queryKey: ["ui-jobs", projectSlug] });
    setJobsDrawerOpen(true);
  };

  const uploadStylePlate = async (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    await apiUpload(`/api/projects/${projectSlug}/bible/style-plate/upload`, fd);
    qc.invalidateQueries({ queryKey: ["bible", projectSlug] });
    qc.invalidateQueries({ queryKey: ["projects"] });
  };

  const triggerExtract = async () => {
    await apiFetch(`/api/projects/${projectSlug}/settei/extract`, {
      method: "POST",
      body: JSON.stringify({ episode_id: episodeId }),
    });
    qc.invalidateQueries({ queryKey: ["ui-jobs", projectSlug] });
    setCandidatesOpen(true);
  };

  const importCandidates = async () => {
    for (const c of candidates) {
      if (!checkedCodes[c.entity_code]) continue;
      await apiFetch(`/api/projects/${projectSlug}/settei`, {
        method: "POST",
        body: JSON.stringify(c),
      }).catch(() => {});
    }
    setCandidatesOpen(false);
    qc.invalidateQueries({ queryKey: ["settei", projectSlug] });
  };

  const createBlankEntity = async (kind: "character" | "prop" | "environment") => {
    const prefix = kind === "character" ? "CHR" : kind === "prop" ? "PRP" : "ENV";
    const num = entities.filter((e) => e.kind === kind).length + 1;
    const code = `${prefix}-${String(num).padStart(2, "0")}`;
    await apiFetch(`/api/projects/${projectSlug}/settei`, {
      method: "POST",
      body: JSON.stringify({ kind, entity_code: code, display_name: `New ${kind}`, anchor_phrases: [] }),
    });
    qc.invalidateQueries({ queryKey: ["settei", projectSlug] });
  };

  const addAnchor = async () => {
    if (!selectedEntity || !newAnchor.trim()) return;
    const updated = [...selectedEntity.anchor_phrases, newAnchor.trim()];
    await apiFetch(`/api/settei/${selectedEntity.id}`, {
      method: "PATCH",
      body: JSON.stringify({ anchor_phrases: updated }),
    });
    setSelectedEntity({ ...selectedEntity, anchor_phrases: updated });
    setNewAnchor("");
    qc.invalidateQueries({ queryKey: ["settei", projectSlug] });
  };

  const removeAnchor = async (phrase: string) => {
    if (!selectedEntity) return;
    const updated = selectedEntity.anchor_phrases.filter((p) => p !== phrase);
    await apiFetch(`/api/settei/${selectedEntity.id}`, {
      method: "PATCH",
      body: JSON.stringify({ anchor_phrases: updated }),
    });
    setSelectedEntity({ ...selectedEntity, anchor_phrases: updated });
    qc.invalidateQueries({ queryKey: ["settei", projectSlug] });
  };

  const genSetteiAsset = async (entity: SetteiEntity, role: string) => {
    await apiFetch(`/api/settei/${entity.id}/assets/generate`, {
      method: "POST",
      body: JSON.stringify({ role }),
    });
    qc.invalidateQueries({ queryKey: ["ui-jobs", projectSlug] });
    setJobsDrawerOpen(true);
  };

  const uploadSetteiAsset = async (entity: SetteiEntity, file: File) => {
    const fd = new FormData();
    fd.append("role", entity.kind === "environment" ? "bg_plate" : "front");
    fd.append("file", file);
    await apiUpload(`/api/settei/${entity.id}/assets/upload`, fd);
    qc.invalidateQueries({ queryKey: ["settei", projectSlug] });
  };

  return (
    <div className="mx-auto max-w-6xl p-5 space-y-6">
      {/* Project Bible */}
      <section className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-zinc-100">
              Project Bible (v{bible?.version ?? 1})
            </h2>
            <span className="rounded bg-indigo-500/15 px-2 py-0.5 text-[10px] font-medium text-indigo-300">
              ACTIVE
            </span>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={duplicateBible}
              className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1 text-xs text-zinc-300 hover:bg-zinc-800"
            >
              <Copy className="h-3.5 w-3.5" /> Duplicate to v{(bible?.version ?? 1) + 1}
            </button>
            <button
              onClick={saveBible}
              disabled={!bibleDirty}
              className="rounded bg-indigo-600 px-3 py-1 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
            >
              Save Rules
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-4 md:grid-cols-12">
          <div className="md:col-span-4 space-y-2">
            <div className="aspect-video w-full overflow-hidden rounded-lg border border-zinc-800 bg-zinc-950 flex items-center justify-center">
              {bible?.style_plate_url ? (
                <img
                  src={bible.style_plate_url}
                  alt="Style Plate"
                  className="h-full w-full cursor-zoom-in object-cover"
                  onClick={() => openLightbox(bible.style_plate_url!, `Style Plate (v${bible.version})`)}
                />
              ) : (
                <span className="text-xs text-zinc-600">No Style Plate locked</span>
              )}
            </div>
            <input
              value={stylePrompt}
              onChange={(e) => setStylePrompt(e.target.value)}
              className="w-full rounded border border-zinc-800 bg-zinc-950 px-2 py-1 text-[11px] text-zinc-200"
            />
            <div className="flex items-center gap-2">
              <CostConfirmButton
                label="Generate Style Plate"
                estUsd={status?.image_4_0_rate_usd ?? 0.04}
                isMock={isMock}
                onClick={genStylePlate}
              />
              <input
                ref={styleUploadRef}
                type="file"
                accept="image/*"
                className="hidden"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void uploadStylePlate(f);
                  e.target.value = "";
                }}
              />
              <button
                onClick={() => styleUploadRef.current?.click()}
                className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-300 hover:bg-zinc-800"
              >
                <Upload className="h-3.5 w-3.5" /> Upload
              </button>
            </div>
            {moodEntries.map(([mood, colors]) => (
              <div key={mood} className="flex items-center gap-2 pt-1">
                <span className="font-mono text-[10px] text-zinc-500">{mood}</span>
                <div className="flex gap-1">
                  {colors.map((hex) => (
                    <span
                      key={hex}
                      title={hex}
                      className="h-4 w-4 rounded border border-zinc-700"
                      style={{ backgroundColor: hex }}
                    />
                  ))}
                </div>
              </div>
            ))}
          </div>

          <div className="md:col-span-8 grid grid-cols-1 gap-3 text-xs">
            <label className="space-y-1">
              <span className="text-zinc-400">Visual Rules</span>
              <textarea
                rows={3}
                value={visualRules}
                onChange={(e) => {
                  setVisualRules(e.target.value);
                  setBibleDirty(true);
                }}
                className="w-full rounded border border-zinc-800 bg-zinc-950 p-2 text-zinc-200"
              />
            </label>
            <label className="space-y-1">
              <span className="text-zinc-400">Audio Rules</span>
              <textarea
                rows={2}
                value={audioRules}
                onChange={(e) => {
                  setAudioRules(e.target.value);
                  setBibleDirty(true);
                }}
                className="w-full rounded border border-zinc-800 bg-zinc-950 p-2 text-zinc-200"
              />
            </label>
            <label className="space-y-1">
              <span className="text-zinc-400">Negative Rules</span>
              <textarea
                rows={2}
                value={negativeRules}
                onChange={(e) => {
                  setNegativeRules(e.target.value);
                  setBibleDirty(true);
                }}
                className="w-full rounded border border-zinc-800 bg-zinc-950 p-2 text-zinc-200"
              />
            </label>
          </div>
        </div>
      </section>

      {/* Settei Entities */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-zinc-100">Settei Entities</h2>
            {(["all", "character", "prop", "environment"] as const).map((k) => (
              <button
                key={k}
                onClick={() => setFilterKind(k)}
                className={`rounded-full px-2.5 py-0.5 text-[11px] capitalize ${
                  filterKind === k ? "bg-indigo-600 text-white" : "bg-zinc-900 text-zinc-400 border border-zinc-800"
                }`}
              >
                {k}
              </button>
            ))}
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={triggerExtract}
              className="inline-flex items-center gap-1 rounded bg-indigo-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
            >
              <Sparkles className="h-3.5 w-3.5" /> Extract from Script
            </button>
            {candidates.length > 0 && (
              <button
                onClick={() => setCandidatesOpen(true)}
                className="rounded border border-indigo-500/40 bg-indigo-500/10 px-2.5 py-1.5 text-xs text-indigo-300"
              >
                View {candidates.length} Candidates
              </button>
            )}
            <button
              onClick={() => void createBlankEntity("character")}
              className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs text-zinc-300"
            >
              <Plus className="h-3 w-3" /> Character
            </button>
            <button
              onClick={() => void createBlankEntity("prop")}
              className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs text-zinc-300"
            >
              <Plus className="h-3 w-3" /> Prop
            </button>
            <button
              onClick={() => void createBlankEntity("environment")}
              className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs text-zinc-300"
            >
              <Plus className="h-3 w-3" /> BG
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {filtered.map((ent) => (
            <div
              key={ent.id}
              onClick={() => setSelectedEntity(ent)}
              className="cursor-pointer rounded-xl border border-zinc-800 bg-zinc-900/70 p-3.5 space-y-2.5 transition hover:border-indigo-500/60"
            >
              <div className="flex items-center justify-between">
                <span className="font-mono text-xs font-semibold text-indigo-300">
                  {ent.entity_code} • {ent.display_name}
                </span>
                <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[10px] capitalize text-zinc-400">
                  {ent.kind}
                </span>
              </div>
              <div className="flex gap-1.5 overflow-x-auto">
                {ent.assets.length > 0 ? (
                  ent.assets.map((a) => (
                    <img
                      key={a.asset_id}
                      src={a.url}
                      alt={a.role}
                      className="h-14 w-20 rounded border border-zinc-800 object-cover shrink-0"
                    />
                  ))
                ) : (
                  <div className="flex h-14 w-full items-center justify-center rounded border border-dashed border-zinc-800 text-[10px] text-zinc-600">
                    No reference sheets yet
                  </div>
                )}
              </div>
              <div className="flex flex-wrap gap-1">
                {ent.anchor_phrases.map((ph) => (
                  <span key={ph} className="rounded-full bg-zinc-800 px-2 py-0.5 text-[10px] text-zinc-300">
                    {ph}
                  </span>
                ))}
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* Entity Detail Drawer */}
      {selectedEntity && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/50">
          <aside className="flex h-full w-full max-w-md flex-col border-l border-zinc-800 bg-zinc-950 p-4 space-y-4 overflow-y-auto">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-zinc-100">
                {selectedEntity.entity_code} — {selectedEntity.display_name}
              </h3>
              <button onClick={() => setSelectedEntity(null)} className="text-zinc-400 hover:text-zinc-100">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="space-y-2">
              <p className="text-[11px] uppercase tracking-wider text-zinc-500">Verbatim Anchor Phrases</p>
              <div className="flex flex-wrap gap-1.5">
                {selectedEntity.anchor_phrases.map((ph) => (
                  <span key={ph} className="inline-flex items-center gap-1 rounded-full bg-zinc-800 px-2.5 py-0.5 text-xs text-zinc-200">
                    {ph}
                    <button onClick={() => void removeAnchor(ph)} className="text-zinc-400 hover:text-rose-400">
                      ×
                    </button>
                  </span>
                ))}
              </div>
              <div className="flex gap-2">
                <input
                  value={newAnchor}
                  onChange={(e) => setNewAnchor(e.target.value)}
                  placeholder="Add anchor (e.g. torn left cuff)"
                  className="flex-1 rounded border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-xs text-zinc-100"
                />
                <button onClick={addAnchor} className="rounded bg-indigo-600 px-2.5 py-1 text-xs text-white">
                  Add
                </button>
              </div>
            </div>
            <div className="space-y-2">
              <p className="text-[11px] uppercase tracking-wider text-zinc-500">Generate Sample Sheet (Image 4.0)</p>
              <div className="flex flex-wrap gap-2">
                {(selectedEntity.kind === "environment"
                  ? ["bg_plate", "bg_dusk"]
                  : selectedEntity.kind === "prop"
                  ? ["prop_ref"]
                  : ["front", "three_quarter", "side", "face_cu"]
                ).map((role) => (
                  <CostConfirmButton
                    key={role}
                    label={`Gen ${role}`}
                    estUsd={status?.image_4_0_rate_usd ?? 0.04}
                    isMock={isMock}
                    onClick={() => genSetteiAsset(selectedEntity, role)}
                  />
                ))}
              </div>
              <input
                ref={assetUploadRef}
                type="file"
                accept="image/*"
                className="hidden"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void uploadSetteiAsset(selectedEntity, f);
                  e.target.value = "";
                }}
              />
              <button
                onClick={() => assetUploadRef.current?.click()}
                className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-200"
              >
                <Upload className="h-3.5 w-3.5" /> Upload Reference PNG
              </button>
            </div>
            <button
              onClick={async () => {
                await apiFetch(`/api/settei/${selectedEntity.id}`, { method: "DELETE" });
                setSelectedEntity(null);
                qc.invalidateQueries({ queryKey: ["settei", projectSlug] });
              }}
              className="mt-auto inline-flex items-center justify-center gap-1 rounded border border-rose-900 bg-rose-950/50 px-3 py-1.5 text-xs text-rose-300"
            >
              <Trash2 className="h-3.5 w-3.5" /> Delete Entity
            </button>
          </aside>
        </div>
      )}

      {/* Extract Candidates Modal */}
      {candidatesOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <div className="w-full max-w-lg rounded-xl border border-zinc-800 bg-zinc-950 p-5 space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-zinc-100">Extracted Settei Candidates</h3>
              <button onClick={() => setCandidatesOpen(false)} className="text-zinc-400">
                <X className="h-4 w-4" />
              </button>
            </div>
            {candidates.length === 0 ? (
              <p className="py-6 text-center text-xs text-zinc-500">
                Extraction running in background — check Jobs drawer and reopen when finished.
              </p>
            ) : (
              <div className="max-h-72 overflow-y-auto space-y-2">
                {candidates.map((c) => (
                  <label
                    key={c.entity_code}
                    className="flex items-start gap-2 rounded border border-zinc-800 bg-zinc-900 p-2.5 text-xs cursor-pointer"
                  >
                    <input
                      type="checkbox"
                      checked={Boolean(checkedCodes[c.entity_code])}
                      onChange={(e) =>
                        setCheckedCodes((prev) => ({ ...prev, [c.entity_code]: e.target.checked }))
                      }
                    />
                    <div>
                      <p className="font-medium text-zinc-100">
                        {c.entity_code} • {c.display_name}{" "}
                        <span className="text-[10px] text-zinc-500">({c.kind})</span>
                      </p>
                      <p className="text-[11px] text-zinc-400">{c.anchor_phrases.join(", ")}</p>
                    </div>
                  </label>
                ))}
              </div>
            )}
            <div className="flex justify-end gap-2">
              <button
                onClick={() => setCandidatesOpen(false)}
                className="rounded border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300"
              >
                Close
              </button>
              <button
                onClick={importCandidates}
                disabled={candidates.length === 0}
                className="rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-40"
              >
                Import Selected
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

