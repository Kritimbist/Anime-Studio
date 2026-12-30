import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch, apiUpload } from "./client";
import type {
  AudioPlan,
  AudioStemAsset,
  ChapterItem,
  CutListItem,
  DeliverableAsset,
  EpisodeSummary,
  GenerationJob,
  ProjectBible,
  ProjectSummary,
  SceneItem,
  SetteiEntity,
  SystemStatus,
  UiJob,
} from "./types";

const POLL_OPTS = {
  refetchInterval: 5000,
  refetchIntervalInBackground: false,
} as const;

export function useSystemStatus() {
  return useQuery({
    queryKey: ["system-status"],
    queryFn: () => apiFetch<SystemStatus>("/api/system/status"),
    refetchInterval: 15000,
    refetchIntervalInBackground: false,
  });
}

export function useProjects() {
  return useQuery({
    queryKey: ["projects"],
    queryFn: () => apiFetch<ProjectSummary[]>("/api/projects"),
  });
}

export function useEpisodes(projectSlug: string | null) {
  return useQuery({
    queryKey: ["episodes", projectSlug],
    queryFn: () => apiFetch<EpisodeSummary[]>(`/api/projects/${projectSlug}/episodes`),
    enabled: Boolean(projectSlug),
    ...POLL_OPTS,
  });
}

export function useChapters(projectSlug: string | null) {
  return useQuery({
    queryKey: ["chapters", projectSlug],
    queryFn: () => apiFetch<ChapterItem[]>(`/api/projects/${projectSlug}/chapters`),
    enabled: Boolean(projectSlug),
  });
}

export function useScenes(episodeId: string | null) {
  return useQuery({
    queryKey: ["scenes", episodeId],
    queryFn: () => apiFetch<SceneItem[]>(`/api/episodes/${episodeId}/scenes`),
    enabled: Boolean(episodeId),
    ...POLL_OPTS,
  });
}

export function useBible(projectSlug: string | null) {
  return useQuery({
    queryKey: ["bible", projectSlug],
    queryFn: () => apiFetch<ProjectBible>(`/api/projects/${projectSlug}/bible`),
    enabled: Boolean(projectSlug),
  });
}

export function useSettei(projectSlug: string | null) {
  return useQuery({
    queryKey: ["settei", projectSlug],
    queryFn: () => apiFetch<SetteiEntity[]>(`/api/projects/${projectSlug}/settei`),
    enabled: Boolean(projectSlug),
    ...POLL_OPTS,
  });
}

export function useCuts(episodeId: string | null) {
  return useQuery({
    queryKey: ["cuts", episodeId],
    queryFn: () => apiFetch<CutListItem[]>(`/api/episodes/${episodeId}/cuts`),
    enabled: Boolean(episodeId),
    ...POLL_OPTS,
  });
}

export function useUiJobs(projectSlug: string | null) {
  return useQuery({
    queryKey: ["ui-jobs", projectSlug],
    queryFn: () => apiFetch<UiJob[]>(`/api/projects/${projectSlug}/ui-jobs?limit=40`),
    enabled: Boolean(projectSlug),
    ...POLL_OPTS,
  });
}

export function useGenerationJobs(episodeId: string | null) {
  return useQuery({
    queryKey: ["gen-jobs", episodeId],
    queryFn: () => apiFetch<GenerationJob[]>(`/api/episodes/${episodeId}/jobs`),
    enabled: Boolean(episodeId),
    ...POLL_OPTS,
  });
}

export function useAudioPlan(episodeId: string | null) {
  return useQuery({
    queryKey: ["audio-plan", episodeId],
    queryFn: () =>
      apiFetch<{
        episode_id: string;
        plan: AudioPlan;
        available_stems: AudioStemAsset[];
        updated_at: string | null;
      }>(`/api/episodes/${episodeId}/audio-plan`),
    enabled: Boolean(episodeId),
  });
}

export function useDeliverables(episodeId: string | null) {
  return useQuery({
    queryKey: ["deliverables", episodeId],
    queryFn: () => apiFetch<DeliverableAsset[]>(`/api/episodes/${episodeId}/deliverables`),
    enabled: Boolean(episodeId),
    ...POLL_OPTS,
  });
}

export function useCreateProject() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: {
      title: string;
      slug: string;
      target_aspect_ratio: string;
      target_fps: number;
      default_ep_budget_usd: number;
      default_video_provider: string;
    }) => apiFetch<ProjectSummary>("/api/projects", { method: "POST", body: JSON.stringify(payload) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["projects"] }),
  });
}

export function useCreateEpisode(projectSlug: string | null) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: { title: string; ep_number?: number; budget_cap_usd?: number }) =>
      apiFetch<EpisodeSummary>(`/api/projects/${projectSlug}/episodes`, {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["episodes", projectSlug] });
      qc.invalidateQueries({ queryKey: ["projects"] });
    },
  });
}

export function useUploadDocument(projectSlug: string | null) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (file: File) => {
      const fd = new FormData();
      fd.append("file", file);
      return apiUpload(`/api/projects/${projectSlug}/documents`, fd);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["chapters", projectSlug] }),
  });
}

