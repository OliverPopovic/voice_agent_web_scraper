import type { Job, Warning } from "../api/types";
import { counterParts, formatDate, stageText } from "../lib/status";

const WARNING_TEXT: Record<string, (w: Warning) => string> = {
  PAGES_FAILED: (w) => `${w.count} page(s) could not be imported`,
  TRUNCATED: (w) => `${w.count} page(s) not read: ${w.reason === "PAGE_LIMIT" ? "page limit reached" : w.reason === "DEPTH_LIMIT" ? "link depth limit" : w.reason === "DEADLINE" ? "job time limit" : w.reason}`,
  TEXT_TRUNCATED: (w) => `${w.count} page(s) longer than the text limit were cut`,
  BLOCKED_DESTINATIONS: (w) => `${w.count} link(s) led outside the approved host and were not followed`,
  PAGES_RETIRED: (w) => `${w.count} page(s) no longer exist (404/410) and were removed`,
  COVERAGE_UNRECONCILED: (w) => `${w.count} previously indexed page(s) could not be rechecked — adjust scope or retry`,
};

export function describeWarning(warning: Warning): string {
  const describe = WARNING_TEXT[warning.code];
  return describe ? describe(warning) : warning.code;
}

// Shows real progress: stage and counters. No percentage — the total is unknown while discovery runs.
export function JobProgress({ job }: { job: Job }) {
  const truncated = job.counters.truncated;
  return (
    <div className="job-progress">
      <div className="row small">
        <strong>{job.kind === "initial" ? "Import" : job.kind === "refresh" ? "Refresh" : "Retry"}</strong>
        <span>{job.active ? stageText(job.stage) : job.stage.replaceAll("_", " ")}</span>
        <span className="muted">attempt {job.attempts}/{job.max_attempts}</span>
        <span className="muted">started {formatDate(job.started_at ?? job.created_at)}</span>
        {job.completed_at && <span className="muted">finished {formatDate(job.completed_at)}</span>}
      </div>
      <div className="counters" aria-label="Import counters">
        {counterParts(job.counters).map((part) => (
          <span key={part.label}>
            <strong>{part.value}</strong> {part.label}
          </span>
        ))}
        {truncated > 0 && (
          <span className="warning" title="Pages not read because of the page/depth/time limits (not fetch errors)">
            <strong>{truncated}</strong> not read (limits)
          </span>
        )}
      </div>
      {job.error && (
        <p className="error small">
          {job.error.code}: {job.error.message}
        </p>
      )}
      {job.warnings.length > 0 && (
        <ul className="small warning">
          {job.warnings.map((warning, index) => (
            <li key={`${warning.code}-${index}`}>{describeWarning(warning)}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
