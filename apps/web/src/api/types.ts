export type AiMode = "mock" | "openai";

export interface SystemStatus {
  mode: AiMode;
  mode_label: string;
  chat_model: string;
  embedding_model: string;
  embedding_dimensions: number;
  key_configured: boolean;
  index_profile: string | null;
  index_profile_error: string | null;
  configuration_error?: string;
  database: { ready: boolean };
  worker: { ready: boolean; last_seen_at: string | null };
  sources: { total: number; compatible: number; incompatible: number; without_active_version: number } | null;
  crawl: {
    allowed_hosts: string[];
    allow_any_public_host: boolean;
    max_pages_default: number;
    max_pages_hard_limit: number;
    max_depth: number;
    concurrency: number;
  };
  fixture_exception_active: boolean;
  live_tests_enabled: boolean;
}

export interface Agent {
  id: string;
  name: string;
  created_at: string;
}

export interface Paginated<T> {
  items: T[];
  total: number;
  limit?: number;
  offset?: number;
}

export interface Counters {
  discovered: number;
  attempted: number;
  imported: number;
  failed: number;
  skipped: number;
  truncated: number;
}

export interface Warning {
  code: string;
  count?: number;
  reason?: string;
  urls?: string[];
  pages?: { url: string; reason: string }[];
}

export type JobStage =
  | "queued"
  | "discovering"
  | "fetching"
  | "chunking"
  | "indexing"
  | "publishing"
  | "succeeded"
  | "succeeded_with_warnings"
  | "failed"
  | "cancelled";

export interface Job {
  id: string;
  source_id: string;
  kind: "initial" | "refresh" | "retry";
  stage: JobStage;
  active: boolean;
  counters: Counters;
  warnings: Warning[];
  attempts: number;
  max_attempts: number;
  target_version_id: string | null;
  cancel_requested: boolean;
  error: { code: string | null; message: string | null } | null;
  created_at: string | null;
  started_at: string | null;
  heartbeat_at: string | null;
  completed_at: string | null;
}

export interface Version {
  id: string;
  sequence: number;
  status: "staging" | "published" | "abandoned";
  index_profile: string | null;
  compatible: boolean;
  created_at: string | null;
  published_at: string | null;
  coverage: Record<string, unknown>;
  warnings: Warning[];
  active?: boolean;
  page_count?: number;
}

export interface SourceSummary {
  id: string;
  agent_id: string;
  name: string;
  input_url: string;
  normalized_url: string;
  hostname: string;
  scope: "page" | "site";
  excluded_paths: string[];
  max_pages: number;
  stay_under_start_path: boolean;
  enabled: boolean;
  deleted: boolean;
  created_at: string | null;
  last_successful_import_at: string | null;
  active_version: Version | null;
  latest_job: Job | null;
}

export interface CreateSourceResponse {
  source_id: string;
  job_id: string | null;
  existing: boolean;
}

export interface PageSummary {
  id: string;
  version_id: string;
  canonical_url: string;
  original_url: string;
  final_url: string | null;
  title: string | null;
  depth: number;
  outcome: string;
  error_code: string | null;
  error_detail: string | null;
  http_status: number | null;
  fetched_at: string | null;
  chunk_count: number;
  flags: string[];
  preview: string;
}

export interface PageList extends Paginated<PageSummary> {
  version_id: string | null;
}

export interface ParentSection {
  id: string;
  ordinal: number;
  heading_path: string[];
  token_count: number;
  text: string;
}

export interface ChunkDetail {
  id: string;
  parent_section_id: string;
  parent_ordinal: number | null;
  ordinal: number;
  prefix: string;
  raw_text: string;
  contextualized_text: string;
  token_count: number;
  content_hash: string;
  flags: string[];
}

export interface PageChunks {
  page: PageSummary & { source_id: string | null; markdown: string | null; headings: { level: number; text: string }[]; content_hash: string | null };
  parents: ParentSection[];
  chunks: ChunkDetail[];
}
