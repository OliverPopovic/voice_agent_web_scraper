import { MockBanner } from "../components/MockBanner";
import { useSystemStatus } from "../components/StatusChip";

export function ChatPage() {
  const status = useSystemStatus();
  return (
    <section className="chat">
      <h1>Ask about this website</h1>
      <MockBanner mode={status.data?.mode} />
      <p className="muted">The text messenger arrives in milestone 2.</p>
    </section>
  );
}
