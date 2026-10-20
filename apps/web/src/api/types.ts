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
