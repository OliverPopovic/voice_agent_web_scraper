import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { AnswerPayload, StoredMessage } from "../api/chatTypes";
import { toChatItems } from "../api/useConversation";
import { AnswerView, ErrorReply } from "./AnswerView";

const payload: AnswerPayload = {
  message_id: "m1",
  mode: "mock",
  status: "answered",
  answer: "Central closes at 20:00 on Friday. [S1]",
  citations: [
    {
      id: "S1",
      page_title: "Opening hours",
      url: "http://clinic.fixture.test/hours",
      excerpt: "Monday–Friday: 08:00–20:00",
      source_version_id: "v1",
      version_sequence: 2,
      version_published_at: "2026-10-20T10:00:00Z",
      historical: false,
    },
  ],
  duration_ms: 12,
};

describe("AnswerView", () => {
  it("renders server-supplied citations with title, URL, excerpt and version", () => {
    render(<AnswerView payload={payload} />);
    const link = screen.getByRole("link", { name: "Opening hours" });
    expect(link).toHaveAttribute("href", "http://clinic.fixture.test/hours");
    expect(link).toHaveAttribute("rel", "noopener noreferrer nofollow");
    expect(screen.getByText(/Monday–Friday: 08:00–20:00/)).toBeInTheDocument();
    expect(screen.getByText(/From website version 2/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "[S1]" })).toHaveAttribute("href", "#cite-m1-S1");
  });

  it("never renders answer text as HTML", () => {
    const { container } = render(<AnswerView payload={{ ...payload, answer: "<img src=x onerror=alert(1)> [S1]" }} />);
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(/<img src=x onerror=alert\(1\)>/)).toBeInTheDocument();
  });

  it("drops unsafe citation URLs", () => {
    render(<AnswerView payload={{ ...payload, citations: [{ ...payload.citations[0], url: "javascript:alert(1)" }] }} />);
    expect(screen.queryByRole("link", { name: "Opening hours" })).toBeNull();
  });

  it("marks historical citations and labels unknown answers as normal results", () => {
    render(
      <AnswerView
        payload={{
          ...payload,
          status: "insufficient_evidence",
          answer: "The website does not say.",
          citations: [{ ...payload.citations[0], historical: true }],
        }}
      />,
    );
    expect(screen.getByText("The website content doesn't cover this.")).toBeInTheDocument();
    expect(screen.getByText(/no longer current website content/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows operational errors as errors with a retry action", () => {
    render(<ErrorReply error={{ code: "PROVIDER_TIMEOUT", message: "OpenAI did not respond in time.", retryable: true }} onRetry={() => {}} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn't get an answer.");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});

describe("toChatItems", () => {
  it("restores history including failed replies with retry text", () => {
    const messages: StoredMessage[] = [
      { id: "u1", role: "user", status: "completed", text: "Hours?", client_message_id: "c1" },
      { id: "a1", role: "assistant", status: "completed", message_id: "a1", mode: "mock", answer: "x [S1]", citations: payload.citations, duration_ms: 1 },
      { id: "u2", role: "user", status: "completed", text: "Prices?", client_message_id: "c2", retry_of: "c0" },
      { id: "a2", role: "assistant", status: "failed", error: { code: "PROVIDER_TIMEOUT", message: "t", retryable: true }, ...({ reply_to: "u2" } as object) },
    ];
    const items = toChatItems(messages);
    expect(items.map((item) => item.kind)).toEqual(["user", "answer", "user", "error"]);
    expect(items[2]).toMatchObject({ retry: true });
    expect(items[3]).toMatchObject({ retryText: "Prices?", clientMessageId: "c2" });
  });
});
