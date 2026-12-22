import createClient from "openapi-fetch";
import type { paths } from "./schema";
import { getWebEnv } from "../lib/env";

export type ApiClient = ReturnType<typeof createClient<paths>>;

export function createApiClient(accessToken?: string | null): ApiClient {
  const { apiUrl } = getWebEnv();
  const baseUrl =
    apiUrl || (typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:8000");
  return createClient<paths>({
    baseUrl,
    headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : undefined,
  });
}
