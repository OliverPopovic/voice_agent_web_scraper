import { useAgents } from "../api/hooks";
import { useConversation } from "../api/useConversation";
import { MockBanner } from "../components/MockBanner";
import { Messenger } from "../components/Messenger";

/** Customer messenger. Shows no admin data: the only server facts used are the answers and the AI mode. */
export function ChatPage() {
  const agents = useAgents();
  const agentId = agents.data?.items[0]?.id;
  const conversation = useConversation(agentId, "kc.customer.conversation");

  return (
    <section className="chat">
      <div className="row">
        <h1 style={{ margin: 0 }}>Ask about our website</h1>
        <span className="spacer" />
        <button type="button" onClick={() => void conversation.newConversation()} disabled={conversation.sending}>
          New conversation
        </button>
      </div>
      <p className="small muted">
        Answers come only from the published website content and link to their sources. This assistant cannot
        book appointments or access accounts.
      </p>
      <MockBanner mode={conversation.info?.mode} />
      {conversation.setupError && <p className="error">{conversation.setupError}</p>}
      <Messenger
        items={conversation.items}
        sending={conversation.sending}
        maxChars={conversation.maxChars}
        disabled={!conversation.info}
        onSend={(text, retryOf) => void conversation.send(text, retryOf ?? null)}
      />
    </section>
  );
}
