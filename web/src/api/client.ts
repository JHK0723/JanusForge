import createClient from "openapi-fetch";
import type { paths } from "./schema";
import { getWebEnv } from "../lib/env";

export type ApiClient = ReturnType<typeof createClient<paths>>;

export function createApiClient(accessToken?: string | null): ApiClient {
  const { apiUrl } = getWebEnv();
  return createClient<paths>({
    baseUrl: apiUrl,
    headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : undefined,
  });
}
