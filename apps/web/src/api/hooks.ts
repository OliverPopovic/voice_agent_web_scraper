import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { apiRequest } from "./client";
import type { Agent, CreateSourceResponse, PageChunks, PageList, Paginated, SourceSummary, Version } from "./types";

const ACTIVE_POLL_MS = 2000;

export function useAgents() {
  return useQuery({ queryKey: ["agents"], queryFn: () => apiRequest<Paginated<Agent>>("/agents") });
}

/** The local demo has one seeded agent; admin pages act on the first one. */
export function useCurrentAgent(): Agent | undefined {
  return useAgents().data?.items[0];
}

export function useSources(agentId: string | undefined) {
  return useQuery({
    queryKey: ["sources", agentId],
    queryFn: () => apiRequest<Paginated<SourceSummary>>(`/agents/${agentId}/sources?limit=200`),
    enabled: !!agentId,
    refetchInterval: (query) =>
      query.state.data?.items.some((source) => source.latest_job?.active) ? ACTIVE_POLL_MS : false,
  });
}

export function useSource(sourceId: string | undefined) {
  return useQuery({
    queryKey: ["source", sourceId],
    queryFn: () => apiRequest<SourceSummary>(`/sources/${sourceId}`),
    enabled: !!sourceId,
    refetchInterval: (query) => (query.state.data?.latest_job?.active ? ACTIVE_POLL_MS : false),
  });
}

export function useVersions(sourceId: string | undefined, polling: boolean) {
  return useQuery({
    queryKey: ["versions", sourceId],
    queryFn: () => apiRequest<Paginated<Version>>(`/sources/${sourceId}/versions`),
    enabled: !!sourceId,
    refetchInterval: polling ? ACTIVE_POLL_MS : false,
  });
}

export function usePages(sourceId: string | undefined, versionId: string | undefined, polling: boolean) {
  const query = versionId ? `?version_id=${versionId}&limit=500` : "?limit=500";
  return useQuery({
    queryKey: ["pages", sourceId, versionId ?? "default"],
    queryFn: () => apiRequest<PageList>(`/sources/${sourceId}/pages${query}`),
    enabled: !!sourceId,
    refetchInterval: polling ? ACTIVE_POLL_MS : false,
  });
}

export function usePageChunks(pageId: string | undefined) {
  return useQuery({
    queryKey: ["page-chunks", pageId],
    queryFn: () => apiRequest<PageChunks>(`/pages/${pageId}/chunks`),
    enabled: !!pageId,
  });
}

export interface NewSource {
  name: string;
  url: string;
  scope: "page" | "site";
  excluded_paths: string[];
  max_pages: number;
  stay_under_start_path: boolean;
}

function useInvalidateSources() {
  const client = useQueryClient();
  return () => {
    void client.invalidateQueries({ queryKey: ["sources"] });
    void client.invalidateQueries({ queryKey: ["source"] });
    void client.invalidateQueries({ queryKey: ["versions"] });
    void client.invalidateQueries({ queryKey: ["pages"] });
    void client.invalidateQueries({ queryKey: ["system-status"] });
  };
}

export function useCreateSource(agentId: string | undefined) {
  const invalidate = useInvalidateSources();
  return useMutation({
    mutationFn: (body: NewSource) =>
      apiRequest<CreateSourceResponse>(`/agents/${agentId}/sources`, { method: "POST", body }),
    onSuccess: invalidate,
  });
}

export function useSourceAction() {
  const invalidate = useInvalidateSources();
  return useMutation({
    mutationFn: async (action: { sourceId: string; kind: "refresh" | "retry" | "delete" | "enable" | "disable" }) => {
      const { sourceId, kind } = action;
      if (kind === "delete") return apiRequest<void>(`/sources/${sourceId}`, { method: "DELETE" });
      if (kind === "enable" || kind === "disable") {
        return apiRequest<SourceSummary>(`/sources/${sourceId}`, { method: "PATCH", body: { enabled: kind === "enable" } });
      }
      return apiRequest<{ job_id: string }>(`/sources/${sourceId}/${kind}`, { method: "POST" });
    },
    onSettled: invalidate,
  });
}
