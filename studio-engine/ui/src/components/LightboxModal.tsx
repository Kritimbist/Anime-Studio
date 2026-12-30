import { useEffect } from "react";
import { X } from "lucide-react";
import { useStudioStore } from "../store/studioStore";

export default function LightboxModal() {
  const { lightbox, closeLightbox } = useStudioStore();

  useEffect(() => {
    if (!lightbox) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeLightbox();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [lightbox, closeLightbox]);

  if (!lightbox) return null;

  return (
    <div
      className="fixed inset-0 z-[60] flex flex-col items-center justify-center bg-black/90 p-6"
      onClick={closeLightbox}
    >
      <button
        onClick={closeLightbox}
        className="absolute right-5 top-5 rounded-full bg-zinc-900/90 p-2 text-zinc-300 hover:text-white border border-zinc-700"
      >
        <X className="h-5 w-5" />
      </button>
      <img
        src={lightbox.url}
        alt={lightbox.caption}
        className="max-h-[85vh] max-w-[92vw] rounded-lg border border-zinc-800 object-contain shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      />
      <p className="mt-3 text-xs text-zinc-300">{lightbox.caption}</p>
    </div>
  );
}

