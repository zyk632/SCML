import { useCallback, useEffect, useState } from "react";
import type { TraceSummary } from "../../../api/contracts";
import { usePersistentState } from "../../../app/usePersistentState";
import { usePolling } from "../../../app/usePolling";
import { listTraces } from "../api";

export function useTraceList(limit = 50) {
  const [items, setItems] = useState<TraceSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [query, setQuery] = usePersistentState("traces.query", "");
  const [status, setStatus] = usePersistentState("traces.status", "");
  const [chatId, setChatId] = usePersistentState("traces.chat_id", "");
  const [tenant, setTenant] = usePersistentState("traces.tenant", "all");
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    listTraces({ limit, status, chatId, tenant }).then((page) => {
      if (!active) return;
      setItems(page.items);
      setNextCursor(page.next_cursor);
      setError(null);
    }).catch((reason) => { if (active) setError(reason); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [limit, status, chatId, tenant, revision]);

  const filtered = query.trim() ? items.filter((item) => {
    const haystack = `${item.input_text}\n${item.reply_text}\n${item.trace_id}\n${item.thread_id}`.toLowerCase();
    return haystack.includes(query.trim().toLowerCase());
  }) : items;

  // 列表每 5 秒自己刷新（不重置已加载的"更多"）
  usePolling(() => setRevision((value) => value + 1), 5_000);

  const loadMore = useCallback(async () => {
    if (!nextCursor || loadingMore) return;
    setLoadingMore(true);
    try {
      const page = await listTraces({ limit, cursor: nextCursor, status, chatId, tenant });
      setItems((current) => [...current, ...page.items]);
      setNextCursor(page.next_cursor);
    } catch (reason) {
      setError(reason);
    } finally {
      setLoadingMore(false);
    }
  }, [nextCursor, loadingMore, limit, status, chatId, tenant]);

  return {
    items: filtered,
    loading,
    error,
    query,
    setQuery,
    status,
    setStatus,
    chatId,
    setChatId,
    tenant,
    setTenant,
    nextCursor,
    loadingMore,
    loadMore,
    refresh: () => setRevision((value) => value + 1),
  };
}
