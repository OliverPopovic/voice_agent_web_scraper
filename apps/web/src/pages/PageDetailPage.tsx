import { Link, useParams } from "react-router";

import { describeError } from "../api/client";
import { usePageChunks } from "../api/hooks";
import { Badge } from "../components/Badge";
import { SafeMarkdown } from "../components/SafeMarkdown";
import { formatDate, outcomeTone } from "../lib/status";

export function PageDetailPage() {
  const { pageId } = useParams();
  const query = usePageChunks(pageId);
  if (query.isError) return <p className="error">{describeError(query.error)}</p>;
  if (!query.data) return <p className="muted">Loading…</p>;

  const { page, parents, chunks } = query.data;
  const parentById = new Map(parents.map((parent) => [parent.id, parent]));

  return (
    <section>
      <p className="small">
        {page.source_id ? <Link to={`/admin/sources/${page.source_id}`}>← Source</Link> : <Link to="/admin/sources">← Sources</Link>}
      </p>
      <div className="card">
        <div className="row">
          <h1 style={{ margin: 0 }}>{page.title || page.canonical_url}</h1>
          <Badge tone={outcomeTone(page.outcome)}>{page.outcome}</Badge>
        </div>
        <p className="small muted">
          {page.canonical_url}
          {page.final_url && page.final_url !== page.original_url ? ` (requested ${page.original_url})` : ""} · fetched{" "}
          {formatDate(page.fetched_at)} · HTTP {page.http_status ?? "—"} · {chunks.length} passages
        </p>
      </div>

      <div className="grid-2">
        <div>
          <h2>Extracted text</h2>
          <p className="small muted">Sanitized Markdown rendering of the stored text. Scraped HTML is never rendered.</p>
          <SafeMarkdown>{page.markdown ?? ""}</SafeMarkdown>
        </div>
        <div>
          <h2>Passages</h2>
          {chunks.length === 0 && <p className="muted">No passages for this page.</p>}
          {chunks.map((chunk) => {
            const parent = parentById.get(chunk.parent_section_id);
            return (
              <div key={chunk.id} className="card" data-testid="chunk">
                <div className="row small">
                  <strong>
                    Section {chunk.parent_ordinal ?? "?"} · passage {chunk.ordinal}
                  </strong>
                  <span className="muted">{chunk.token_count} tokens (incl. prefix)</span>
                  {chunk.flags.map((flag) => (
                    <Badge key={flag} tone="warn">
                      {flag}
                    </Badge>
                  ))}
                </div>
                <div className="small muted">Heading path: {parent?.heading_path.join(" > ") || "—"}</div>
                <div className="small">Source text</div>
                <pre>{chunk.raw_text}</pre>
                <div className="small">Embedding text (with prefix)</div>
                <pre>{chunk.contextualized_text}</pre>
                {parent && (
                  <details className="small">
                    <summary>Parent section ({parent.token_count} tokens)</summary>
                    <pre>{parent.text}</pre>
                  </details>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </section>
  );
}
