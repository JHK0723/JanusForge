import { Link } from "react-router-dom";
import { useInfiniteStudies } from "../api/studies";
import { StatusBadge } from "../components/StatusBadge";

export function StudiesPage() {
  const {
    data,
    isLoading,
    isError,
    error,
    refetch,
    hasNextPage,
    fetchNextPage,
    isFetchingNextPage,
  } = useInfiniteStudies();
  const studies = data?.pages.flatMap((page) => page.items) ?? [];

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

        <Link
          to="/studies/new"
          className="inline-flex items-center justify-center rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-400"
        >
          New study
        </Link>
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

      {!isLoading && !isError && studies.length === 0 && (
        <div className="rounded-xl border border-dashed border-slate-700 bg-slate-900/60 p-8 text-center">
          <h2 className="text-base font-medium text-white">No studies yet</h2>
          <p className="mx-auto mt-2 max-w-md text-sm text-slate-300">
            Submit your first budgeted sweep to queue trials across your team&apos;s workers.
          </p>
          <Link
            to="/studies/new"
            className="mt-4 inline-flex rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-400"
          >
            Submit study
          </Link>
        </div>
      )}

      {!isLoading && !isError && studies.length > 0 && (
        <>
          <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {studies.map((study) => {
              const counts = study.trial_counts;
              return (
                <li key={study.id}>
                  <Link
                    to={`/studies/${study.id}`}
                    className="block rounded-xl border border-slate-800 bg-slate-900 p-4 shadow-sm transition-colors hover:border-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-400"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <h2 className="font-medium text-white">{study.name}</h2>
                      <StatusBadge status={study.status} />
                    </div>
                    <p className="mt-2 text-xs text-slate-400">
                      Strategy: {study.strategy_type} · Direction: {study.direction}
                    </p>
                    <dl className="mt-3 grid grid-cols-3 gap-2 border-t border-slate-800 pt-3 text-xs">
                      <div>
                        <dt className="text-slate-400">Queued</dt>
                        <dd className="font-medium text-slate-100">{counts.queued ?? 0}</dd>
                      </div>
                      <div>
                        <dt className="text-slate-400">Running</dt>
                        <dd className="font-medium text-slate-100">{counts.running ?? 0}</dd>
                      </div>
                      <div>
                        <dt className="text-slate-400">Succeeded</dt>
                        <dd className="font-medium text-slate-100">{counts.succeeded ?? 0}</dd>
                      </div>
                    </dl>
                    {study.best_metric !== null && (
                      <p className="mt-2 text-xs font-medium text-indigo-300">
                        Best metric: {study.best_metric}
                      </p>
                    )}
                  </Link>
                </li>
              );
            })}
          </ul>
          {hasNextPage && (
            <div className="flex justify-center pt-2">
              <button
                type="button"
                disabled={isFetchingNextPage}
                onClick={() => void fetchNextPage()}
                className="rounded-lg border border-slate-700 bg-slate-900 px-4 py-2 text-sm font-medium text-slate-200 hover:border-slate-500 hover:text-white focus:outline-none focus:ring-2 focus:ring-indigo-400 disabled:opacity-60"
              >
                {isFetchingNextPage ? "Loading..." : "Load more"}
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
