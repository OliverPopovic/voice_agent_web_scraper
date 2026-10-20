import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";

import { apiRequest, describeError } from "../api/client";
import { formatDate } from "../lib/status";

interface TraceEvidence {
  label: string;
  chunk_ids: string[];
  parent_section_id: string;
  expanded: boolean;
  tokens: number;
  page_title: string;
  url: string;
  version_id: string;
  version_sequence: number;
  score: number;
  text: string;
}

interface Trace {
  message_id: string;
  created_at: string | null;
  mode: string;
  outcome: string;
  strategy: string | null;
  query: string;
  search_query: string;
  profile_key: string;
  snapshot: { source_id: string; source_name: string; version_id: string; sequence: number; published_at: string | null }[];
  lexical_candidates: { chunk_id: string; rank: number; score: number }[];
  vector_candidates: { chunk_id: string; rank: number; distance: number }[];
  fused: { chunk_id: string; rrf: number; lexical_rank: number | null; vector_rank: number | null }[];
  evidence: TraceEvidence[];
  timings: Record<string, number | string | boolean>;
  model_id: string | null;
  provider_request_ids: string[];
  usage: Record<string, unknown>;
  response: unknown;
  note: string;
}

export function TraceDetailPage() {
  const { messageId } = useParams();
  const trace = useQuery({
    queryKey: ["trace", messageId],
    queryFn: () => apiRequest<Trace>(`/admin/messages/${messageId}/trace`),
    enabled: !!messageId,
  });
  if (trace.isError) return <p className="error">{describeError(trace.error)}</p>;
  if (!trace.data) return <p className="muted">Loading…</p>;
  const t = trace.data;

  return (
    <section>
      <p className="small">
        <Link to="/admin/traces">← Conversations &amp; traces</Link>
      </p>
      <div className="card">
        <h1 style={{ marginTop: 0 }}>Retrieval trace</h1>
        <div className="grid-2 small">
          <div>
            <div>
              <strong>Question:</strong> {t.query}
            </div>
            <div>
              <strong>Search query:</strong> {t.search_query}
              {t.search_query !== t.query && <span className="muted"> (rewritten for retrieval)</span>}
            </div>
            <div>
              <strong>Outcome:</strong> {t.outcome} {t.strategy ? `(${t.strategy})` : ""}
            </div>
            <div>
              <strong>Mode / profile:</strong> {t.mode} · <code>{t.profile_key}</code>
            </div>
          </div>
          <div>
            <div>
              <strong>Model:</strong> {t.model_id ?? "—"}
            </div>
            <div>
              <strong>Provider request IDs:</strong> {t.provider_request_ids.length ? t.provider_request_ids.join(", ") : "—"}
            </div>
            <div>
              <strong>Timings:</strong>{" "}
              {Object.entries(t.timings)
                .map(([key, value]) => `${key}=${String(value)}`)
                .join(" · ")}
            </div>
            <div>
              <strong>Usage:</strong> {JSON.stringify(t.usage)}
            </div>
            <div className="muted">{formatDate(t.created_at)}</div>
          </div>
        </div>
        <p className="small muted">{t.note}</p>
      </div>

      <h2>Knowledge snapshot</h2>
      <ul className="small">
        {t.snapshot.map((entry) => (
          <li key={entry.version_id}>
            {entry.source_name}: version {entry.sequence} (published {formatDate(entry.published_at)})
          </li>
        ))}
      </ul>

      <h2>Evidence shown to the {t.mode === "mock" ? "offline responder" : "model"}</h2>
      {t.evidence.map((item) => (
        <div key={item.label} className="card">
          <div className="row small">
            <strong>{item.label}</strong>
            <span>{item.page_title}</span>
            <span className="muted">{item.url}</span>
            <span className="muted">
              v{item.version_sequence} · {item.tokens} tokens · {item.expanded ? "expanded to parent section" : "child passages"} · score{" "}
              {item.score}
            </span>
          </div>
          <pre>{item.text}</pre>
          <div className="small muted">chunks: {item.chunk_ids.join(", ")}</div>
        </div>
      ))}
      {t.evidence.length === 0 && <p className="muted">No evidence was retrieved.</p>}

      <h2>Candidates</h2>
      <div className="table-wrap">
        <table className="data small">
          <thead>
            <tr>
              <th>Chunk</th>
              <th>RRF</th>
              <th>Lexical rank</th>
              <th>Vector rank</th>
            </tr>
          </thead>
          <tbody>
            {t.fused.map((row) => (
              <tr key={row.chunk_id}>
                <td>
                  <code>{row.chunk_id}</code>
                </td>
                <td>{row.rrf}</td>
                <td>{row.lexical_rank ?? "—"}</td>
                <td>{row.vector_rank ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
