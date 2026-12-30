import type { components } from "./types.gen";

type Schemas = components["schemas"];

export type Health = Schemas["Health"];
export type ServiceStatus = Schemas["ServiceStatus"];
export type HandlerInfo = Schemas["HandlerInfo"];
export type TraceSummary = Schemas["TraceSummary"];
export type TraceDetail = Schemas["TraceDetail"];
export type TraceBlob = Schemas["TraceBlob"];
export type UserRow = Schemas["UserRow"];
export type MuteEntry = Schemas["MuteEntry"];
export type KeyRow = Schemas["KeyRow"];
export type KeyCurrent = Schemas["KeyCurrent"];
export type ProfileRow = Schemas["ProfileRow"];
export type ProfileView = Schemas["ProfileView"];
export type PromptUserCard = Schemas["PromptUserCard"];
export type PromptOverview = Schemas["PromptOverview"];
export type RuleItem = Schemas["RuleItem"];
export type RulePage = Schemas["RulePage"];
export type PresetItem = Schemas["PresetItem"];
export type PersonaItem = Schemas["PersonaItem"];
export type LogLine = Schemas["LogLine"];
export type LogSource = Schemas["LogSource"];
export type LogView = Schemas["LogView"];
export type AgentRow = Schemas["AgentRow"];
export type AgentRun = Schemas["AgentRun"];
export type TenantInfo = Schemas["TenantInfo"];
export type OpSubmit = Schemas["OpSubmit"];
export type Operation = Schemas["Operation"];

export type PageOf<T> = {
  items: T[];
  next_cursor: string | null;
};

export type TraceBlobName = "prompt" | "retrieval" | "working_set" | "config" | "trim" | "bubbles";
