import { apiFetch } from "../../../api/client";
import type { ProfileView } from "../../../api/contracts";

export function getProfile(user: string, threadId = ""): Promise<ProfileView> {
  return apiFetch<ProfileView>(`/api/v1/profiles/${encodeURIComponent(user)}`, { thread_id: threadId });
}
