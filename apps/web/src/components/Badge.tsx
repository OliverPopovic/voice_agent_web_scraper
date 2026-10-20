import type { ReactNode } from "react";

import type { Tone } from "../lib/status";

const TONE_CLASS: Record<Tone, string> = {
  ok: "badge badge-ok",
  warn: "badge badge-warn",
  error: "badge badge-error",
  info: "badge badge-info",
  muted: "badge",
};

export function Badge({ tone, children, title }: { tone: Tone; children: ReactNode; title?: string }) {
  return (
    <span className={TONE_CLASS[tone]} title={title}>
      {children}
    </span>
  );
}
