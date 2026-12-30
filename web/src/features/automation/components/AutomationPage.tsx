import { Ban, Clock, Eye, Power, RefreshCw, RotateCcw, Send, ShieldOff, Zap } from "lucide-react";
import { useState } from "react";
import type { ProactiveConfigItem, ProactiveEvent, ProactiveState } from "../api";
import { DataState } from "../../../components/DataState";
import { Badge, Button, Panel } from "../../../components/ui";
import { formatDateTime } from "../../../format";
import { useOperations } from "../../ops/hooks/OperationContext";
import { useProactive } from "../hooks/useProactive";

/** 字段说明：给普通读者看的话，不写参数名。 */
const FIELDS: Array<{ key: string; label: string; hint: string; kind: "bool" | "time" | "number" }> = [
  { key: "enabled", label: "总开关", hint: "关着就完全不排期、不发送", kind: "bool" },
  { key: "quiet_start", label: "静默开始", hint: "到这个时间就不再发（落在里面的直接丢弃）", kind: "time" },
  { key: "quiet_end", label: "静默结束", hint: "从这个时间才允许发", kind: "time" },
  { key: "daily_cap", label: "每天最多", hint: "一天主动几次", kind: "number" },
  { key: "offset_min", label: "偏移下限（分钟）", hint: "最后一次对话之后，至少等多久", kind: "number" },
  { key: "offset_max", label: "偏移上限（分钟）", hint: "随机区间的上界；忙的时候会再放大", kind: "number" },
  { key: "busy_multiplier", label: "忙时倍数", hint: "用户说在忙，偏移乘这个数", kind: "number" },
  { key: "busy_floor_min", label: "忙时最少等（分钟）", hint: "乘完还不小的话用这个兜底", kind: "number" },
  { key: "lookahead_min", label: "提前看（分钟）", hint: "目标离整点这么近就直接等它到点", kind: "number" },
  { key: "jitter_min", label: "抖动下限（分钟）", hint: "整点之后随机等多久才发", kind: "number" },
  { key: "jitter_max", label: "抖动上限（分钟）", kind: "number", hint: "抖动区间；发送时刻永远避开 5 的倍数" },
  { key: "unanswered_cooldown_hours", label: "没被回冷却（小时）", hint: "上次主动没人理，这段时间内不连发", kind: "number" },
  { key: "unanswered_stop", label: "连续没回几次就停", hint: "到了就等用户先开口", kind: "number" },
];

const EVENT_LABELS: Record<string, string> = {
  armed: "已排期",
  sent: "已发送",
  would_send: "到点了（未接发送通道）",
  dropped: "本次不发了",
  dropped_quiet: "静默时段丢弃",
  cancelled: "已取消",
  paused: "已暂停",
  resumed: "已恢复",
};

function sourceBadge(item: ProactiveConfigItem) {
  if (item.source === "user") return <Badge tone="purple">已覆盖</Badge>;
  if (item.source === "global") return <Badge tone="info">全局</Badge>;
  return <Badge tone="neutral">默认</Badge>;
}

function StateRow({ state, onPreview }: { state: ProactiveState; onPreview: () => void }) {
  return (
    <div className="auto-state-row">
      <code>{state.chat_id.length > 18 ? `${state.chat_id.slice(0, 18)}…` : state.chat_id}</code>
      <span>{state.next_due_at ? formatDateTime(state.next_due_at, true) : "没有排期"}</span>
      <span>{state.today_count} 次</span>
      <span>{state.unanswered ? `未回 ${state.unanswered}` : "已回"}</span>
      {state.busy ? <Badge tone="warning">忙</Badge> : null}
      <span className="muted-text">{state.note || "—"}</span>
      <Button size="sm" variant="ghost" onClick={onPreview}><Eye size={13} />预览</Button>
    </div>
  );
}

function EventRow({ event }: { event: ProactiveEvent }) {
  const detail = event.detail || {};
  const text = String(detail.text ?? detail.reason ?? detail.would_be ?? detail.until ?? "");
  return (
    <div className="auto-event-row">
      <span className="auto-event-time">{formatDateTime(event.created_at, true)}</span>
      <Badge tone={event.kind === "sent" ? "success" : event.kind.startsWith("dropped") ? "warning" : "neutral"}>
        {EVENT_LABELS[event.kind] || event.kind}
      </Badge>
      <code className="muted-text">{event.chat_id.slice(0, 12)}</code>
      <span>{text}</span>
    </div>
  );
}

