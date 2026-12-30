import { useCallback, useEffect, useState } from "react";
import { usePolling } from "../../../app/usePolling";
import type { Health, ServiceStatus } from "../../../api/contracts";
import { useOperations } from "../../ops/hooks/OperationContext";
import { getHealth, getStatus } from "../api";

export function useStatus() {
  const [status, setStatus] = useState<ServiceStatus | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [revision, setRevision] = useState(0);
  const { revision: operationRevision } = useOperations();

  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  useEffect(() => {
    let active = true;
    Promise.all([getStatus(), getHealth()]).then(([nextStatus, nextHealth]) => {
      if (!active) return;
      setStatus(nextStatus);
      setHealth(nextHealth);
      setError(null);
    }).catch((reason) => { if (active) setError(reason); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [revision, operationRevision, refresh]);

  // 5 秒轮询：服务状态、日志、对话都靠它"自己动起来"
  usePolling(refresh, 5_000);

  return { status, health, loading, error, refresh };
}
