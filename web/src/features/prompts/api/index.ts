import { apiFetch } from "../../../api/client";
import type {
  PersonaItem,
  PresetItem,
  PromptOverview,
  RulePage,
  RuleItem,
} from "../../../api/contracts";

export function getOverview(): Promise<PromptOverview> {
  return apiFetch<PromptOverview>("/api/v1/prompts/overview");
}

export function getRules(
  user: string,
  tenant: string,
  scope: "all" | "global" | "user",
  q: string,
): Promise<RulePage> {
  return apiFetch<RulePage>("/api/v1/rules", {
    user, tenant, scope, q: q || undefined, limit: 50,
  });
}

export function getPresets(): Promise<PresetItem[]> {
  return apiFetch<PresetItem[]>("/api/v1/prompt-presets");
}

export function getPersonas(): Promise<PersonaItem[]> {
  return apiFetch<PersonaItem[]>("/api/v1/personas");
}

export type { PersonaItem, PresetItem, PromptOverview, RuleItem, RulePage };

export type PromptCandidate = {
  candidate_id: string;
  kind: string;
  target: string;
  before_text: string;
  after_text: string;
  reason: string;
  evidence: string[];
  confidence: number;
  status: string;
  created_at: string;
};

export function listCandidates(status = "pending"): Promise<PromptCandidate[]> {
  return apiFetch<PromptCandidate[]>("/api/v1/prompt-candidates", { status });
}
