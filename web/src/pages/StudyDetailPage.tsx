import { Link, useParams } from "react-router-dom";
import { useStudy } from "../api/studies";
import { StatusBadge } from "../components/StatusBadge";

export function StudyDetailPage() {
  const { studyId } = useParams<{ studyId: string }>();
  const { data: study, isLoading, isError, error, refetch } = useStudy(studyId);

  return (
    <section aria-labelledby="study-detail-heading" className="space-y-6">
      <div>
        <Link
          to="/"
          className="text-sm font-medium text-indigo-300 hover:text-indigo-200 focus:outline-none focus:ring-2 focus:ring-indigo-400"
        >
          &larr; Back to studies
        </Link>
      </div>

      {isLoading && (
        <div
          role="status"
          className="rounded-xl border border-slate-800 bg-slate-900 p-6 text-sm text-slate-300"
        >
          Loading study details...
        </div>
      )}

      {isError && (
        <div
          role="alert"
          className="flex flex-col gap-3 rounded-xl border border-rose-500/40 bg-rose-950/40 p-5 text-sm text-rose-200 sm:flex-row sm:items-center sm:justify-between"
        >
          <span>{error instanceof Error ? error.message : "Could not load study."}</span>
          <button
            type="button"
            onClick={() => void refetch()}
            className="self-start rounded-md border border-rose-400/50 bg-rose-900/60 px-3 py-1.5 font-medium text-white hover:bg-rose-800 focus:outline-none focus:ring-2 focus:ring-rose-400 sm:self-auto"
          >
            Retry
          </button>
        </div>
      )}

      {study && (
        <div className="space-y-6">
          <div className="flex flex-col gap-3 rounded-xl border border-slate-800 bg-slate-900 p-5 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h1 id="study-detail-heading" className="text-2xl font-semibold text-white">
                {study.name}
              </h1>
              <p className="mt-1 text-sm text-slate-300">
                Strategy: {study.strategy_type} · Direction: {study.direction} · Seed:{" "}
                {study.seed}
              </p>
              {study.stop_reason && (
                <p className="mt-1 text-xs text-amber-300">Stop reason: {study.stop_reason}</p>
              )}
            </div>
            <div className="flex flex-col items-start gap-2 sm:items-end">
              <StatusBadge status={study.status} />
              <span className="text-sm font-medium text-indigo-300">
                Best metric: {study.best_metric !== null ? study.best_metric : "—"}
              </span>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-5">
            {(
              [
                ["Queued", study.trial_counts.queued ?? 0],
                ["Running", study.trial_counts.running ?? 0],
                ["Succeeded", study.trial_counts.succeeded ?? 0],
                ["Failed", study.trial_counts.failed ?? 0],
                ["Cancelled", study.trial_counts.cancelled ?? 0],
              ] as const
            ).map(([label, count]) => (
              <div
                key={label}
                className="rounded-xl border border-slate-800 bg-slate-900 p-4 text-center"
              >
                <div className="text-xs text-slate-400">{label}</div>
                <div className="mt-1 text-xl font-semibold text-white">{count}</div>
              </div>
            ))}
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <div className="rounded-xl border border-slate-800 bg-slate-900 p-5 space-y-3">
              <h2 className="text-base font-semibold text-white">Caps &amp; Runtime</h2>
              <dl className="grid grid-cols-2 gap-y-2 text-sm">
                <dt className="text-slate-400">Max trials</dt>
                <dd className="text-slate-100">{study.caps.max_trials}</dd>
                <dt className="text-slate-400">Max GPU hours</dt>
                <dd className="text-slate-100">{study.caps.max_gpu_hours}</dd>
                <dt className="text-slate-400">Image</dt>
                <dd className="break-all font-mono text-xs text-slate-100">{study.image}</dd>
                <dt className="text-slate-400">Limits</dt>
                <dd className="text-slate-100">
                  {study.limits.cpus} CPU · {study.limits.memory_gb} GB ·{" "}
                  {study.limits.timeout_s}s
                </dd>
                <dt className="text-slate-400">Dataset URL</dt>
                <dd className="break-all text-xs text-slate-200">{study.dataset_ref.url}</dd>
              </dl>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900 p-5 space-y-3">
              <h2 className="text-base font-semibold text-white">Search Space</h2>
              <pre className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950 p-3 text-xs text-slate-200">
                {JSON.stringify(study.search_space, null, 2)}
              </pre>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
