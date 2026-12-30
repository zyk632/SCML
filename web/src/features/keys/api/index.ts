import { apiFetch } from "../../../api/client";
import type { KeyCurrent, KeyRow } from "../../../api/contracts";

export function listKeys(): Promise<KeyRow[]> {
  return apiFetch<KeyRow[]>("/api/v1/keys");
}

export function currentKey(): Promise<KeyCurrent> {
  return apiFetch<KeyCurrent>("/api/v1/keys/current");
}
