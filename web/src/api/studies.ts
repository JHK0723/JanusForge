import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../auth/AuthContext";
import { getWebEnv } from "../lib/env";

export interface StudySummary {
  id: string;
  name: string;
  status: string;
  strategy_type: string;
  direction: string;
  created_at: string;
}

export interface StudyListResponse {
  items: StudySummary[];
  next_cursor: string | null;
  apiUnavailable?: boolean;
}

export async function fetchStudies(accessToken: string | null): Promise<StudyListResponse> {
  const { apiUrl } = getWebEnv();
  const headers: Record<string, string> = {};
  if (accessToken) {
    headers.Authorization = `Bearer ${accessToken}`;
  }

  const response = await fetch(`${apiUrl}/v1/studies`, { headers });
  if (response.status === 404) {
    // Study endpoints arrive in A12; surface an honest notice instead of an empty list.
    return { items: [], next_cursor: null, apiUnavailable: true };
  }
  if (!response.ok) {
    throw new Error(`Failed to load studies (HTTP ${response.status})`);
  }
  const data = (await response.json()) as StudyListResponse;
  return {
    items: Array.isArray(data.items) ? data.items : [],
    next_cursor: data.next_cursor ?? null,
  };
}

export function useStudies() {
  const { user, accessToken } = useAuth();
  return useQuery({
    queryKey: ["studies", user?.id ?? null],
    queryFn: () => fetchStudies(accessToken),
  });
}
