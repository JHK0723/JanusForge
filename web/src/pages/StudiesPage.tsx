import { useStudies } from "../api/studies";

export function StudiesPage() {
  const { data, isLoading, isError, error, refetch } = useStudies();
  const studies = data?.items ?? [];

  return (
    <section aria-labelledby="studies-heading" className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 id="studies-heading" className="text-2xl font-semibold text-white">
            Studies
          </h1>
          <p className="mt-1 text-sm text-slate-300">
            Budgeted hyperparameter sweeps and reproducible experiment runs.
          </p>
        </div>
      </div>

      {isLoading && (
        <div
          role="status"
          className="rounded-xl border border-slate-800 bg-slate-900 p-6 text-sm text-slate-300"
        >
          Loading studies...
        </div>
      )}

      {isError && (
        <div
          role="alert"
          className="flex flex-col gap-3 rounded-xl border border-rose-500/40 bg-rose-950/40 p-5 text-sm text-rose-200 sm:flex-row sm:items-center sm:justify-between"
        >
          <span>{error instanceof Error ? error.message : "Could not load studies."}</span>
          <button
            type="button"
            onClick={() => void refetch()}
            className="self-start rounded-md border border-rose-400/50 bg-rose-900/60 px-3 py-1.5 font-medium text-white hover:bg-rose-800 focus:outline-none focus:ring-2 focus:ring-rose-400 sm:self-auto"
          >
            Retry
          </button>
        </div>
      )}

      {!isLoading && !isError && data?.apiUnavailable && (
        <div
          role="status"
          className="rounded-xl border border-amber-500/40 bg-amber-950/30 p-6 text-sm text-amber-200"
        >
          <p className="font-medium text-amber-100">Study API is not available yet</p>
          <p className="mt-1 text-amber-200/90">
            <code className="font-mono">/v1/studies</code> returned 404. Check{" "}
            <code className="font-mono">VITE_API_URL</code> or wait for the Study API (A12).
          </p>
        </div>
      )}

      {!isLoading && !isError && !data?.apiUnavailable && studies.length === 0 && (
        <div className="rounded-xl border border-dashed border-slate-700 bg-slate-900/60 p-8 text-center">
          <h2 className="text-base font-medium text-white">No studies yet</h2>
          <p className="mx-auto mt-2 max-w-md text-sm text-slate-300">
            Once the Study API is connected, your team&apos;s sweeps will appear here with live
            trial metrics and budget caps.
          </p>
        </div>
      )}

      {!isLoading && !isError && studies.length > 0 && (
        <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {studies.map((study) => (
            <li
              key={study.id}
              className="rounded-xl border border-slate-800 bg-slate-900 p-4 shadow-sm"
            >
              <div className="flex items-start justify-between gap-2">
                <h2 className="font-medium text-white">{study.name}</h2>
                <span className="rounded bg-slate-800 px-2 py-0.5 text-xs font-medium text-slate-200">
                  {study.status}
                </span>
              </div>
              <p className="mt-2 text-xs text-slate-400">
                Strategy: {study.strategy_type} · Direction: {study.direction}
              </p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
