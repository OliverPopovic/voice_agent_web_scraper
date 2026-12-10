import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import { describeError } from "../api/client";
import { usePages, useSource, useVersions } from "../api/hooks";
import { Badge } from "../components/Badge";
import { describeWarning, JobProgress } from "../components/JobProgress";
import { SourceActions } from "../components/SourceActions";
import { formatDate, outcomeTone, sourceStatus } from "../lib/status";

export function SourceDetailPage() {
  const { sourceId } = useParams();
  const navigate = useNavigate();
  const source = useSource(sourceId);
  const jobActive = !!source.data?.latest_job?.active;
  const versions = useVersions(sourceId, jobActive);
  const [versionId, setVersionId] = useState<string | undefined>(undefined);
  const pages = usePages(sourceId, versionId, jobActive);
  const [outcomeFilter, setOutcomeFilter] = useState("");

  if (source.isError) return <p className="error">{describeError(source.error)}</p>;
  if (!source.data) return <p className="muted">Loading…</p>;

  const data = source.data;
  const status = sourceStatus(data);
  const shownVersion = versions.data?.items.find((v) => v.id === (versionId ?? pages.data?.version_id));
  const rows = (pages.data?.items ?? []).filter((page) => !outcomeFilter || page.outcome === outcomeFilter);
  const outcomes = Array.from(new Set((pages.data?.items ?? []).map((page) => page.outcome))).sort();

  return (
    <section>
      <p className="small">
        <Link to="/admin/sources">← Knowledge sources</Link>
      </p>
      <div className="card">
        <div className="row">
          <h1 style={{ margin: 0 }}>{data.name}</h1>
          <Badge tone={status.tone}>{status.label}</Badge>
          <span className="spacer" />
          <SourceActions source={data} showInspect={false} onDeleted={() => navigate("/admin/sources")} />
        </div>
        <p className="small muted">
          {data.normalized_url} · {data.scope === "page" ? "single page" : data.stay_under_start_path ? "under the starting path" : "whole site"} · max {data.max_pages} pages
          {data.excluded_paths.length ? ` · excluded: ${data.excluded_paths.join(", ")}` : ""}
        </p>
        {data.active_version ? (
          <p className="small">
            Serving version {data.active_version.sequence} (published {formatDate(data.active_version.published_at)},{" "}
            {data.active_version.page_count ?? 0} pages, profile <code>{data.active_version.index_profile}</code>)
          </p>
        ) : (
          <p className="small warning">No active version — this source is not used for answers yet.</p>
        )}
        {status.detail && <p className="small muted">{status.detail}</p>}
        {data.latest_job && <JobProgress job={data.latest_job} />}
      </div>

      <h2>Versions</h2>
      <div className="table-wrap">
        <table className="data">
          <thead>
            <tr>
              <th>Version</th>
              <th>Status</th>
              <th>Profile</th>
              <th>Created</th>
              <th>Published</th>
              <th>Warnings</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {(versions.data?.items ?? []).map((version) => (
              <tr key={version.id}>
                <td>
                  v{version.sequence} {version.active && <Badge tone="ok">active</Badge>}
                </td>
                <td>{version.status}</td>
                <td>
                  <code className="small">{version.index_profile}</code>
                  {!version.compatible && <span className="warning small"> (not current mode)</span>}
                </td>
                <td>{formatDate(version.created_at)}</td>
                <td>{formatDate(version.published_at)}</td>
                <td className="small">{version.warnings.map(describeWarning).join("; ") || "—"}</td>
                <td>
                  <button type="button" className="link" onClick={() => setVersionId(version.id)}>
                    View pages
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h2>
        Pages {shownVersion ? <span className="muted small">of version {shownVersion.sequence} ({shownVersion.status})</span> : null}
      </h2>
      <div className="row small">
        <label style={{ display: "flex", gap: "0.4rem", alignItems: "center", fontWeight: 400 }}>
          Outcome
          <select value={outcomeFilter} onChange={(e) => setOutcomeFilter(e.target.value)} style={{ width: "auto" }}>
            <option value="">all ({pages.data?.items.length ?? 0})</option>
            {outcomes.map((outcome) => (
              <option key={outcome} value={outcome}>
                {outcome}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div className="table-wrap" style={{ marginTop: "0.5rem" }}>
        <table className="data" data-testid="pages-table">
          <thead>
            <tr>
              <th>Page</th>
              <th>Outcome</th>
              <th>Error</th>
              <th>HTTP</th>
              <th>Fetched</th>
              <th>Passages</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((page) => (
              <tr key={page.id}>
                <td>
                  {page.outcome === "imported" ? (
                    <Link to={`/admin/pages/${page.id}`}>{page.title || page.canonical_url}</Link>
                  ) : (
                    <span>{page.title || page.canonical_url}</span>
                  )}
                  <div className="small muted">{page.canonical_url}</div>
                  {page.final_url && page.final_url !== page.original_url && (
                    <div className="small muted">
                      requested {page.original_url} → {page.final_url}
                    </div>
                  )}
                  {page.preview && page.outcome === "imported" && <div className="small muted">{page.preview}</div>}
                </td>
                <td>
                  <Badge tone={outcomeTone(page.outcome)}>{page.outcome}</Badge>
                </td>
                <td className="small">
                  {page.error_code ?? "—"}
                  {page.error_detail && <div className="muted">{page.error_detail}</div>}
                </td>
                <td>{page.http_status ?? "—"}</td>
                <td className="small">{formatDate(page.fetched_at)}</td>
                <td>{page.chunk_count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
