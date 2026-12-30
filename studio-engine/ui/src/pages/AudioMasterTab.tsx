import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Download, Lock, Play, Save, Upload } from "lucide-react";
import { apiFetch, apiUpload } from "../api/client";
import { useAudioPlan, useCuts, useDeliverables } from "../api/hooks";
import type { AudioPlan } from "../api/types";
import { useStudioStore } from "../store/studioStore";

export default function AudioMasterTab() {
  const qc = useQueryClient();
  const { projectSlug, episodeId, setJobsDrawerOpen } = useStudioStore();
  const { data: cuts = [] } = useCuts(episodeId);
  const { data: audioData } = useAudioPlan(episodeId);
  const { data: deliverables = [] } = useDeliverables(episodeId);

  const [plan, setPlan] = useState<AudioPlan | null>(null);
  const [dirty, setDirty] = useState(false);
  const [lockModal, setLockModal] = useState(false);
  const [x264Threads, setX264Threads] = useState(4);
  const [msg, setMsg] = useState<string | null>(null);
  const stemInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (audioData?.plan && !dirty) {
      setPlan(audioData.plan);
    }
  }, [audioData, dirty]);

  if (!episodeId) return <p className="p-8 text-xs text-zinc-500">Select an episode first.</p>;

  const approvedCount = cuts.filter((c) => c.status === "approved").length;
  const allApproved = cuts.length > 0 && approvedCount === cuts.length;
  const totalSec = cuts.reduce((sum, c) => sum + (c.duration_sec || 0), 0);
  const mix = plan?.mix_settings;

  const updateMix = (patch: Partial<AudioPlan["mix_settings"]>) => {
    if (!plan) return;
    setPlan({ ...plan, mix_settings: { ...plan.mix_settings, ...patch } });
    setDirty(true);
  };

  const savePlan = async () => {
    if (!plan) return;
    await apiFetch(`/api/episodes/${episodeId}/audio-plan`, {
      method: "PUT",
      body: JSON.stringify(plan),
    });
    setDirty(false);
    setMsg("Saved audio_plan.json.");
    qc.invalidateQueries({ queryKey: ["audio-plan", episodeId] });
  };

  const uploadStem = async (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    const res = await apiUpload<{ s3_key: string; filename: string }>(
      `/api/episodes/${episodeId}/audio-stems/upload`,
      fd
    );
    setMsg(`Uploaded audio stem ${res.filename}.`);
    qc.invalidateQueries({ queryKey: ["audio-plan", episodeId] });
  };

  const assemble = async (allowPartial: boolean, lockEpisode: boolean) => {
    setMsg(null);
    try {
      await apiFetch(`/api/episodes/${episodeId}/assemble`, {
        method: "POST",
        body: JSON.stringify({ allow_partial: allowPartial, lock_episode: lockEpisode, x264_threads: x264Threads }),
      });
      setLockModal(false);
      qc.invalidateQueries({ queryKey: ["ui-jobs", projectSlug] });
      setJobsDrawerOpen(true);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "Assembly failed");
    }
  };

  const attachBgm = (s3Key: string, filename: string) => {
    if (!plan || cuts.length === 0) return;
    const firstKey = `${cuts[0].scene_code}-${cuts[0].cut_code}`;
    const lastKey = `${cuts[cuts.length - 1].scene_code}-${cuts[cuts.length - 1].cut_code}`;
    setPlan({
      ...plan,
      bgm_stems: [
        ...plan.bgm_stems,
        {
          cue_id: filename.replace(/\.[^.]+$/, ""),
          s3_key: s3Key,
          start_cut: firstKey,
          end_cut: lastKey,
          start_offset_sec: 0,
          end_pad_sec: 0,
          gain_db: -8,
          fade_in_sec: 0.5,
          fade_out_sec: 1.0,
          loop: true,
        },
      ],
    });
    setDirty(true);
  };

  const attachDialogue = (s3Key: string, filename: string) => {
    if (!plan || cuts.length === 0) return;
    const firstKey = `${cuts[0].scene_code}-${cuts[0].cut_code}`;
    setPlan({
      ...plan,
      dialogue_stems: [
        ...plan.dialogue_stems,
        {
          stem_id: filename.replace(/\.[^.]+$/, ""),
          speaker_code: "CHR-01",
          s3_key: s3Key,
          anchor_cut: firstKey,
          offset_sec: 0.5,
          gain_db: 0,
        },
      ],
    });
    setDirty(true);
  };

  return (
    <div className="mx-auto max-w-6xl p-5 space-y-5">
      {/* Readiness Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
        <div>
          <h2 className="text-sm font-semibold text-zinc-100">
            Episode Readiness: {approvedCount} / {cuts.length} Cuts Approved
          </h2>
          <p className="text-xs text-zinc-400">
            Estimated duration: {Math.floor(totalSec / 60)}m {Math.round(totalSec % 60)}s ({Math.round(totalSec * 24)} frames @ 24 fps)
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={x264Threads}
            onChange={(e) => setX264Threads(Number(e.target.value))}
            className="rounded border border-zinc-700 bg-zinc-950 px-2 py-1.5 text-xs text-zinc-300"
            title="Use 1 thread for strict bit-exact reproducibility"
          >
            <option value={4}>4 threads (fast)</option>
            <option value={1}>1 thread (bit-exact)</option>
          </select>
          <button
            onClick={() => void assemble(true, false)}
            disabled={cuts.length === 0}
            className="inline-flex items-center gap-1.5 rounded border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-200 hover:bg-zinc-800 disabled:opacity-40"
          >
            <Play className="h-3.5 w-3.5" /> Assemble Rough-Cut Daily
          </button>
          <button
            onClick={() => setLockModal(true)}
            disabled={!allApproved}
            className="inline-flex items-center gap-1.5 rounded bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-40"
          >
            <Lock className="h-3.5 w-3.5" /> Assemble & Lock Master
          </button>
        </div>
      </div>

      {msg && <p className="rounded bg-indigo-500/10 border border-indigo-500/30 px-3 py-2 text-xs text-indigo-200">{msg}</p>}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Audio Stems */}
        <section className="lg:col-span-7 rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
              Audio Stems & Timeline
            </h3>
            <input
              ref={stemInputRef}
              type="file"
              accept=".wav,.mp3,.flac,.ogg,.m4a"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) void uploadStem(f);
                e.target.value = "";
              }}
            />
            <button
              onClick={() => stemInputRef.current?.click()}
              className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1 text-xs text-zinc-200 hover:bg-zinc-800"
            >
              <Upload className="h-3.5 w-3.5" /> Upload Stem
            </button>
          </div>

          <div className="space-y-2">
            <p className="text-[11px] font-medium text-zinc-300">Uploaded Project Stems</p>
            {(audioData?.available_stems ?? []).length === 0 ? (
              <p className="text-xs text-zinc-500">No WAV/MP3 stems uploaded yet.</p>
            ) : (
              (audioData?.available_stems ?? []).map((st) => (
                <div key={st.asset_id} className="flex items-center justify-between gap-2 rounded border border-zinc-800 bg-zinc-950 px-3 py-2 text-xs">
                  <span className="truncate font-mono text-zinc-300">{st.filename}</span>
                  <div className="flex gap-1.5 shrink-0">
                    <button
                      onClick={() => attachBgm(st.s3_key, st.filename)}
                      className="rounded bg-indigo-500/20 px-2 py-0.5 text-[10px] text-indigo-300"
                    >
                      + BGM
                    </button>
                    <button
                      onClick={() => attachDialogue(st.s3_key, st.filename)}
                      className="rounded bg-sky-500/20 px-2 py-0.5 text-[10px] text-sky-300"
                    >
                      + VO
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>

          <div className="space-y-2 pt-2 border-t border-zinc-800">
            <p className="text-[11px] font-medium text-zinc-300">BGM Tracks ({plan?.bgm_stems.length ?? 0})</p>
            {plan?.bgm_stems.map((b, i) => (
              <div key={`${b.cue_id}-${i}`} className="flex items-center justify-between rounded border border-zinc-800 bg-zinc-950 p-2 text-[11px]">
                <span className="text-zinc-200">{b.cue_id} ({b.start_cut} → {b.end_cut}, {b.gain_db} dB)</span>
                <button
                  onClick={() => {
                    setPlan({ ...plan, bgm_stems: plan.bgm_stems.filter((_, idx) => idx !== i) });
                    setDirty(true);
                  }}
                  className="text-rose-400"
                >
                  Remove
                </button>
              </div>
            ))}
          </div>

          <div className="space-y-2 pt-2 border-t border-zinc-800">
            <p className="text-[11px] font-medium text-zinc-300">Dialogue Stems ({plan?.dialogue_stems.length ?? 0})</p>
            {plan?.dialogue_stems.map((d, i) => (
              <div key={`${d.stem_id}-${i}`} className="flex items-center justify-between rounded border border-zinc-800 bg-zinc-950 p-2 text-[11px]">
                <span className="text-zinc-200">{d.stem_id} ({d.speaker_code} @ {d.anchor_cut} +{d.offset_sec}s)</span>
                <button
                  onClick={() => {
                    setPlan({ ...plan, dialogue_stems: plan.dialogue_stems.filter((_, idx) => idx !== i) });
                    setDirty(true);
                  }}
                  className="text-rose-400"
                >
                  Remove
                </button>
              </div>
            ))}
          </div>
        </section>

        {/* Mix & Ducking */}
        <section className="lg:col-span-5 rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-400">Mix & Ducking</h3>
            <div className="flex gap-1 text-[10px]">
              <button
                onClick={() => updateMix({ target_lufs: -16.0, target_tp: -1.5, target_lra: 11.0 })}
                className="rounded border border-zinc-700 bg-zinc-900 px-2 py-0.5 text-zinc-300"
              >
                Web (-16)
              </button>
              <button
                onClick={() => updateMix({ target_lufs: -23.0, target_tp: -1.0, target_lra: 11.0 })}
                className="rounded border border-zinc-700 bg-zinc-900 px-2 py-0.5 text-zinc-300"
              >
                Broadcast (-23)
              </button>
            </div>
          </div>

          {mix && (
            <div className="space-y-3 text-xs">
              <div className="grid grid-cols-3 gap-2">
                <label className="space-y-1">
                  <span className="text-[10px] text-zinc-500">LUFS</span>
                  <input
                    type="number"
                    step="0.5"
                    value={mix.target_lufs}
                    onChange={(e) => updateMix({ target_lufs: Number(e.target.value) })}
                    className="w-full rounded border border-zinc-800 bg-zinc-950 px-2 py-1 text-zinc-200"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[10px] text-zinc-500">True Peak</span>
                  <input
                    type="number"
                    step="0.1"
                    value={mix.target_tp}
                    onChange={(e) => updateMix({ target_tp: Number(e.target.value) })}
                    className="w-full rounded border border-zinc-800 bg-zinc-950 px-2 py-1 text-zinc-200"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[10px] text-zinc-500">LRA</span>
                  <input
                    type="number"
                    step="0.5"
                    value={mix.target_lra}
                    onChange={(e) => updateMix({ target_lra: Number(e.target.value) })}
                    className="w-full rounded border border-zinc-800 bg-zinc-950 px-2 py-1 text-zinc-200"
                  />
                </label>
              </div>

              <label className="block space-y-1">
                <div className="flex justify-between text-[11px]">
                  <span className="text-zinc-400">Duck Threshold</span>
                  <span className="font-mono text-zinc-300">{mix.duck_threshold}</span>
                </div>
                <input
                  type="range"
                  min="0.005"
                  max="0.2"
                  step="0.005"
                  value={mix.duck_threshold}
                  onChange={(e) => updateMix({ duck_threshold: Number(e.target.value) })}
                  className="w-full"
                />
              </label>

              <label className="block space-y-1">
                <div className="flex justify-between text-[11px]">
                  <span className="text-zinc-400">Duck Ratio</span>
                  <span className="font-mono text-zinc-300">{mix.duck_ratio}:1</span>
                </div>
                <input
                  type="range"
                  min="1"
                  max="12"
                  step="0.5"
                  value={mix.duck_ratio}
                  onChange={(e) => updateMix({ duck_ratio: Number(e.target.value) })}
                  className="w-full"
                />
              </label>

              <div className="grid grid-cols-2 gap-2">
                <label className="space-y-1">
                  <span className="text-[10px] text-zinc-500">Attack (ms)</span>
                  <input
                    type="number"
                    value={mix.duck_attack_ms}
                    onChange={(e) => updateMix({ duck_attack_ms: Number(e.target.value) })}
                    className="w-full rounded border border-zinc-800 bg-zinc-950 px-2 py-1 text-zinc-200"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[10px] text-zinc-500">Release (ms)</span>
                  <input
                    type="number"
                    value={mix.duck_release_ms}
                    onChange={(e) => updateMix({ duck_release_ms: Number(e.target.value) })}
                    className="w-full rounded border border-zinc-800 bg-zinc-950 px-2 py-1 text-zinc-200"
                  />
                </label>
              </div>

              <button
                onClick={savePlan}
                disabled={!dirty}
                className="w-full inline-flex items-center justify-center gap-1.5 rounded bg-indigo-600 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
              >
                <Save className="h-3.5 w-3.5" /> Save Audio Plan
              </button>
            </div>
          )}
        </section>
      </div>

      {/* Deliverables */}
      <section className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 space-y-3">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-400">Exported Deliverables</h3>
        {deliverables.length === 0 ? (
          <p className="text-xs text-zinc-500">No assembled masters yet.</p>
        ) : (
          <div className="space-y-2">
            {deliverables.map((d) => (
              <div key={d.id} className="flex flex-wrap items-center justify-between gap-2 rounded border border-zinc-800 bg-zinc-950 px-3 py-2 text-xs">
                <div>
                  <span className="font-mono text-zinc-200">{d.filename}</span>
                  <span className="ml-2 text-[10px] text-zinc-500">
                    {d.kind} {d.loudness_lufs !== null ? `• ${d.loudness_lufs.toFixed(1)} LUFS` : ""}
                  </span>
                </div>
                <a
                  href={d.url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1 text-[11px] text-zinc-200 hover:bg-zinc-800"
                >
                  <Download className="h-3 w-3" /> Download
                </a>
              </div>
            ))}
          </div>
        )}
      </section>

      {lockModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <div className="w-full max-w-sm rounded-xl border border-zinc-800 bg-zinc-950 p-5 space-y-3">
            <h3 className="text-sm font-semibold text-zinc-100">Lock Final Episode Master?</h3>
            <p className="text-xs text-zinc-400">
              All {cuts.length} cuts are approved. Assembling & locking sets episode status to{" "}
              <span className="font-mono text-emerald-300">locked</span> and exports MP4, EDL, and manifest JSON.
            </p>
            <div className="flex justify-end gap-2">
              <button onClick={() => setLockModal(false)} className="rounded border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300">
                Cancel
              </button>
              <button onClick={() => void assemble(false, true)} className="rounded bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white">
                Confirm Lock & Export
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

