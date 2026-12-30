import { useCallback, useEffect, useState } from "react";
import { usePolling } from "../../../app/usePolling";
import { getProactive, type ProactiveView } from "../api";

export function useProactive() {
  const [data, setData] = useState<ProactiveView | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(async () => {
    try {
      setData(await getProactive());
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

  usePolling(() => void load(), 10_000);

  return { data, loading, error, refresh: load };
}
