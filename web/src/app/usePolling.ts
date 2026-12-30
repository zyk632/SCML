import { useEffect, useRef } from "react";

/**
 * 定时执行一次 `tick`（默认 5 秒），页面切到后台时自动暂停。
 *
 * 为什么需要它：管理台原来靠"点刷新"或 F5，联合测试时别人那边已经回了三条，
 * 这边还是空的 —— 看起来像"控制台不更新"，其实是根本没再请求。
 */
export function usePolling(tick: () => void, intervalMs = 5000, enabled = true) {
  const saved = useRef(tick);
  saved.current = tick;

  useEffect(() => {
    if (!enabled) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") saved.current();
    }, Math.max(1500, intervalMs));
    return () => window.clearInterval(timer);
  }, [enabled, intervalMs]);
}
