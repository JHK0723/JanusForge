import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "./App";
import { createApiClient } from "./api/client";
import type { Study } from "./api/studies";
import { AuthProvider } from "./auth/AuthContext";

function renderApp(initialEntries: string[] = ["/"]) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <MemoryRouter initialEntries={initialEntries}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

function makeStudy(overrides: Partial<Study> = {}): Study {
  return {
    id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    name: "resnet-lr-sweep",
    status: "ACTIVE",
    stop_reason: null,
    code_ref: { kind: "storage", path: "teams/t1/uploads/u1/code.zip" },
    dataset_ref: { kind: "url", url: "https://example.com/data.csv" },
    direction: "maximize",
    search_space: { lr: { type: "float", low: 0.0001, high: 0.05, log: true } },
    strategy_type: "random",
    strategy_config: {},
    caps: { max_trials: 20, max_gpu_hours: 2, max_llm_tokens: 0 },
    requirements: { min_vram_gb: 0, min_ram_gb: 1, requires_gpu: false },
    reproduce_tolerance: { mode: "relative", value: 0.02 },
    image: "janusforge/python-cpu:3.12",
    limits: { cpus: 2, memory_gb: 4, timeout_s: 3600 },
    seed: 42,
    created_by: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    created_at: "2026-12-22T00:00:00Z",
    finished_at: null,
    trial_counts: { queued: 5, running: 2, succeeded: 3, failed: 0, cancelled: 0 },
    best_metric: 0.912,
    ...overrides,
  };
}

describe("JanusForge web app (B3 + B7)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders empty study list cleanly at phone and desktop widths", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: null }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );

    for (const width of [375, 1280]) {
      window.innerWidth = width;
      window.dispatchEvent(new Event("resize"));
      const { unmount } = renderApp(["/"]);

      expect(screen.getByRole("heading", { name: "Studies" })).toBeInTheDocument();
      await waitFor(() => {
        expect(screen.getByText("No studies yet")).toBeInTheDocument();
      });
      unmount();
    }
  });

  it("lists studies and shows study detail with trial counts and best metric", async () => {
    const study = makeStudy();
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      if (url.includes(`/v1/studies/${study.id}`)) {
        return Promise.resolve(
          new Response(JSON.stringify(study), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [study], next_cursor: null }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    });

    renderApp(["/"]);
    const link = await screen.findByRole("link", { name: /resnet-lr-sweep/i });
    expect(link).toHaveTextContent("ACTIVE");
    expect(link).toHaveTextContent("0.912");

    fireEvent.click(link);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "resnet-lr-sweep" })).toBeInTheDocument();
    });
    expect(screen.getByText("Best metric: 0.912")).toBeInTheDocument();
    expect(screen.getByText("janusforge/python-cpu:3.12")).toBeInTheDocument();
  });

  it("submits a new study and navigates to its detail page", async () => {
    const created = makeStudy({ id: "cccccccc-cccc-4ccc-8ccc-cccccccccccc", name: "new-sweep" });
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const method =
        input instanceof Request ? input.method.toUpperCase() : "GET";
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      if (method === "POST" && url.endsWith("/v1/studies")) {
        return Promise.resolve(
          new Response(JSON.stringify(created), {
            status: 201,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify(created), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    });

    renderApp(["/studies/new"]);

    fireEvent.change(screen.getByLabelText("Study name"), {
      target: { value: "new-sweep" },
    });
    fireEvent.change(screen.getByLabelText("Code upload ID (UUID)"), {
      target: { value: "11111111-1111-4111-8111-111111111111" },
    });
    fireEvent.change(screen.getByLabelText("Dataset URL (HTTPS)"), {
      target: { value: "https://example.com/train.csv" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Submit study" }));

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "new-sweep" })).toBeInTheDocument();
    });
    expect(fetchSpy).toHaveBeenCalled();
  });

  it("shows error state when studies API fails", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({ error: { code: "unauthorized", message: "missing bearer token", request_id: "r1" } }),
        { status: 401, headers: { "Content-Type": "application/json" } },
      ),
    );

    renderApp(["/"]);
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("missing bearer token");
    });
  });

  it("renders accessible sign-in form and validates empty submit", async () => {
    renderApp(["/login"]);

    expect(screen.getByLabelText("Email")).toBeInTheDocument();
    expect(screen.getByLabelText("Password")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Please enter both email and password.",
    );
  });

  it("creates typed OpenAPI client from docs/api/openapi.json schema", () => {
    const client = createApiClient("test-token");
    expect(typeof client.POST).toBe("function");
    expect(typeof client.GET).toBe("function");
  });
});
