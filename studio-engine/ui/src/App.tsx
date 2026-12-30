import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { FolderKanban, Settings } from "lucide-react";
import JobsDrawer from "./components/JobsDrawer";
import LightboxModal from "./components/LightboxModal";
import SettingsDrawer from "./components/SettingsDrawer";
import StageTabs from "./components/StageTabs";
import TopBar from "./components/TopBar";
import AudioMasterTab from "./pages/AudioMasterTab";
import BibleSetteiTab from "./pages/BibleSetteiTab";
import DirectorGateTab from "./pages/DirectorGateTab";
import ProductionBoardTab from "./pages/ProductionBoardTab";
import ProjectsHub from "./pages/ProjectsHub";
import ScriptTab from "./pages/ScriptTab";
import StoryboardTab from "./pages/StoryboardTab";
import { useStudioStore } from "./store/studioStore";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 2000,
      retry: 1,
    },
  },
});

function StudioShell() {
  const { activeTab, setActiveTab, setSettingsDrawerOpen } = useStudioStore();
  const showStageTabs = activeTab !== "hub";

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-zinc-950 text-zinc-100 font-sans">
      <TopBar />
      <div className="flex flex-1 min-h-0 overflow-hidden">
        {/* Compact Left Rail */}
        <aside className="hidden sm:flex w-12 shrink-0 flex-col items-center justify-between border-r border-zinc-800 bg-zinc-950 py-3">
          <div className="flex flex-col items-center gap-2">
            <button
              onClick={() => setActiveTab("hub")}
              title="All Projects"
              className={`rounded-lg p-2 transition ${
                activeTab === "hub"
                  ? "bg-indigo-600/20 text-indigo-300"
                  : "text-zinc-500 hover:bg-zinc-900 hover:text-zinc-200"
              }`}
            >
              <FolderKanban className="h-4 w-4" />
            </button>
          </div>
          <button
            onClick={() => setSettingsDrawerOpen(true)}
            title="System Health & Settings"
            className="rounded-lg p-2 text-zinc-500 hover:bg-zinc-900 hover:text-zinc-200"
          >
            <Settings className="h-4 w-4" />
          </button>
        </aside>

        {/* Main Workspace */}
        <div className="flex flex-1 flex-col min-w-0 min-h-0 overflow-hidden">
          {showStageTabs && <StageTabs />}
          <main className="flex-1 min-h-0 overflow-y-auto bg-zinc-950">
            {activeTab === "hub" && <ProjectsHub />}
            {activeTab === "script" && <ScriptTab />}
            {activeTab === "bible" && <BibleSetteiTab />}
            {activeTab === "storyboard" && <StoryboardTab />}
            {activeTab === "production" && <ProductionBoardTab />}
            {activeTab === "director" && <DirectorGateTab />}
            {activeTab === "audio" && <AudioMasterTab />}
          </main>
        </div>
      </div>

      <JobsDrawer />
      <SettingsDrawer />
      <LightboxModal />
    </div>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <StudioShell />
    </QueryClientProvider>
  );
}

