import { apiFetch } from "../../../api/client";
import type { Health, ServiceStatus } from "../../../api/contracts";

export function getStatus(): Promise<ServiceStatus> {
  return apiFetch<ServiceStatus>("/api/v1/status");
}

export function getHealth(): Promise<Health> {
  return apiFetch<Health>("/api/v1/health");
}
