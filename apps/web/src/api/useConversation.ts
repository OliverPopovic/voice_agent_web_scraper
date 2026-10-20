import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, apiRequest } from "./client";
import type { AnswerPayload, ChatItem, ConversationInfo, StoredMessage } from "./chatTypes";

const MAX_CHARS = 4000;

function newClientId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

function loadStored(key: string): ConversationInfo | null {
  try {
    const raw = window.sessionStorage.getItem(key);
    return raw ? (JSON.parse(raw) as ConversationInfo) : null;
  } catch {
    return null;
  }
}

function saveStored(key: string, value: ConversationInfo | null): void {
  try {
    if (value) window.sessionStorage.setItem(key, JSON.stringify(value));
    else window.sessionStorage.removeItem(key);
  } catch {
    /* storage unavailable: the conversation simply won't survive a reload */
  }
}

export function toChatItems(messages: StoredMessage[]): ChatItem[] {
  const items: ChatItem[] = [];
  const userText = new Map<string, { text: string; clientId: string | null }>();
  for (const message of messages) {
    if (message.role === "user") {
      userText.set(message.id, { text: message.text ?? "", clientId: message.client_message_id ?? null });
      items.push({ kind: "user", id: message.id, text: message.text ?? "", retry: !!message.retry_of });
    } else if (message.status === "completed" && message.answer !== undefined) {
      items.push({ kind: "answer", id: message.id, payload: { ...(message as unknown as AnswerPayload), message_id: message.message_id ?? message.id } });
    } else if (message.status === "failed") {
      const reply = (message as { reply_to?: string }).reply_to;
      const source = reply ? userText.get(reply) : undefined;
      items.push({
        kind: "error",
        id: message.id,
        error: message.error ?? { code: "GENERATION_FAILED", message: "The reply failed.", retryable: true },
        retryText: source?.text ?? null,
        clientMessageId: source?.clientId ?? null,
      });
    } else {
      items.push({ kind: "pending", id: message.id });
    }
  }
  return items;
}

/**
 * A text conversation with the website assistant. The token is kept in sessionStorage (never in
 * URLs). `storageKey` separates the customer messenger from the admin "Ask" panel.
 */
export function useConversation(agentId: string | undefined, storageKey: string) {
  const [info, setInfo] = useState<ConversationInfo | null>(() => loadStored(storageKey));
  const [items, setItems] = useState<ChatItem[]>([]);
  const [sending, setSending] = useState(false);
  const [setupError, setSetupError] = useState<string | null>(null);
  const creating = useRef(false);

  const start = useCallback(async () => {
    if (!agentId || creating.current) return;
    creating.current = true;
    try {
      const created = await apiRequest<ConversationInfo>(`/agents/${agentId}/conversations`, { method: "POST" });
      saveStored(storageKey, created);
      setInfo(created);
      setItems([]);
      setSetupError(null);
    } catch (error) {
      setSetupError(error instanceof Error ? error.message : "Could not start a conversation.");
    } finally {
      creating.current = false;
    }
  }, [agentId, storageKey]);

  // Restore history for a stored conversation, or start a new one.
  useEffect(() => {
    if (!agentId) return;
    if (!info) {
      void start();
      return;
    }
    let cancelled = false;
    apiRequest<{ items: StoredMessage[] }>(`/conversations/${info.conversation_id}/messages`, {
      headers: { "X-Conversation-Token": info.token },
    })
      .then((data) => !cancelled && setItems(toChatItems(data.items)))
      .catch((error) => {
        if (error instanceof ApiError && error.status === 404) {
          saveStored(storageKey, null);
          setInfo(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [agentId, info, start, storageKey]);

  const send = useCallback(
    async (text: string, retryOf: string | null = null) => {
      const trimmed = text.trim();
      if (!info || !trimmed || sending || trimmed.length > MAX_CHARS) return;
      const clientId = newClientId();
      const userItem: ChatItem = { kind: "user", id: `local-${clientId}`, text: trimmed, retry: !!retryOf };
      const pendingItem: ChatItem = { kind: "pending", id: `pending-${clientId}` };
      setItems((current) => [...current, userItem, pendingItem]);
      setSending(true);
      try {
        const payload = await apiRequest<AnswerPayload | { status: "pending" }>(`/conversations/${info.conversation_id}/messages`, {
          method: "POST",
          body: { client_message_id: clientId, text: trimmed, ...(retryOf ? { retry_of: retryOf } : {}) },
          headers: { "X-Conversation-Token": info.token },
        });
        setItems((current) =>
          current.map((item) =>
            item.id === pendingItem.id && "message_id" in payload
              ? { kind: "answer", id: payload.message_id, payload: payload as AnswerPayload }
              : item,
          ),
        );
      } catch (error) {
        const apiError =
          error instanceof ApiError
            ? { code: error.code, message: error.message, retryable: error.retryable }
            : { code: "NETWORK_ERROR", message: "The server could not be reached.", retryable: true };
        setItems((current) =>
          current.map((item) =>
            item.id === pendingItem.id
              ? { kind: "error", id: pendingItem.id, error: apiError, retryText: trimmed, clientMessageId: clientId }
              : item,
          ),
        );
      } finally {
        setSending(false);
      }
    },
    [info, sending],
  );

  return { info, items, sending, setupError, send, newConversation: start, maxChars: MAX_CHARS };
}
