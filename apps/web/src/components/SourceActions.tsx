import { Link } from "react-router";

import { useSourceAction } from "../api/hooks";
import { describeError } from "../api/client";
import type { SourceSummary } from "../api/types";
import { canRetry, isBusy } from "../lib/status";

export function SourceActions({ source, showInspect = true, onDeleted }: { source: SourceSummary; showInspect?: boolean; onDeleted?: () => void }) {
  const action = useSourceAction();
  const busy = isBusy(source) || action.isPending;

  const run = (kind: "refresh" | "retry" | "delete" | "enable" | "disable") => {
    if (kind === "delete") {
      const ok = window.confirm(
        `Delete "${source.name}"? It stops being used for answers immediately. Earlier chat answers keep their citations as history.`,
      );
      if (!ok) return;
    }
    action.mutate({ sourceId: source.id, kind }, { onSuccess: () => kind === "delete" && onDeleted?.() });
  };

  return (
    <div className="row">
      {showInspect && <Link to={`/admin/sources/${source.id}`}>Inspect</Link>}
      <button type="button" onClick={() => run(source.enabled ? "disable" : "enable")} disabled={action.isPending}>
        {source.enabled ? "Disable" : "Enable"}
      </button>
      <button type="button" onClick={() => run("refresh")} disabled={busy} title="Re-read the website and build a new version">
        {source.active_version && !source.active_version.compatible ? "Rebuild" : "Refresh"}
      </button>
      {canRetry(source) && (
        <button type="button" onClick={() => run("retry")} disabled={busy}>
          Retry import
        </button>
      )}
      <button type="button" className="danger" onClick={() => run("delete")} disabled={action.isPending}>
        Delete
      </button>
      {action.isError && <span className="error small">{describeError(action.error)}</span>}
    </div>
  );
}
