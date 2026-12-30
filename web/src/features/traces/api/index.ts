import { apiFetch } from "../../../api/client";
import type { PageOf, TraceBlob, TraceBlobName, TraceDetail, TraceSummary } from "../../../api/contracts";

export type TenantsInfo = { name: string; trace_count?: number; last_trace_at?: string };

/** 有哪些会话库。老后端没有这个接口时返回空数组（页面据此隐藏选择器）。 */
export async function listTenants(): Promise<TenantsInfo[]> {
  try {
    const items = await apiFetch<TenantsInfo[]>("/api/v1/tenants");
    return Array.isArray(items) ? items : [];
  } catch {
    return [];
  }
}

export function listTraces(
  input: { limit?: number; cursor?: string; chatId?: string; status?: string; tenant?: string } = {},
): Promise<PageOf<TraceSummary>> {
  return apiFetch<PageOf<TraceSummary>>("/api/v1/traces", {
    // "all" = 跨所有会话库。老后端只认 default，会退化成单库，但不会报错。
    tenant: input.tenant || "all",
    limit: input.limit || 50,
    cursor: input.cursor,
    chat_id: input.chatId,
    status: input.status,
  });
}

export function getTrace(traceId: string, tenant = "all"): Promise<TraceDetail> {
  return apiFetch<TraceDetail>(`/api/v1/traces/${encodeURIComponent(traceId)}`, { tenant });
}

export function getTraceBlob(traceId: string, name: TraceBlobName, tenant = "all"): Promise<TraceBlob> {
  return apiFetch<TraceBlob>(`/api/v1/traces/${encodeURIComponent(traceId)}/blobs/${name}`, { tenant });
}
