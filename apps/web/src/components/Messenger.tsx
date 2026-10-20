import { useState } from "react";
import type { FormEvent, KeyboardEvent, ReactNode } from "react";

import type { ChatItem } from "../api/chatTypes";
import { AnswerView, ErrorReply } from "./AnswerView";

interface MessengerProps {
  items: ChatItem[];
  sending: boolean;
  maxChars: number;
  disabled?: boolean;
  placeholder?: string;
  onSend: (text: string, retryOf?: string | null) => void;
  renderAnswerFooter?: (messageId: string) => ReactNode;
}

/** Text-only messenger: history, composer, pending state and retry affordance. */
export function Messenger({ items, sending, maxChars, disabled, placeholder, onSend, renderAnswerFooter }: MessengerProps) {
  const [draft, setDraft] = useState("");
  const tooLong = draft.length > maxChars;

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    if (!draft.trim() || tooLong || sending || disabled) return;
    onSend(draft);
    setDraft("");
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  };

  return (
    <div>
      <div className="chat-log" aria-live="polite">
        {items.map((item) => {
          switch (item.kind) {
            case "user":
              return (
                <div key={item.id} className="msg msg-user" data-testid="user-message">
                  {item.retry && <div className="small muted">Retry</div>}
                  <div className="answer-text">{item.text}</div>
                </div>
              );
            case "pending":
              return (
                <div key={item.id} className="msg msg-assistant pending" data-testid="pending">
                  Looking through the website content…
                </div>
              );
            case "answer":
              return (
                <div key={item.id}>
                  <AnswerView payload={item.payload} />
                  {renderAnswerFooter?.(item.payload.message_id)}
                </div>
              );
            case "error":
              return (
                <ErrorReply
                  key={item.id}
                  error={item.error}
                  onRetry={item.retryText ? () => onSend(item.retryText!, item.clientMessageId) : undefined}
                />
              );
          }
        })}
      </div>
      <form className="composer" onSubmit={submit} aria-label="Send a message">
        <textarea
          rows={3}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={onKeyDown}
          placeholder={placeholder ?? "Type your question…"}
          aria-label="Message"
          disabled={disabled}
        />
        <div className="composer-actions">
          <button type="submit" className="primary" disabled={!draft.trim() || tooLong || sending || disabled}>
            {sending ? "Sending…" : "Send"}
          </button>
          <span className={tooLong ? "small error" : "small muted"}>
            {draft.length}/{maxChars}
          </span>
        </div>
      </form>
    </div>
  );
}
