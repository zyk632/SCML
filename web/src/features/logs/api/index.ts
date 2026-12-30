import { apiFetch } from "../../../api/client";
import type { LogView } from "../../../api/contracts";

export type LogSourceName = "service" | "console" | "api";

export function getLogs(source: LogSourceName, tail: number, q: string): Promise<LogView> {
  return apiFetch<LogView>("/api/v1/logs", { source, tail, q: q || undefined });
}

export function getLogContext(source: LogSourceName, lineNo: number, radius = 20): Promise<LogView> {
  return apiFetch<LogView>("/api/v1/logs/context", { source, line_no: lineNo, radius });
}
