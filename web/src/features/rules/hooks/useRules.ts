import { useEffect, useState } from "react";
import type { RuleItem } from "../../../api/contracts";
import { usePersistentState } from "../../../app/usePersistentState";
import { listRules } from "../api";

export function useRules() {
  const [items, setItems] = useState<RuleItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [query, setQuery] = usePersistentState("rules.query", "");
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    listRules().then((page) => {
      if (active) { setItems(page.items); setError(null); }
    }).catch((reason) => { if (active) setError(reason); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [revision]);

  const filtered = items.filter((item) => `${item.key}\n${item.value}\n${item.scope}\n${item.owner_id}`.toLowerCase().includes(query.toLowerCase()));
  return { items: filtered, loading, error, query, setQuery, refresh: () => setRevision((value) => value + 1) };
}
