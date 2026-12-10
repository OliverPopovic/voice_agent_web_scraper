import { useState } from "react";
import type { FormEvent } from "react";
import { Link } from "react-router";

import { describeError } from "../api/client";
import { useCreateSource, useCurrentAgent, useSources } from "../api/hooks";
import type { SourceSummary } from "../api/types";
import { AskPanel } from "../components/AskPanel";
import { Badge } from "../components/Badge";
import { JobProgress } from "../components/JobProgress";
import { SourceActions } from "../components/SourceActions";
import { useSystemStatus } from "../components/StatusChip";
import { formatDate, sourceStatus } from "../lib/status";

export function SourcesPage() {
  const agent = useCurrentAgent();
  const sources = useSources(agent?.id);

  return (
    <section>
      <AddSourceForm agentId={agent?.id} />
      <h2>Knowledge sources {agent ? <span className="muted small">for {agent.name}</span> : null}</h2>
      {sources.isError && <p className="error">{describeError(sources.error)}</p>}
      {sources.data && sources.data.items.length === 0 && <p className="muted">No sources yet. Add a website above.</p>}
      {sources.data?.items.map((source) => <SourceRow key={source.id} source={source} />)}
      <AskPanel agentId={agent?.id} />
    </section>
  );
}

function SourceRow({ source }: { source: SourceSummary }) {
  const status = sourceStatus(source);
  const active = source.active_version;
  const job = source.latest_job;
  const hasWarnings = (active?.warnings.length ?? 0) > 0 || (job?.warnings.length ?? 0) > 0;
  return (
    <article className="card" data-testid="source-row">
      <div className="row">
        <strong>
          <Link to={`/admin/sources/${source.id}`}>{source.name}</Link>
        </strong>
        <span className="muted small">
          {source.hostname} · {source.scope === "site" ? "whole site" : "single page"}
        </span>
        <Badge tone={status.tone}>{status.label}</Badge>
        {hasWarnings && <span title="See warnings below" aria-label="warnings">⚠</span>}
        {!source.enabled && <Badge tone="muted">disabled</Badge>}
        <span className="spacer" />
        <SourceActions source={source} />
      </div>
      <div className="row small muted" style={{ marginTop: "0.35rem" }}>
        <span>
          Active version: {active ? `v${active.sequence} (${active.page_count ?? 0} pages, ${formatDate(active.published_at)})` : "none"}
        </span>
        <span>Last successful import: {formatDate(source.last_successful_import_at)}</span>
      </div>
      {status.detail && <p className="small muted">{status.detail}</p>}
      {job && <JobProgress job={job} />}
    </article>
  );
}

function AddSourceForm({ agentId }: { agentId: string | undefined }) {
  const status = useSystemStatus();
  const create = useCreateSource(agentId);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [scope, setScope] = useState<"site" | "page">("site");
  const [excluded, setExcluded] = useState("");
  const [maxPages, setMaxPages] = useState(30);
  const [stayUnderPath, setStayUnderPath] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  const hardLimit = status.data?.crawl.max_pages_hard_limit ?? 250;
  const allowedHosts = status.data?.crawl.allowed_hosts ?? [];
  const anyPublicHost = status.data?.crawl.allow_any_public_host ?? false;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setMessage(null);
    create.mutate(
      {
        name,
        url,
        scope,
        excluded_paths: excluded.split(/\r?\n/).map((line) => line.trim()).filter(Boolean),
        max_pages: scope === "page" ? 1 : maxPages,
        stay_under_start_path: scope === "site" && stayUnderPath,
      },
      {
        onSuccess: (result) => {
          setMessage(result.existing ? "This website is already a source (shown below)." : "Import started. Progress is shown below.");
          if (!result.existing) {
            setName("");
            setUrl("");
            setExcluded("");
            setStayUnderPath(false);
          }
        },
      },
    );
  };

  return (
    <div className="card">
      <h1>Add Knowledge Sources</h1>
      {anyPublicHost ? (
        <p className="small muted">
          Any public website can be imported. Only that website's own host is crawled; robots.txt rules, the page
          limit and rate limits are respected, and private or internal network addresses are always blocked.
        </p>
      ) : (
        <p className="small muted">
          Only approved public websites can be imported. Approved hosts:{" "}
          {allowedHosts.length ? allowedHosts.join(", ") : "none configured (set CRAWL_ALLOWED_HOSTS on the server)"}.
        </p>
      )}
      <form className="stack" onSubmit={submit} aria-label="Add knowledge source">
        <div className="grid-2">
          <label>
            Source name
            <input type="text" value={name} onChange={(e) => setName(e.target.value)} required maxLength={200} placeholder="Clinic website" />
          </label>
          <label>
            Website URL
            <input type="url" value={url} onChange={(e) => setUrl(e.target.value)} required placeholder="http://clinic.fixture.test/" />
          </label>
        </div>
        <fieldset>
          <legend className="small">Scope</legend>
          <label>
            <input type="radio" name="scope" checked={scope === "site"} onChange={() => setScope("site")} /> Whole website (this host only)
          </label>
          <label>
            <input type="radio" name="scope" checked={scope === "page"} onChange={() => setScope("page")} /> Single page
          </label>
          <label>
            <input
              type="checkbox"
              checked={scope === "site" && stayUnderPath}
              disabled={scope === "page"}
              onChange={(e) => setStayUnderPath(e.target.checked)}
            />{" "}
            Stay under the starting path{" "}
            <span className="hint">Only follow links below the URL's path, e.g. https://split.hr/kalendar covers /kalendar/…</span>
          </label>
        </fieldset>
        <div className="grid-2">
          <label>
            Excluded path prefixes <span className="hint">One per line, e.g. /blog</span>
            <textarea rows={3} value={excluded} onChange={(e) => setExcluded(e.target.value)} disabled={scope === "page"} />
          </label>
          <label>
            Maximum pages to read <span className="hint">Bounds the crawl (hard limit {hardLimit}). Not a text-splitting setting.</span>
            <input
              type="number"
              min={1}
              max={hardLimit}
              value={scope === "page" ? 1 : maxPages}
              disabled={scope === "page"}
              onChange={(e) => setMaxPages(Math.max(1, Math.min(hardLimit, Number(e.target.value) || 1)))}
            />
          </label>
        </div>
        <div className="row">
          <button type="submit" className="primary" disabled={!agentId || create.isPending}>
            {create.isPending ? "Adding…" : "Add source"}
          </button>
          {message && <span className="small">{message}</span>}
          {create.isError && <span className="error small">{describeError(create.error)}</span>}
        </div>
      </form>
    </div>
  );
}
