import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MOCK_LABEL, MockBanner } from "./MockBanner";
import { SafeMarkdown, safeUrl } from "./SafeMarkdown";

describe("SafeMarkdown", () => {
  it("does not render raw HTML from scraped content", () => {
    const { container } = render(
      <SafeMarkdown>{'Hello <script>alert(1)</script><img src=x onerror="alert(2)"> world'}</SafeMarkdown>,
    );
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.innerHTML).not.toContain("onerror");
  });

  it("drops javascript: and data: links but keeps http(s) links with safe attributes", () => {
    const { container } = render(
      <SafeMarkdown>{"[bad](javascript:alert(1)) [data](data:text/html,hi) [good](https://example.org/a)"}</SafeMarkdown>,
    );
    const anchors = Array.from(container.querySelectorAll("a"));
    expect(anchors).toHaveLength(1);
    expect(anchors[0]).toHaveAttribute("href", "https://example.org/a");
    expect(anchors[0]).toHaveAttribute("rel", "noopener noreferrer nofollow");
    expect(anchors[0]).toHaveAttribute("target", "_blank");
  });

  it("renders GFM tables with header and units intact", () => {
    render(<SafeMarkdown>{"| Treatment | Price (EUR) |\n| --- | --- |\n| Cleaning | 80 |"}</SafeMarkdown>);
    expect(screen.getByRole("columnheader", { name: "Price (EUR)" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "80" })).toBeInTheDocument();
  });

  it("safeUrl rejects relative and non-http protocols", () => {
    expect(safeUrl("vbscript:msgbox(1)")).toBe("");
    expect(safeUrl("/relative/path")).toBe("");
    expect(safeUrl("mailto:reception@example.org")).toBe("mailto:reception@example.org");
  });
});

describe("MockBanner", () => {
  it("shows the exact offline label in mock mode only", () => {
    const { rerender } = render(<MockBanner mode="mock" />);
    expect(screen.getByTestId("mock-banner")).toHaveTextContent(MOCK_LABEL);
    rerender(<MockBanner mode="openai" />);
    expect(screen.queryByTestId("mock-banner")).toBeNull();
  });
});
