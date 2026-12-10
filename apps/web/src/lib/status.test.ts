import { describe, expect, it } from "vitest";

import type { Job, SourceSummary, Version } from "../api/types";
import { canRetry, sourceStatus } from "./status";

const counters = { discovered: 3, attempted: 2, imported: 1, failed: 1, skipped: 0, truncated: 0 };

function job(overrides: Partial<Job> = {}): Job {
  return {
    id: "j1",
    source_id: "s1",
    kind: "initial",
    stage: "succeeded",
    active: false,
    counters,
    warnings: [],
    attempts: 1,
    max_attempts: 3,
    target_version_id: "v1",
    cancel_requested: false,
    error: null,
    created_at: null,
    started_at: null,
    heartbeat_at: null,
    completed_at: null,
    ...overrides,
  };
}

function version(overrides: Partial<Version> = {}): Version {
  return {
    id: "v1",
    sequence: 1,
    status: "published",
    index_profile: "mock:lexical:cl100k_base:chunker-v1",
    compatible: true,
    created_at: null,
    published_at: "2026-10-20T10:00:00Z",
    coverage: {},
    warnings: [],
    ...overrides,
  };
}

function source(overrides: Partial<SourceSummary> = {}): SourceSummary {
  return {
    id: "s1",
    agent_id: "a1",
    name: "Clinic",
    input_url: "http://clinic.fixture.test/",
    normalized_url: "http://clinic.fixture.test/",
    hostname: "clinic.fixture.test",
    scope: "site",
    excluded_paths: [],
    max_pages: 30,
    stay_under_start_path: false,
    enabled: true,
    deleted: false,
    created_at: null,
    last_successful_import_at: null,
    active_version: null,
    latest_job: null,
    ...overrides,
  };
}

describe("sourceStatus", () => {
  it("shows the running stage and never 'Ready' while the first import runs", () => {
    const status = sourceStatus(source({ latest_job: job({ stage: "fetching", active: true }) }));
    expect(status.label).toBe("Importing — reading pages");
    expect(status.label).not.toContain("Ready");
  });

  it("is Ready only with an active published version and no warnings", () => {
    expect(sourceStatus(source({ active_version: version(), latest_job: job() })).label).toBe("Ready");
  });

  it("says 'Ready with warnings' when the published version has non-fatal problems", () => {
    const status = sourceStatus(
      source({ active_version: version({ warnings: [{ code: "PAGES_FAILED", count: 2 }] }), latest_job: job() }),
    );
    expect(status.label).toBe("Ready with warnings");
    expect(status.tone).toBe("warn");
  });

  it("shows both the served version and the failed refresh", () => {
    const status = sourceStatus(
      source({
        active_version: version({ sequence: 2 }),
        latest_job: job({ kind: "refresh", stage: "failed", error: { code: "REFRESH_INCOMPLETE", message: "1 page" } }),
      }),
    );
    expect(status.label).toBe("Serving version 2; latest refresh failed");
  });

  it("reports a failed first import as Failed", () => {
    const status = sourceStatus(source({ latest_job: job({ stage: "failed", error: { code: "SEED_FAILED", message: "x" } }) }));
    expect(status.label).toBe("Failed");
    expect(status.tone).toBe("error");
  });

  it("flags versions built for another index profile", () => {
    const status = sourceStatus(source({ active_version: version({ compatible: false }), latest_job: job() }));
    expect(status.label).toBe("Needs rebuild for current mode");
  });

  it("shows disabled sources as disabled", () => {
    expect(sourceStatus(source({ enabled: false, active_version: version(), latest_job: job() })).label).toBe("Disabled");
  });

  it("allows retry only after failed or cancelled jobs", () => {
    expect(canRetry(source({ latest_job: job({ stage: "failed" }) }))).toBe(true);
    expect(canRetry(source({ latest_job: job({ stage: "cancelled" }) }))).toBe(true);
    expect(canRetry(source({ latest_job: job({ stage: "succeeded" }) }))).toBe(false);
    expect(canRetry(source({ latest_job: job({ stage: "fetching", active: true }) }))).toBe(false);
  });
});
