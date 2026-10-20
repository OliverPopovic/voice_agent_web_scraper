import type { Counters, Job, SourceSummary } from "../api/types";

export type Tone = "ok" | "warn" | "error" | "info" | "muted";

export interface StatusLabel {
  label: string;
  tone: Tone;
  detail?: string;
}

const STAGE_TEXT: Record<string, string> = {
  queued: "queued",
  discovering: "discovering pages",
  fetching: "reading pages",
  chunking: "preparing passages",
  indexing: "indexing",
  publishing: "publishing",
};

export function stageText(stage: string): string {
  return STAGE_TEXT[stage] ?? stage;
}

/**
 * The status shown for a source. Never says "Ready" just because a page loaded: Ready requires an
 * active published version, and partial results show "Ready with warnings". A source can serve an
 * older version while its latest refresh failed — both facts are shown.
 */
export function sourceStatus(source: SourceSummary): StatusLabel {
  const job: Job | null = source.latest_job;
  const active = source.active_version;

  if (job?.active) {
    const verb = active ? "Refreshing" : "Importing";
    const serving = active ? ` · serving version ${active.sequence}` : "";
    return { label: `${verb} — ${stageText(job.stage)}`, tone: "info", detail: serving ? serving.slice(3) : undefined };
  }
  if (!active) {
    if (job?.stage === "failed") return { label: "Failed", tone: "error", detail: job.error?.message ?? undefined };
    if (job?.stage === "cancelled") return { label: "Cancelled", tone: "muted" };
    return { label: "No knowledge yet", tone: "muted" };
  }
  if (!source.enabled) return { label: "Disabled", tone: "muted", detail: `Version ${active.sequence} kept; not used for answers` };
  if (!active.compatible) {
    return { label: "Needs rebuild for current mode", tone: "warn", detail: `Built for ${active.index_profile ?? "unknown profile"}; refresh to rebuild` };
  }
  if (job && (job.stage === "failed" || job.stage === "cancelled") && job.kind !== "initial") {
    return {
      label: `Serving version ${active.sequence}; latest refresh ${job.stage === "failed" ? "failed" : "was cancelled"}`,
      tone: "warn",
      detail: job.error?.message ?? undefined,
    };
  }
  if ((active.warnings ?? []).length > 0) return { label: "Ready with warnings", tone: "warn" };
  return { label: "Ready", tone: "ok" };
}

export function canRetry(source: SourceSummary): boolean {
  const job = source.latest_job;
  return !!job && (job.stage === "failed" || job.stage === "cancelled");
}

export function isBusy(source: SourceSummary): boolean {
  return !!source.latest_job?.active;
}

export function counterParts(counters: Counters): { label: string; value: number }[] {
  return [
    { label: "discovered", value: counters.discovered },
    { label: "attempted", value: counters.attempted },
    { label: "imported", value: counters.imported },
    { label: "failed", value: counters.failed },
    { label: "skipped", value: counters.skipped },
  ];
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

export function outcomeTone(outcome: string): Tone {
  if (outcome === "imported") return "ok";
  if (outcome === "truncated" || outcome === "skipped") return "muted";
  if (outcome === "blocked") return "warn";
  return "error";
}