export function ProactiveCard() {
  const { execute, busyType } = useOperations();
  const proactive = useProactive();
  const [editing, setEditing] = useState<Record<string, string>>({});
  const [preview, setPreview] = useState<{ chat: string; text: string; note: string } | null>(null);
  const data = proactive.data;

  function run(type: string, payload: Record<string, unknown>, message: string) {
    return execute({ type, payload, target: "主动消息", reason: "控制台主动消息设置" }, {
      confirmationName: "主动消息",
      successMessage: message,
    }).then(() => proactive.refresh()).catch(() => undefined);
  }

  function previewFor(chatId: string) {
    void execute(
      { type: "proactive.preview", payload: { chat_id: chatId }, target: "主动消息", reason: "预览一条主动消息" },
      { confirmationName: "主动消息", successMessage: "预览已生成" },
    ).then((op) => {
      const parsed = (op?.result ?? null) as { text?: string; note?: string } | null;
      setPreview({ chat: chatId, text: parsed?.text || "", note: parsed?.note || "" });
    }).catch(() => undefined);
  }

  function save(item: ProactiveConfigItem, value: string) {
    void run("proactive.set", { key: item.key, value }, `${item.key} 已保存`);
  }

  if (!data) {
    return (
      <Panel title="主动消息">
        <DataState loading={proactive.loading} error={proactive.error} empty
          emptyTitle="拿不到主动消息配置" onRetry={proactive.refresh}>
          <span />
        </DataState>
      </Panel>
    );
  }

  return (
    <Panel
      title={<span><Zap size={16} />主动消息</span>}
      subtitle="最后一次对话之后，隔一段随机时间主动找你说一句；默认关闭。"
      actions={
        <Button size="sm" variant={data.enabled ? "danger" : "primary"}
          loading={busyType === "proactive.set"}
          onClick={() => void run("proactive.set",
            { key: "enabled", value: data.enabled ? "false" : "true" },
            data.enabled ? "已关闭" : "已开启")}>
          <Power size={14} />{data.enabled ? "关闭" : "开启"}
        </Button>
      }
    >
      <div className="auto-grid">
        <div className="auto-column">
          <h4 className="auto-subtitle"><Clock size={14} />配置（点值直接改）</h4>
          <div className="auto-config">
            {FIELDS.map((field) => {
              const item = data.config.find((entry) => entry.key === field.key);
              if (!item) return null;
              const draft = editing[item.key] ?? item.value;
              const dirty = draft !== item.value;
              return (
                <div className="auto-config-row" key={item.key}>
                  <div className="auto-config-label">
                    <strong>{field.label}</strong>
                    <small>{field.hint}</small>
                  </div>
                  <div className="auto-config-value">
                    {field.kind === "bool" ? (
                      <Badge tone={item.value === "true" ? "success" : "neutral"}>
                        {item.value === "true" ? "开" : "关"}
                      </Badge>
                    ) : (
                      <input
                        className="text-input auto-input"
                        value={draft}
                        onChange={(event) => setEditing((prev) => ({ ...prev, [item.key]: event.target.value }))}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") {
                            save(item, draft);
                            setEditing((prev) => ({ ...prev, [item.key]: draft }));
                          }
                        }}
                      />
                    )}
                    {sourceBadge(item)}
                    {dirty ? <Button size="sm" onClick={() => save(item, draft)}>保存</Button> : null}
                    {item.source === "user" ? (
                      <Button size="sm" variant="ghost"
                        onClick={() => void run("proactive.reset", { key: item.key, scope: "user" }, "已恢复继承")}>
                        <RotateCcw size={13} />继承
                      </Button>
                    ) : null}
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        <div className="auto-column">
          <h4 className="auto-subtitle"><Send size={14} />各会话状态</h4>
          {data.states.length ? (
            <>
              <div className="auto-states">
                {data.states.map((state) => (
                  <StateRow key={state.chat_id} state={state}
                    onPreview={() => previewFor(state.chat_id)} />
                ))}
              </div>
              {preview ? (
              <div className="auto-preview">
                <div className="auto-preview-head">
                  <strong>预览（没有发出去）</strong>
                  <code>{preview.chat}</code>
                  <Button size="sm" variant="ghost" onClick={() => setPreview(null)}>关闭</Button>
                </div>
                <p>{preview.text || "（现在没有合适的线索，真跑起来这一次不会发）"}</p>
                {preview.note ? <small className="muted-text">{preview.note}</small> : null}
              </div>
              ) : null}
            </>
          ) : <p className="muted-text">还没有会话排期。等用户说一句话就会排（总开关打开时）。</p>}

          <h4 className="auto-subtitle"><ShieldOff size={14} />最近动作</h4>
          {data.events.length ? (
            <div className="auto-events">{data.events.slice(0, 12).map((event) => <EventRow key={event.event_id} event={event} />)}</div>
          ) : <p className="muted-text">还没有记录。</p>}

          <p className="field-help">
            <Ban size={13} />
            发送时刻永远避开整点/半点；落进静默时段的那一次直接丢弃，不会攒到第二天早上。
          </p>
          <Button size="sm" variant="ghost" onClick={() => void proactive.refresh()}>
            <RefreshCw size={13} />刷新
          </Button>
        </div>
      </div>
    </Panel>
  );
}

/** 自动化页：目前只有"主动消息"，后续可以往下加卡片。 */
export function AutomationPage() {
  return (
    <div className="page-stack">
      <header className="page-heading">
        <div>
          <span className="eyebrow">AUTOMATION</span>
          <h1>自动化</h1>
          <p>不需要人开口也会做的事。全部默认关闭，打开前先在下面看清规则。</p>
        </div>
      </header>
      <ProactiveCard />
      <Panel title="更多自动化（规划中）" subtitle="新的自动化会以同样的形式挂在下面">
        <ul className="auto-todo">
          <li><strong>记忆体检</strong>：定期找重复/过期/冲突的卡（已有子智能体，等它稳定再接进来）</li>
          <li><strong>提示词体检</strong>：把指标异常变成候选（已有，等审批流用顺）</li>
          <li><strong>到点提醒</strong>：用户说的"明天提醒我"——需要先有解析与确认</li>
        </ul>
      </Panel>
    </div>
  );
}
