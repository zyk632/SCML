import { useCallback, useEffect, useState } from "react";
import { usePolling } from "../../../app/usePolling";
import { getOverview, getPresets, listCandidates, type PersonaItem, type PresetItem, type PromptOverview } from "../api";
import { getPersonas } from "../api";

export function usePromptsOverview() {
  const [data, setData] = useState<PromptOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setData(await getOverview());
    } catch (reason) {
      setError(reason instanceof Error ? reason : new Error(String(reason)));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  usePolling(() => void load(), 8_000);

  return { data, loading, error, refresh: load };
}

export function usePresets() {
  const [presets, setPresets] = useState<PresetItem[]>([]);
  const [personas, setPersonas] = useState<PersonaItem[]>([]);

  useEffect(() => {
    let active = true;
    getPresets().then((items) => { if (active) setPresets(items); }).catch(() => undefined);
    getPersonas().then((items) => { if (active) setPersonas(items); }).catch(() => undefined);
    return () => { active = false; };
  }, []);

  return { presets, personas };
}

/** 待审的提示词候选（子智能体写、人审后才生效）。 */
export function useCandidates() {
  const [items, setItems] = useState<import("../api").PromptCandidate[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(async () => {
    try {
      setItems(await listCandidates("pending"));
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

  return { items, loading, error, refresh: load };
}
