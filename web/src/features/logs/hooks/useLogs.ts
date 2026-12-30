import { useCallback, useEffect, useRef, useState } from "react";
import type { LogView } from "../../../api/contracts";
import { getLogs, type LogSourceName } from "../api";

const AUTO_REFRESH_MS = 5000;

export function useLogs() {
  const [source, setSource] = useState<LogSourceName>("service");
  const [tail, setTail] = useState(200);
  const [query, setQuery] = useState("");
  const [data, setData] = useState<LogView | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | null>(null);
  const [auto, setAuto] = useState(true);
  const timer = useRef<number | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const next = await getLogs(source, tail, query.trim());
      setData(next);
    } catch (reason) {
      setError(reason instanceof Error ? reason : new Error(String(reason)));
    } finally {
      setLoading(false);
    }
  }, [source, tail, query]);

  useEffect(() => {
    setLoading(true);
    void load();
  }, [load]);

  useEffect(() => {
    if (!auto) return;
    timer.current = window.setInterval(() => { void load(); }, AUTO_REFRESH_MS);
    return () => {
      if (timer.current) window.clearInterval(timer.current);
      timer.current = null;
    };
  }, [auto, load]);

  return { source, setSource, tail, setTail, query, setQuery, data, loading, error, auto, setAuto, refresh: load };
}
