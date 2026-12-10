import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "./App";
import { createApiClient } from "./api/client";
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

describe("JanusForge web shell (Task B3)", () => {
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

  it("shows study API unavailable notice on 404", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("Not Found", { status: 404 }),
    );

    renderApp(["/"]);
    await waitFor(() => {
      expect(screen.getByText("Study API is not available yet")).toBeInTheDocument();
    });
  });

  it("shows error state when studies API fails", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("Internal Server Error", { status: 500 }),
    );

    renderApp(["/"]);
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("HTTP 500");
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
