import { useCallback, useEffect, useState } from "react";
import { getRun, listAgents, listRuns } from "../api";
import type { AgentRow, AgentRun } from "../../../api/contracts";
import { usePolling } from "../../../app/usePolling";

export function useAgents() {
  const [agents, setAgents] = useState<AgentRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(async () => {
    try {
      setAgents(await listAgents());
      setError(null);
    } catch (reason) {
      setError(reason);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  usePolling(() => void load(), 8_000);

  return { agents, loading, error, refresh: load };
}

export function useAgentRuns(name: string | null, open: boolean) {
  const [runs, setRuns] = useState<AgentRun[]>([]);
  const [detail, setDetail] = useState<AgentRun | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open || !name) return;
    let active = true;
    setLoading(true);
    listRuns(name, 20)
      .then((items) => { if (active) setRuns(items); })
      .catch(() => undefined)
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [name, open]);

  async function openRun(runId: string) {
    try {
      setDetail(await getRun(runId));
    } catch {
      setDetail(null);
    }
  }

  return { runs, detail, loading, openRun, closeDetail: () => setDetail(null) };
}
