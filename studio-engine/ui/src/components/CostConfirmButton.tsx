import { useState } from "react";
import { Loader2 } from "lucide-react";

interface CostConfirmButtonProps {
  label: string;
  estUsd: number;
  isMock: boolean;
  budgetExceeded?: boolean;
  busy?: boolean;
  disabled?: boolean;
  className?: string;
  requireConfirmWhenLive?: boolean;
  onClick: () => void | Promise<void>;
}

export default function CostConfirmButton({
  label,
  estUsd,
  isMock,
  budgetExceeded = false,
  busy = false,
  disabled = false,
  className = "",
  requireConfirmWhenLive = true,
  onClick,
}: CostConfirmButtonProps) {
  const [confirming, setConfirming] = useState(false);
  const displayCost = isMock ? "$0.00" : `~$${estUsd.toFixed(2)}`;
  const isDisabled = disabled || busy || (!isMock && budgetExceeded);

  const handleClick = () => {
    if (isDisabled) return;
    if (!isMock && requireConfirmWhenLive && !confirming && estUsd > 0) {
      setConfirming(true);
      return;
    }
    setConfirming(false);
    void onClick();
  };

  if (confirming) {
    return (
      <span className="inline-flex items-center gap-1">
        <button
          onClick={handleClick}
          className="rounded-md bg-amber-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-amber-500"
        >
          Confirm {displayCost}
        </button>
        <button
          onClick={() => setConfirming(false)}
          className="rounded-md border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs text-zinc-300 hover:bg-zinc-800"
        >
          Cancel
        </button>
      </span>
    );
  }

  return (
    <button
      onClick={handleClick}
      disabled={isDisabled}
      title={!isMock && budgetExceeded ? "Episode budget cap reached" : undefined}
      className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition disabled:cursor-not-allowed disabled:opacity-45 ${
        className || "bg-indigo-600 text-white hover:bg-indigo-500"
      }`}
    >
      {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
      <span>{label}</span>
      {estUsd > 0 && (
        <span className="rounded bg-black/25 px-1.5 py-0.5 text-[10px] tabular-nums">
          {displayCost}
        </span>
      )}
    </button>
  );
}

