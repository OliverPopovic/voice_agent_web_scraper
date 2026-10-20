import type { ReactNode } from "react";

import type { AnswerPayload, ApiErrorInfo, Citation } from "../api/chatTypes";
import { safeUrl } from "./SafeMarkdown";

const MARKER_RE = /\[(S\d{1,3})\]/g;

/** Plain-text answer (never HTML); [S1] markers become small references to the citations below. */
export function AnswerText({ text, messageId }: { text: string; messageId: string }) {
  const parts: ReactNode[] = [];
  let last = 0;
  for (const match of text.matchAll(MARKER_RE)) {
    const index = match.index ?? 0;
    if (index > last) parts.push(text.slice(last, index));
    parts.push(
      <a key={`${messageId}-${index}`} className="marker" href={`#cite-${messageId}-${match[1]}`}>
        [{match[1]}]
      </a>,
    );
    last = index + match[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return <div className="answer-text">{parts}</div>;
}

const STATUS_NOTE: Record<string, string> = {
  insufficient_evidence: "The website content doesn't cover this.",
  needs_clarification: "Clarification needed.",
};

function CitationCard({ citation, messageId }: { citation: Citation; messageId: string }) {
  const href = safeUrl(citation.url);
  const version = citation.version_sequence ? `version ${citation.version_sequence}` : "version";
  const date = citation.version_published_at ? new Date(citation.version_published_at).toLocaleDateString() : null;
  return (
    <div className={citation.historical ? "citation citation-historical" : "citation"} id={`cite-${messageId}-${citation.id}`} data-testid="citation">
      <div>
        <strong>[{citation.id}]</strong>{" "}
        {href ? (
          <a href={href} target="_blank" rel="noopener noreferrer nofollow">
            {citation.page_title}
          </a>
        ) : (
          citation.page_title
        )}
      </div>
      <div className="small muted">{citation.url}</div>
      <div className="excerpt">“{citation.excerpt}”</div>
      <div className="small muted">
        From website {version}
        {date ? ` (${date})` : ""}
        {citation.historical ? " — no longer current website content; kept as history" : ""}
      </div>
    </div>
  );
}

export function AnswerView({ payload }: { payload: AnswerPayload }) {
  const note = STATUS_NOTE[payload.status];
  return (
    <div className="msg msg-assistant" data-testid="assistant-answer" data-status={payload.status}>
      {note && <div className="small muted">{note}</div>}
      <AnswerText text={payload.answer} messageId={payload.message_id} />
      {payload.citations.length > 0 && (
        <div className="citations">
          {payload.citations.map((citation) => (
            <CitationCard key={citation.id} citation={citation} messageId={payload.message_id} />
          ))}
        </div>
      )}
    </div>
  );
}

/** Operational failure (provider/configuration/knowledge change) — not "the website has no answer". */
export function ErrorReply({ error, onRetry }: { error: ApiErrorInfo; onRetry?: () => void }) {
  return (
    <div className="msg msg-assistant msg-error" role="alert" data-testid="assistant-error">
      <div>
        <strong>Couldn't get an answer.</strong> {error.message}
      </div>
      <div className="small muted">Error code {error.code}</div>
      {onRetry && (
        <button type="button" onClick={onRetry} style={{ marginTop: "0.4rem" }}>
          Retry
        </button>
      )}
    </div>
  );
}
