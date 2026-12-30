import DirectorReviewApp from "../DirectorReviewApp";
import { useStudioStore } from "../store/studioStore";

export default function DirectorGateTab() {
  const { projectSlug, episodeId, reviewerId, openLightbox } = useStudioStore();
  return (
    <DirectorReviewApp
      embeddedProjectSlug={projectSlug}
      embeddedEpisodeId={episodeId}
      embeddedReviewerId={reviewerId}
      onOpenLightbox={openLightbox}
    />
  );
}

