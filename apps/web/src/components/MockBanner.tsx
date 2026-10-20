export const MOCK_LABEL = "Offline demo — scripted/extractive responses; no OpenAI calls.";

// Persistent label shown whenever the server reports mock mode. Mock answers are not
// evidence of real model quality.
export function MockBanner({ mode }: { mode: string | undefined }) {
  if (mode !== "mock") return null;
  return (
    <div className="banner banner-mock" role="status" data-testid="mock-banner">
      {MOCK_LABEL}
    </div>
  );
}
