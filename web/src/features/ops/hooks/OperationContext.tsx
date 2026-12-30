import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { AlertCircle, CheckCircle2, X } from "lucide-react";
import type { HandlerInfo, Operation } from "../../../api/contracts";
import { Button } from "../../../components/ui";
import { confirmOperation, getHandlers, getOperation, submitOperation } from "../api";
import { OperationConfirm } from "../components/OperationConfirm";

export type OperationInput = {
  type: string;
  payload?: Record<string, unknown>;
  target?: string;
  reason?: string;
};

type ExecuteOptions = { confirmationName?: string; successMessage?: string };
type Toast = { kind: "success" | "error"; message: string } | null;

type OperationContextValue = {
  handlers: HandlerInfo[];
  handlersError: unknown;
  revision: number;
  busyType: string | null;
  execute: (input: OperationInput, options?: ExecuteOptions) => Promise<Operation>;
  refreshHandlers: () => void;
};

const OperationContext = createContext<OperationContextValue | null>(null);
const FINAL_STATES = new Set(["succeeded", "failed", "cancelled", "timed_out", "interrupted"]);

async function waitForCompletion(initial: Operation): Promise<Operation> {
  let current = initial;
  for (let attempt = 0; attempt < 90 && !FINAL_STATES.has(current.status); attempt += 1) {
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
    current = await getOperation(current.operation_id);
  }
  return current;
}

export function OperationProvider({ children }: { children: ReactNode }) {
  const [handlers, setHandlers] = useState<HandlerInfo[]>([]);
  const [handlersError, setHandlersError] = useState<unknown>(null);
  const [handlerRevision, setHandlerRevision] = useState(0);
  const [revision, setRevision] = useState(0);
  const [busyType, setBusyType] = useState<string | null>(null);
  const [preview, setPreview] = useState<{ operation: Operation; confirmationName: string } | null>(null);
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [confirmError, setConfirmError] = useState<unknown>(null);
  const [toast, setToast] = useState<Toast>(null);

  useEffect(() => {
    let active = true;
    getHandlers().then((items) => {
      if (active) { setHandlers(items); setHandlersError(null); }
    }).catch((error) => { if (active) setHandlersError(error); });
    return () => { active = false; };
  }, [handlerRevision]);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), 4200);
    return () => window.clearTimeout(timer);
  }, [toast]);

  const execute = useCallback(async (input: OperationInput, options: ExecuteOptions = {}) => {
    const handler = handlers.find((item) => item.type === input.type);
    setBusyType(input.type);
    try {
      const operation = await submitOperation({
        ...input,
        dryRun: Boolean(handler?.danger),
        idempotencyKey: crypto.randomUUID(),
      });
      if (operation.status === "waiting_confirmation") {
        setConfirmError(null);
        setPreview({
          operation,
          confirmationName: options.confirmationName || input.target || handler?.label || input.type,
        });
      } else {
        const completed = await waitForCompletion(operation);
        if (completed.status !== "succeeded") throw new Error(completed.error || `操作状态：${completed.status}`);
        setRevision((value) => value + 1);
        setToast({ kind: "success", message: options.successMessage || `${handler?.label || input.type}已完成` });
        return completed;
      }
      return operation;
    } catch (error) {
      setToast({ kind: "error", message: error instanceof Error ? error.message : "操作失败" });
      throw error;
    } finally {
      setBusyType(null);
    }
  }, [handlers]);

  const confirmPreview = useCallback(async () => {
    if (!preview) return;
    setConfirmBusy(true);
    setConfirmError(null);
    try {
      const submitted = await confirmOperation(preview.operation.operation_id, preview.operation.preview_hash);
      const completed = await waitForCompletion(submitted);
      if (completed.status !== "succeeded") throw new Error(completed.error || `操作状态：${completed.status}`);
      const handler = handlers.find((item) => item.type === completed.op_type);
      setPreview(null);
      setRevision((value) => value + 1);
      setToast({ kind: "success", message: `${handler?.label || completed.op_type}已完成并记录审计` });
    } catch (error) {
      setConfirmError(error);
    } finally {
      setConfirmBusy(false);
    }
  }, [handlers, preview]);

  return (
    <OperationContext.Provider value={{
      handlers,
      handlersError,
      revision,
      busyType,
      execute,
      refreshHandlers: () => setHandlerRevision((value) => value + 1),
    }}>
      {children}
      {preview ? <OperationConfirm
        operation={preview.operation}
        handler={handlers.find((item) => item.type === preview.operation.op_type)}
        confirmationName={preview.confirmationName}
        busy={confirmBusy}
        error={confirmError}
        onCancel={() => setPreview(null)}
        onConfirm={confirmPreview}
      /> : null}
      {toast ? <div className={`toast toast-${toast.kind}`} role="status">
        {toast.kind === "success" ? <CheckCircle2 size={18} /> : <AlertCircle size={18} />}
        <span>{toast.message}</span><Button variant="ghost" size="sm" onClick={() => setToast(null)} aria-label="关闭通知"><X size={15} /></Button>
      </div> : null}
    </OperationContext.Provider>
  );
}

export function useOperations(): OperationContextValue {
  const value = useContext(OperationContext);
  if (!value) throw new Error("useOperations 必须在 OperationProvider 内使用");
  return value;
}
