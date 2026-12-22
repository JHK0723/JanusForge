import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useCreateStudy, type StudyCreate } from "../api/studies";

const DEFAULT_SEARCH_SPACE = JSON.stringify(
  {
    lr: { type: "float", low: 0.0001, high: 0.05, log: true },
  },
  null,
  2,
);

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function NewStudyPage() {
  const navigate = useNavigate();
  const createStudy = useCreateStudy();

  const [name, setName] = useState("");
  const [uploadId, setUploadId] = useState("");
  const [datasetUrl, setDatasetUrl] = useState("");
  const [direction, setDirection] = useState<StudyCreate["direction"]>("maximize");
  const [strategyType, setStrategyType] = useState<"random" | "tpe" | "llm">("random");
  const [maxTrials, setMaxTrials] = useState("20");
  const [maxGpuHours, setMaxGpuHours] = useState("2");
  const [requiresGpu, setRequiresGpu] = useState(false);
  const [minRamGb, setMinRamGb] = useState("1");
  const [minVramGb, setMinVramGb] = useState("0");
  const [searchSpaceText, setSearchSpaceText] = useState(DEFAULT_SEARCH_SPACE);
  const [formError, setFormError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);

    if (!name.trim()) {
      setFormError("Study name is required.");
      return;
    }
    if (!UUID_RE.test(uploadId.trim())) {
      setFormError("Code upload ID must be a valid UUID.");
      return;
    }
    if (!datasetUrl.trim().startsWith("https://")) {
      setFormError("Dataset URL must start with https://.");
      return;
    }

    let parsedSpace: Record<string, Record<string, unknown>>;
    try {
      const parsed: unknown = JSON.parse(searchSpaceText);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        setFormError("Search space must be a JSON object.");
        return;
      }
      parsedSpace = parsed as Record<string, Record<string, unknown>>;
    } catch {
      setFormError("Search space is not valid JSON.");
      return;
    }

    const trialsNum = Number.parseInt(maxTrials, 10);
    const gpuHoursNum = Number.parseFloat(maxGpuHours);
    if (!Number.isFinite(trialsNum) || trialsNum < 1) {
      setFormError("Max trials must be at least 1.");
      return;
    }
    if (!Number.isFinite(gpuHoursNum) || gpuHoursNum <= 0) {
      setFormError("Max GPU hours must be greater than 0.");
      return;
    }

    const payload: StudyCreate = {
      name: name.trim(),
      code_ref: { kind: "upload", upload_id: uploadId.trim() },
      dataset_ref: { kind: "url", url: datasetUrl.trim() },
      direction,
      search_space: parsedSpace,
      strategy: { type: strategyType, config: {} },
      caps: {
        max_trials: trialsNum,
        max_gpu_hours: gpuHoursNum,
        max_llm_tokens: 0,
      },
      requirements: {
        requires_gpu: requiresGpu,
        min_ram_gb: Number.parseFloat(minRamGb) || 0,
        min_vram_gb: Number.parseFloat(minVramGb) || 0,
      },
      limits: {
        cpus: 2,
        memory_gb: 4,
        timeout_s: 3600,
      },
    };

    try {
      const created = await createStudy.mutateAsync(payload);
      navigate(`/studies/${created.id}`);
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Failed to submit study.");
    }
  }

  return (
    <section aria-labelledby="new-study-heading" className="mx-auto max-w-2xl space-y-6">
      <div>
        <Link
          to="/"
          className="text-sm font-medium text-indigo-300 hover:text-indigo-200 focus:outline-none focus:ring-2 focus:ring-indigo-400"
        >
          &larr; Back to studies
        </Link>
        <h1 id="new-study-heading" className="mt-2 text-2xl font-semibold text-white">
          Submit study
        </h1>
        <p className="mt-1 text-sm text-slate-300">
          Configure your search space, hardware requirements, and hard caps.
        </p>
      </div>

      <form
        onSubmit={(e) => void handleSubmit(e)}
        className="space-y-5 rounded-xl border border-slate-800 bg-slate-900 p-6"
        noValidate
      >
        <div>
          <label htmlFor="study-name" className="block text-sm font-medium text-slate-200">
            Study name
          </label>
          <input
            id="study-name"
            type="text"
            required
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="resnet-lr-sweep"
            className="mt-1 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder-slate-500 focus:border-indigo-400 focus:outline-none focus:ring-2 focus:ring-indigo-400"
          />
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="upload-id" className="block text-sm font-medium text-slate-200">
              Code upload ID (UUID)
            </label>
            <input
              id="upload-id"
              type="text"
              required
              value={uploadId}
              onChange={(e) => setUploadId(e.target.value)}
              placeholder="11111111-1111-4111-8111-111111111111"
              className="mt-1 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-white placeholder-slate-500 focus:border-indigo-400 focus:outline-none focus:ring-2 focus:ring-indigo-400"
            />
            <p className="mt-1 text-xs text-slate-400">
              Signed code upload lands in A17; enter any valid UUID for API validation.
            </p>
          </div>

          <div>
            <label htmlFor="dataset-url" className="block text-sm font-medium text-slate-200">
              Dataset URL (HTTPS)
            </label>
            <input
              id="dataset-url"
              type="url"
              required
              value={datasetUrl}
              onChange={(e) => setDatasetUrl(e.target.value)}
              placeholder="https://example.com/dataset.csv"
              className="mt-1 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder-slate-500 focus:border-indigo-400 focus:outline-none focus:ring-2 focus:ring-indigo-400"
            />
          </div>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="direction" className="block text-sm font-medium text-slate-200">
              Direction
            </label>
            <select
              id="direction"
              value={direction}
              onChange={(e) => setDirection(e.target.value as StudyCreate["direction"])}
              className="mt-1 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-indigo-400 focus:outline-none focus:ring-2 focus:ring-indigo-400"
            >
              <option value="maximize">maximize</option>
              <option value="minimize">minimize</option>
            </select>
          </div>

          <div>
            <label htmlFor="strategy" className="block text-sm font-medium text-slate-200">
              Strategy
            </label>
            <select
              id="strategy"
              value={strategyType}
              onChange={(e) => setStrategyType(e.target.value as "random" | "tpe" | "llm")}
              className="mt-1 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-indigo-400 focus:outline-none focus:ring-2 focus:ring-indigo-400"
            >
              <option value="random">random</option>
              <option value="tpe" disabled>
                tpe (coming in B12)
              </option>
              <option value="llm" disabled>
                llm (coming in B15)
              </option>
            </select>
          </div>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="max-trials" className="block text-sm font-medium text-slate-200">
              Max trials
            </label>
            <input
              id="max-trials"
              type="number"
              min={1}
              value={maxTrials}
              onChange={(e) => setMaxTrials(e.target.value)}
              className="mt-1 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-indigo-400 focus:outline-none focus:ring-2 focus:ring-indigo-400"
            />
          </div>

          <div>
            <label htmlFor="max-gpu-hours" className="block text-sm font-medium text-slate-200">
              Max GPU hours
            </label>
            <input
              id="max-gpu-hours"
              type="number"
              min={0.1}
              step="0.1"
              value={maxGpuHours}
              onChange={(e) => setMaxGpuHours(e.target.value)}
              className="mt-1 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-indigo-400 focus:outline-none focus:ring-2 focus:ring-indigo-400"
            />
          </div>
        </div>

        <div className="grid gap-4 sm:grid-cols-3">
          <div className="flex items-center gap-2 pt-6">
            <input
              id="requires-gpu"
              type="checkbox"
              checked={requiresGpu}
              onChange={(e) => setRequiresGpu(e.target.checked)}
              className="h-4 w-4 rounded border-slate-700 bg-slate-950 text-indigo-600 focus:ring-indigo-400"
            />
            <label htmlFor="requires-gpu" className="text-sm font-medium text-slate-200">
              Requires GPU
            </label>
          </div>

          <div>
            <label htmlFor="min-ram" className="block text-sm font-medium text-slate-200">
              Min RAM (GB)
            </label>
            <input
              id="min-ram"
              type="number"
              min={0}
              step="0.5"
              value={minRamGb}
              onChange={(e) => setMinRamGb(e.target.value)}
              className="mt-1 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-indigo-400 focus:outline-none focus:ring-2 focus:ring-indigo-400"
            />
          </div>

          <div>
            <label htmlFor="min-vram" className="block text-sm font-medium text-slate-200">
              Min VRAM (GB)
            </label>
            <input
              id="min-vram"
              type="number"
              min={0}
              step="0.5"
              value={minVramGb}
              onChange={(e) => setMinVramGb(e.target.value)}
              className="mt-1 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-indigo-400 focus:outline-none focus:ring-2 focus:ring-indigo-400"
            />
          </div>
        </div>

        <div>
          <label htmlFor="search-space" className="block text-sm font-medium text-slate-200">
            Search space (JSON)
          </label>
          <textarea
            id="search-space"
            rows={5}
            value={searchSpaceText}
            onChange={(e) => setSearchSpaceText(e.target.value)}
            className="mt-1 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-white focus:border-indigo-400 focus:outline-none focus:ring-2 focus:ring-indigo-400"
          />
        </div>

        {formError && (
          <p role="alert" className="text-sm font-medium text-rose-400">
            {formError}
          </p>
        )}

        <button
          type="submit"
          disabled={createStudy.isPending}
          className="w-full rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 focus:outline-none focus:ring-2 focus:ring-indigo-400"
        >
          {createStudy.isPending ? "Submitting..." : "Submit study"}
        </button>
      </form>
    </section>
  );
}
