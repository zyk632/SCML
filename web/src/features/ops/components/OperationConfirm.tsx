import { AlertTriangle, ArrowRight, ShieldCheck } from "lucide-react";
import { useState } from "react";
import type { HandlerInfo, Operation } from "../../../api/contracts";
import { formatDateTime } from "../../../format";
import { Modal } from "../../../components/Overlay";
import { Button } from "../../../components/ui";

export function OperationConfirm({
  operation,
  handler,
  confirmationName,
  busy,
  error,
  onCancel,
  onConfirm,
}: {
  operation: Operation;
  handler?: HandlerInfo;
  confirmationName: string;
  busy: boolean;
  error: unknown;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const [text, setText] = useState("");
  const matches = text.trim() === confirmationName;
  const result = operation.result && typeof operation.result === "object"
    ? operation.result as Record<string, unknown>
    : {};
  const previewData = result.preview ?? operation.result ?? operation.payload;
  return (
    <Modal title="确认这次操作" description="预检没有副作用；确认后才会执行，并写入审计台账。" onClose={onCancel}>
      <div className="confirm-body">
        <div className="warning-callout"><AlertTriangle size={19} /><div><strong>{handler?.label || operation.op_type}</strong><p>{handler?.notes || "请核对目标和修改内容。"}</p></div></div>
        <dl className="confirm-facts">
          <div><dt>操作</dt><dd><code>{operation.op_type}</code></dd></div>
          <div><dt>目标</dt><dd>{operation.target || confirmationName}</dd></div>
          <div><dt>预检有效期</dt><dd>{formatDateTime(operation.expires_at, true)}</dd></div>
        </dl>
        <div className="preview-box">
          <div className="section-eyebrow"><ShieldCheck size={14} />你正在确认的预检</div>
          <pre>{JSON.stringify(previewData, null, 2)}</pre>
        </div>
        {error ? <div className="form-error">{error instanceof Error ? error.message : "确认失败，请重新预检。"}</div> : null}
        <label className="field-label" htmlFor="danger-confirm">输入 <strong>{confirmationName}</strong> 以确认</label>
        <input id="danger-confirm" className="text-input" value={text} onChange={(event) => setText(event.target.value)} placeholder={confirmationName} autoFocus />
        <p className="field-help">若目标状态已变化，后端会拒绝旧预检；届时需要重新检查。</p>
        <div className="modal-actions"><Button onClick={onCancel}>取消</Button><Button variant="danger" disabled={!matches} loading={busy} onClick={onConfirm}>确认执行<ArrowRight size={15} /></Button></div>
      </div>
    </Modal>
  );
}
