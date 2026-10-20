export type AnswerStatus = "answered" | "insufficient_evidence" | "needs_clarification";

export interface Citation {
  id: string;
  page_title: string;
  url: string;
  excerpt: string;
  source_version_id: string;
  version_sequence?: number;
  version_published_at?: string | null;
  historical?: boolean;
}

export interface AnswerPayload {
  message_id: string;
  mode: "mock" | "openai";
  status: AnswerStatus;
  answer: string;
  citations: Citation[];
  duration_ms: number;
  mock_strategy?: string;
}

export interface ConversationInfo {
  conversation_id: string;
  token: string;
  mode: "mock" | "openai";
}

export interface ApiErrorInfo {
  code: string;
  message: string;
  retryable: boolean;
}

/** One rendered row in a messenger. */
export type ChatItem =
  | { kind: "user"; id: string; text: string; retry: boolean }
  | { kind: "pending"; id: string }
  | { kind: "answer"; id: string; payload: AnswerPayload }
  | { kind: "error"; id: string; error: ApiErrorInfo; retryText: string | null; clientMessageId: string | null };

export interface StoredMessage {
  id: string;
  role: "user" | "assistant";
  status: "pending" | "completed" | "failed";
  text?: string;
  client_message_id?: string | null;
  retry_of?: string | null;
  error?: ApiErrorInfo | null;
  // completed assistant messages carry the answer payload fields
  message_id?: string;
  mode?: "mock" | "openai";
  answer?: string;
  citations?: Citation[];
  duration_ms?: number;
  mock_strategy?: string;
}
