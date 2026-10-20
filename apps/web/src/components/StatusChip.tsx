import { useQuery } from "@tanstack/react-query";

import { apiRequest } from "../api/client";
import type { SystemStatus } from "../api/types";

export function useSystemStatus() {
  return useQuery({
    queryKey: ["system-status"],
    queryFn: () => apiRequest<SystemStatus>("/system/status"),
    refetchInterval: 10_000,
  });
}

export function StatusChip() {
  const { data, isError } = useSystemStatus();
  if (isError) return <span className="chip chip-error">API unreachable</span>;
  if (!data) return <span className="chip">Checking status…</span>;

  const problems: string[] = [];
  if (!data.database.ready) problems.push("database not ready");
  if (!data.worker.ready) problems.push("worker offline");
  if (data.configuration_error) problems.push(data.configuration_error);

  const modeText = data.mode === "mock" ? "Offline demo mode" : `Live: ${data.chat_model}`;
  return (
    <span className={problems.length ? "chip chip-warn" : "chip chip-ok"} title={data.index_profile ?? ""}>
      {modeText}
      {problems.length ? ` · ${problems.join(", ")}` : ""}
    </span>
  );
}
