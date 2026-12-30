import { apiFetch } from "../../../api/client";
import type { MuteEntry, PageOf, UserRow } from "../../../api/contracts";

export function listUsers(limit = 100, cursor?: string): Promise<PageOf<UserRow>> {
  return apiFetch<PageOf<UserRow>>("/api/v1/users", { limit, cursor });
}

export function listMuted(limit = 100): Promise<PageOf<MuteEntry>> {
  return apiFetch<PageOf<MuteEntry>>("/api/v1/muted", { limit });
}
