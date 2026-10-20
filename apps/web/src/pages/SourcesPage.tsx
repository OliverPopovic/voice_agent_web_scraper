import { useQuery } from "@tanstack/react-query";

import { apiRequest, describeError } from "../api/client";
import type { Agent, Paginated } from "../api/types";

export function SourcesPage() {
  const agents = useQuery({ queryKey: ["agents"], queryFn: () => apiRequest<Paginated<Agent>>("/agents") });

  return (
    <section>
      <h1>Add Knowledge Sources</h1>
      {agents.isError && <p className="error">{describeError(agents.error)}</p>}
      {agents.data && (
        <p className="muted">
          Agent: {agents.data.items[0]?.name ?? "none"} — source management arrives in milestone 1.
        </p>
      )}
    </section>
  );
}
