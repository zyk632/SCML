import { useEffect, useState } from "react";
import type { Operation } from "../../../api/contracts";
import { usePersistentState } from "../../../app/usePersistentState";
import { listOperations } from "../api";
import { useOperations } from "./OperationContext";

export function useOperationList() {
  const [items, setItems] = useState<Operation[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [query, setQuery] = usePersistentState("ops.query", "");
  const [status, setStatus] = usePersistentState("ops.status", "");
  const [revision, setRevision] = useState(0);
  const { revision: operationRevision } = useOperations();

  useEffect(() => {
    let active = true;
    setLoading(true);
    listOperations(100).then((page) => {
      if (active) { setItems(page.items); setError(null); }
    }).catch((reason) => { if (active) setError(reason); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [revision, operationRevision]);

  const filtered = items.filter((item) => {
    if (status && item.status !== status) return false;
    const text = `${item.operation_id}\n${item.op_type}\n${item.target}\n${item.reason}\n${item.requested_by}`.toLowerCase();
    return text.includes(query.trim().toLowerCase());
  });
  return { items: filtered, loading, error, query, setQuery, status, setStatus, refresh: () => setRevision((value) => value + 1) };
}
