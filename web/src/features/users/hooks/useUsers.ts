import { useEffect, useState } from "react";
import type { MuteEntry, UserRow } from "../../../api/contracts";
import { useOperations } from "../../ops/hooks/OperationContext";
import { usePersistentState } from "../../../app/usePersistentState";
import { usePolling } from "../../../app/usePolling";
import { listMuted, listUsers } from "../api";

export function useUsers() {
  const [items, setItems] = useState<UserRow[]>([]);
  const [muted, setMuted] = useState<MuteEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [query, setQuery] = usePersistentState("users.query", "");
  const [showMutedOnly, setShowMutedOnly] = useState(false);
  const [revision, setRevision] = useState(0);
  const { revision: operationRevision } = useOperations();

  useEffect(() => {
    let active = true;
    setLoading(true);
    Promise.all([listUsers(), listMuted()]).then(([usersPage, mutedPage]) => {
      if (!active) return;
      setItems(usersPage.items);
      setMuted(mutedPage.items);
      setError(null);
    }).catch((reason) => { if (active) setError(reason); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [revision, operationRevision]);

  usePolling(() => setRevision((value) => value + 1), 5_000);

  const mutedMap = new Map(muted.map((item) => [item.chat_id, item]));
  const filtered = items.filter((item) => {
    if (showMutedOnly && !mutedMap.has(item.chat_id)) return false;
    const text = `${item.label}\n${item.chat_id}\n${item.alias}\n${item.persona}`.toLowerCase();
    return text.includes(query.trim().toLowerCase());
  });

  return {
    items: filtered,
    mutedMap,
    loading,
    error,
    query,
    setQuery,
    showMutedOnly,
    setShowMutedOnly,
    refresh: () => setRevision((value) => value + 1),
  };
}
