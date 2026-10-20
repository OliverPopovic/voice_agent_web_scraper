import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";

import { apiRequest, describeError } from "../api/client";
import { useCurrentAgent } from "../api/hooks";
import { Badge } from "../components/Badge";
import { formatDate } from "../lib/status";
import type { Tone } from "../lib/status";

interface RecentMessage {
  message_id: string;
  conversation_id: string;
  created_at: string | null;
  status: string;
  outcome: string;
  question: string | null;
  answer_status: string | null;
  error_code: string | null;
  duration_ms: number | null;
  has_trace: boolean;
}

function outcomeTone(outcome: string): Tone {
  if (outcome === "answered") return "ok";
  if (outcome === "insufficient_evidence" || outcome === "needs_clarification") return "info";
  return "error";
}

export function TracesPage() {
  const agent = useCurrentAgent();
  const messages = useQuery({
    queryKey: ["recent-messages", agent?.id],
    queryFn: () => apiRequest<{ items: RecentMessage[] }>(`/admin/agents/${agent?.id}/messages?limit=100`),
    enabled: !!agent,
    refetchInterval: 5000,
  });

  return (
    <section>
      <h1>Conversations &amp; traces</h1>
      <p className="small muted">
        Admin-only debug view: retrieved passages, versions used and timings for each reply. Customers never see this.
      </p>
      {messages.isError && <p className="error">{describeError(messages.error)}</p>}
      <div className="table-wrap">
        <table className="data">
          <thead>
            <tr>
              <th>Time</th>
              <th>Question</th>
              <th>Outcome</th>
              <th>Duration</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {(messages.data?.items ?? []).map((item) => (
              <tr key={item.message_id}>
                <td className="small">{formatDate(item.created_at)}</td>
                <td>{item.question ?? <span className="muted">—</span>}</td>
                <td>
                  <Badge tone={outcomeTone(item.outcome)}>{item.outcome}</Badge>
                </td>
                <td className="small">{item.duration_ms != null ? `${item.duration_ms} ms` : "—"}</td>
                <td>{item.has_trace && <Link to={`/admin/traces/${item.message_id}`}>Trace</Link>}</td>
              </tr>
            ))}
            {messages.data?.items.length === 0 && (
              <tr>
                <td colSpan={5} className="muted">
                  No replies yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
