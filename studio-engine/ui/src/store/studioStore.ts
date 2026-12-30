import { create } from "zustand";
import type { StageTabId } from "../api/types";

const REVIEWER_KEY = "studio_os_reviewer_id";

interface LightboxState {
  url: string;
  caption: string;
}

interface StudioState {
  projectSlug: string | null;
  episodeId: string | null;
  activeTab: StageTabId;
  reviewerId: string;
  jobsDrawerOpen: boolean;
  settingsDrawerOpen: boolean;
  lightbox: LightboxState | null;
  setProjectSlug: (slug: string | null) => void;
  setEpisodeId: (id: string | null) => void;
  setActiveTab: (tab: StageTabId) => void;
  setReviewerId: (id: string) => void;
  setJobsDrawerOpen: (open: boolean) => void;
  setSettingsDrawerOpen: (open: boolean) => void;
  openLightbox: (url: string, caption: string) => void;
  closeLightbox: () => void;
}

const initialReviewer =
  typeof window !== "undefined" ? window.localStorage.getItem(REVIEWER_KEY) || "director" : "director";

export const useStudioStore = create<StudioState>((set) => ({
  projectSlug: null,
  episodeId: null,
  activeTab: "hub",
  reviewerId: initialReviewer,
  jobsDrawerOpen: false,
  settingsDrawerOpen: false,
  lightbox: null,
  setProjectSlug: (slug) => set({ projectSlug: slug, episodeId: null }),
  setEpisodeId: (id) => set({ episodeId: id }),
  setActiveTab: (tab) => set({ activeTab: tab }),
  setReviewerId: (id) => {
    if (typeof window !== "undefined") window.localStorage.setItem(REVIEWER_KEY, id);
    set({ reviewerId: id });
  },
  setJobsDrawerOpen: (open) => set({ jobsDrawerOpen: open }),
  setSettingsDrawerOpen: (open) => set({ settingsDrawerOpen: open }),
  openLightbox: (url, caption) => set({ lightbox: { url, caption } }),
  closeLightbox: () => set({ lightbox: null }),
}));

