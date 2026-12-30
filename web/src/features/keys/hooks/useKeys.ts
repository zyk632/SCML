import { useEffect, useState } from "react";
import type { KeyCurrent, KeyRow } from "../../../api/contracts";
import { useOperations } from "../../ops/hooks/OperationContext";
import { currentKey, listKeys } from "../api";

export function useKeys() {
  const [items, setItems] = useState<KeyRow[]>([]);
  const [current, setCurrent] = useState<KeyCurrent | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [revision, setRevision] = useState(0);
  const { revision: operationRevision } = useOperations();

  useEffect(() => {
    let active = true;
    setLoading(true);
    Promise.all([listKeys(), currentKey()]).then(([rows, now]) => {
      if (!active) return;
      setItems(rows);
      setCurrent(now);
      setError(null);
    }).catch((reason) => { if (active) setError(reason); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [revision, operationRevision]);

  return { items, current, loading, error, refresh: () => setRevision((value) => value + 1) };
}
