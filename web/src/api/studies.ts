import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "../auth/AuthContext";
import { createApiClient } from "./client";
import type { components } from "./schema";

export type Study = components["schemas"]["Study"];
export type StudyCreate = components["schemas"]["StudyCreate"];
export type StudyList = components["schemas"]["StudyList"];
export type ErrorResponse = components["schemas"]["ErrorResponse"];

const ACTIVE_POLL_INTERVAL_MS = 5000;

function extractErrorMessage(error: unknown, fallback: string): string {
  if (error && typeof error === "object" && "error" in error) {
    const inner = (error as ErrorResponse).error;
    if (inner && typeof inner.message === "string" && inner.message) {
      return inner.message;
    }
  }
  return fallback;
}

export async function fetchStudies(
  accessToken: string | null,
  cursor?: string | null,
): Promise<StudyList> {
  const client = createApiClient(accessToken);
  const { data, error, response } = await client.GET("/v1/studies", {
    params: {
      query: {
        limit: 50,
        cursor: cursor ?? undefined,
      },
    },
  });
  if (error || !data) {
    throw new Error(
      extractErrorMessage(error, `Failed to load studies (HTTP ${response.status})`),
    );
  }
  return data;
}

export async function fetchStudy(accessToken: string | null, studyId: string): Promise<Study> {
  const client = createApiClient(accessToken);
  const { data, error, response } = await client.GET("/v1/studies/{study_id}", {
    params: {
      path: { study_id: studyId },
    },
  });
  if (error || !data) {
    throw new Error(
      extractErrorMessage(error, `Failed to load study (HTTP ${response.status})`),
    );
  }
  return data;
}

export async function createStudy(
  accessToken: string | null,
  payload: StudyCreate,
): Promise<Study> {
  const client = createApiClient(accessToken);
  const { data, error, response } = await client.POST("/v1/studies", {
    body: payload,
  });
  if (error || !data) {
    throw new Error(
      extractErrorMessage(error, `Failed to create study (HTTP ${response.status})`),
    );
  }
  return data;
}

export function useStudies() {
  const { user, accessToken } = useAuth();
  return useQuery({
    queryKey: ["studies", user?.id ?? null],
    queryFn: () => fetchStudies(accessToken),
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      return items.some((s) => s.status === "ACTIVE") ? ACTIVE_POLL_INTERVAL_MS : false;
    },
  });
}

export function useInfiniteStudies() {
  const { user, accessToken } = useAuth();
  return useInfiniteQuery({
    queryKey: ["studies-infinite", user?.id ?? null],
    queryFn: ({ pageParam }) => fetchStudies(accessToken, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    refetchInterval: (query) => {
      const pages = query.state.data?.pages ?? [];
      const hasActive = pages.some((p) => p.items.some((s) => s.status === "ACTIVE"));
      return hasActive ? ACTIVE_POLL_INTERVAL_MS : false;
    },
  });
}

export function useStudy(studyId: string | undefined) {
  const { user, accessToken } = useAuth();
  return useQuery({
    queryKey: ["study", studyId ?? null, user?.id ?? null],
    queryFn: () => fetchStudy(accessToken, studyId ?? ""),
    enabled: Boolean(studyId),
    refetchInterval: (query) =>
      query.state.data?.status === "ACTIVE" ? ACTIVE_POLL_INTERVAL_MS : false,
  });
}

export function useCreateStudy() {
  const { accessToken } = useAuth();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: StudyCreate) => createStudy(accessToken, payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["studies"] });
      void queryClient.invalidateQueries({ queryKey: ["studies-infinite"] });
    },
  });
}
