import { apiFetch } from "../../../api/client";
import type { AgentRow, AgentRun } from "../../../api/contracts";

export function listAgents(): Promise<AgentRow[]> {
  return apiFetch<AgentRow[]>("/api/v1/agents");
}

export function listRuns(name: string, limit = 20): Promise<AgentRun[]> {
  return apiFetch<AgentRun[]>(`/api/v1/agents/${encodeURIComponent(name)}/runs`, { limit });
}

export function getRun(runId: string): Promise<AgentRun> {
  return apiFetch<AgentRun>(`/api/v1/agents/runs/${encodeURIComponent(runId)}`);
}
