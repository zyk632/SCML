import { apiFetch, post } from "../../../api/client";
import type { HandlerInfo, Operation, OpSubmit, PageOf } from "../../../api/contracts";

export function getHandlers(): Promise<HandlerInfo[]> {
  return apiFetch<HandlerInfo[]>("/api/v1/handlers");
}

export function submitOperation(input: {
  type: string;
  payload?: Record<string, unknown>;
  target?: string;
  reason?: string;
  dryRun: boolean;
  idempotencyKey: string;
}): Promise<Operation> {
  const body: OpSubmit = {
    type: input.type,
    payload: input.payload || {},
    target: input.target || "",
    reason: input.reason || "管理页面操作",
    dry_run: input.dryRun,
    idempotency_key: input.idempotencyKey,
  };
  return post<Operation>("/api/v1/ops", body);
}

export function confirmOperation(operationId: string, previewHash: string): Promise<Operation> {
  return post<Operation>(`/api/v1/ops/${encodeURIComponent(operationId)}/confirm`, {
    preview_hash: previewHash,
  });
}

export function getOperation(operationId: string): Promise<Operation> {
  return apiFetch<Operation>(`/api/v1/ops/${encodeURIComponent(operationId)}`);
}

export function listOperations(limit = 50, cursor?: string): Promise<PageOf<Operation>> {
  return apiFetch<PageOf<Operation>>("/api/v1/ops", { limit, cursor });
}
