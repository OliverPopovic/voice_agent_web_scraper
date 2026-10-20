import { Link } from "react-router";

import { useConversation } from "../api/useConversation";
import { MockBanner } from "./MockBanner";
import { Messenger } from "./Messenger";

/** Admin test panel on the Knowledge Sources page: same pipeline as /chat, plus a link to the trace. */
export function AskPanel({ agentId }: { agentId: string | undefined }) {
  const conversation = useConversation(agentId, "kc.admin.ask.conversation");
  return (
    <div className="card" data-testid="ask-panel">
      <div className="row">
        <h2 style={{ margin: 0 }}>Ask the knowledge base</h2>
        <span className="spacer" />
        <button type="button" onClick={() => void conversation.newConversation()} disabled={conversation.sending}>
          Clear
        </button>
      </div>
      <p className="small muted">Test a question against the published knowledge. Uses the same answering pipeline as the customer chat.</p>
      <MockBanner mode={conversation.info?.mode} />
      <Messenger
        items={conversation.items}
        sending={conversation.sending}
        maxChars={conversation.maxChars}
        disabled={!conversation.info}
        placeholder="e.g. When does the Central branch close on Friday?"
        onSend={(text, retryOf) => void conversation.send(text, retryOf ?? null)}
        renderAnswerFooter={(messageId) => (
          <div className="small" style={{ marginTop: "0.25rem" }}>
            <Link to={`/admin/traces/${messageId}`}>View retrieval trace</Link>
          </div>
        )}
      />
    </div>
  );
}
