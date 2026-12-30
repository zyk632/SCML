import { apiFetch } from "../../../api/client";

export type ProactiveConfigItem = { key: string; value: string; source: string; scope: string };
export type ProactiveState = {
  chat_id: string; owner_id: string; base_at: string; target_at: string;
  next_due_at: string; last_user_at: string; last_send_at: string;
  unanswered: number; today_count: number; busy: boolean; busy_until: string;
  paused_until: string; note: string; updated_at: string;
};
export type ProactiveEvent = {
  event_id: string; chat_id: string; kind: string;
  detail: Record<string, unknown>; created_at: string;
};
export type ProactiveView = {
  enabled: boolean;
  config: ProactiveConfigItem[];
  states: ProactiveState[];
  events: ProactiveEvent[];
};

export function getProactive(owner = ""): Promise<ProactiveView> {
  return apiFetch<ProactiveView>("/api/v1/proactive", { owner });
}
