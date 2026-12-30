import { useCallback, useState } from "react";

export function usePersistentState(key: string, initialValue: string): [string, (value: string) => void] {
  const storageKey = `scml.view.${key}`;
  const [value, setValue] = useState(() => {
    try {
      return localStorage.getItem(storageKey) ?? initialValue;
    } catch {
      return initialValue;
    }
  });
  const setPersistentValue = useCallback((next: string) => {
    setValue(next);
    try { localStorage.setItem(storageKey, next); } catch { /* 视图状态丢不起，也不该因此打断页面 */ }
  }, [storageKey]);
  return [value, setPersistentValue];
}
