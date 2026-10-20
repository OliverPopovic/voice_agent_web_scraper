import ReactMarkdown, { defaultUrlTransform } from "react-markdown";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";

const SAFE_PROTOCOLS = ["http:", "https:", "mailto:"];

// Only http(s) and mailto links survive; everything else (javascript:, data:, vbscript:, ...) is dropped.
export function safeUrl(url: string): string {
  const transformed = defaultUrlTransform(url);
  if (!transformed) return "";
  try {
    const parsed = new URL(transformed, "http://relative.invalid/");
    if (!SAFE_PROTOCOLS.includes(parsed.protocol)) return "";
    if (parsed.host === "relative.invalid") return "";
    return transformed;
  } catch {
    return "";
  }
}

interface SafeMarkdownProps {
  children: string;
  className?: string;
}

// Renders scraped Markdown as text-only content: raw HTML is never rendered (skipHtml), the HAST
// output is sanitized, and links open in a new tab without referrer or opener.
export function SafeMarkdown({ children, className }: SafeMarkdownProps) {
  return (
    <div className={className ?? "markdown"}>
      <ReactMarkdown
        skipHtml
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeSanitize]}
        urlTransform={safeUrl}
        components={{
          a: ({ href, children: linkChildren }) =>
            href ? (
              <a href={href} target="_blank" rel="noopener noreferrer nofollow">
                {linkChildren}
              </a>
            ) : (
              <span>{linkChildren}</span>
            ),
          img: () => null,
        }}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
}
