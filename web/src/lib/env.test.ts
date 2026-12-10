import { afterEach, describe, expect, it, vi } from "vitest";
import { getWebEnv } from "./env";

describe("getWebEnv", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("uses same-origin /v1 in dev when VITE_API_URL is unset, so the Vite proxy applies", () => {
    vi.stubEnv("VITE_API_URL", undefined);
    expect(import.meta.env.DEV).toBe(true);
    expect(getWebEnv().apiUrl).toBe("");
  });

  it("uses VITE_API_URL when set, without a trailing slash", () => {
    vi.stubEnv("VITE_API_URL", "https://api.example.test/");
    expect(getWebEnv().apiUrl).toBe("https://api.example.test");
  });
});
