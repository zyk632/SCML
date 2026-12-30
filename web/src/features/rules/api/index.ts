import { apiFetch } from "../../../api/client";
import type { PageOf, RuleItem } from "../../../api/contracts";

export function listRules(limit = 200): Promise<PageOf<RuleItem>> {
  return apiFetch<PageOf<RuleItem>>("/api/v1/rules", { tenant: "default", limit });
}
