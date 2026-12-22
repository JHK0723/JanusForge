import type { Study } from "../api/studies";

const STATUS_STYLE: Record<Study["status"], { symbol: string; classes: string }> = {
  ACTIVE: {
    symbol: "●",
    classes: "border-indigo-500/40 bg-indigo-950/60 text-indigo-200",
  },
  COMPLETED: {
    symbol: "✓",
    classes: "border-emerald-500/40 bg-emerald-950/60 text-emerald-200",
  },
  STOPPED_AT_CAP: {
    symbol: "■",
    classes: "border-amber-500/40 bg-amber-950/60 text-amber-200",
  },
  CANCELLED: {
    symbol: "—",
    classes: "border-slate-600 bg-slate-800 text-slate-300",
  },
  FAILED: {
    symbol: "!",
    classes: "border-rose-500/40 bg-rose-950/60 text-rose-200",
  },
};

export function StatusBadge({ status }: { status: Study["status"] }) {
  const style = STATUS_STYLE[status];
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs font-medium ${style.classes}`}
    >
      <span aria-hidden="true">{style.symbol}</span>
      <span>{status}</span>
    </span>
  );
}
