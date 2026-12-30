import { useCallback, useEffect, useState } from "react";
import { Pencil, Plus, RefreshCw, Ban, RotateCcw } from "lucide-react";
import type { PresetItem, PromptUserCard, RuleItem } from "../../../api/contracts";
import { DataState } from "../../../components/DataState";
import { Modal } from "../../../components/Overlay";
import { Badge, Button, Panel } from "../../../components/ui";
import { PROFILE_SECTIONS } from "../../../labels";
import { useOperations } from "../../ops/hooks/OperationContext";
import { useProfile } from "../../profiles/hooks/useProfile";
import { listUsers } from "../../users/api";
import { getRules } from "../api";
import { useCandidates, usePresets, usePromptsOverview } from "../hooks/usePrompts";

type ScopeChoice = "user" | "global";
type CreateState = {
  open: boolean; user: string; label: string; locked: boolean; tenant: string;
};

const EMPTY_CREATE: CreateState = {
  open: false, user: "", label: "", locked: false, tenant: "default",
};

/** 一个用户的卡片：**只有数字**，规则内容在弹层里看。 */
function UserCard({ card, selected, onSelect, onOpenRules, onCreate }: {
  card: PromptUserCard;
  selected: boolean;
  onSelect: () => void;
  onOpenRules: () => void;
  onCreate: () => void;
}) {
  return (
    <article
      className={`prompt-card ${selected ? "selected" : ""}`}
      onClick={onSelect}
      role="button"
      tabIndex={0}
      onKeyDown={(event) => { if (event.key === "Enter") onSelect(); }}
    >
      <header>
        <div>
          <strong>{card.alias || card.label}</strong>
          <span className="prompt-owner">{card.label}</span>
        </div>
        <div className="button-row" onClick={(event) => event.stopPropagation()}>
          <Button size="sm" onClick={onOpenRules}>查看规则</Button>
          <Button size="sm" variant="secondary" onClick={onCreate}><Plus size={14} />新建</Button>
        </div>
      </header>
      <dl className="prompt-metrics">
        <div><dt>人格</dt><dd>{card.persona || "—"}{card.persona_overridden ? "（覆盖）" : "（默认）"}</dd></div>
        <div><dt>画像</dt><dd>{card.profile_count} 条</dd></div>
        <div><dt>补充要求</dt><dd>{card.extra_prompt_len ? "有" : "无"}</dd></div>
        <div><dt>规则</dt><dd>共 {card.rule_total} 条 ＝ 默认 {card.rule_default} + 自己 {card.rule_user}</dd></div>
      </dl>
    </article>
  );
}

function RulesModal({ card, onClose, onCreate, onChanged }: {
  card: PromptUserCard;
  onClose: () => void;
  onCreate: () => void;
  onChanged: () => void;
}) {
  const { execute, busyType } = useOperations();
  const [scope, setScope] = useState<"all" | "global" | "user">("all");
  const [query, setQuery] = useState("");
  const [rows, setRows] = useState<RuleItem[] | null>(null);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const page = await getRules(card.owner, card.tenant, scope, query.trim());
      setRows(page.items ?? []);
    } catch (reason) {
      setError(reason);
    }
  }, [card.owner, scope, query]);

  useEffect(() => {
    void load();
  }, [load]);

  async function toggle(rule: RuleItem) {
    const disabling = rule.status === "active";
    await execute(
      {
        type: disabling ? "rule.disable" : "rule.restore",
        payload: {
          key: rule.key, scope: rule.scope, owner: rule.owner_id,
          user: card.owner, tenant: card.tenant,
        },
        target: rule.key,
        reason: disabling ? "页面停用规则" : "页面恢复规则",
      },
      { confirmationName: rule.key, successMessage: disabling ? "已停用" : "已恢复" },
    ).then(() => { void load(); onChanged(); }).catch(() => undefined);
  }

  return (
    <Modal
      title={`已生效规则 · ${card.label}`}
      description="合并顺序：全局默认 → 这个用户 → 这条线；同名时后者覆盖前者。"
      width="920px"
      onClose={onClose}
    >
      <div className="rules-toolbar">
        <div className="button-row">
          {(["all", "global", "user"] as const).map((item) => (
            <button
              key={item}
              className={`chip ${scope === item ? "active" : ""}`}
              onClick={() => setScope(item)}
            >
              {item === "all" ? "全部" : item === "global" ? "默认" : "这个用户"}
            </button>
          ))}
        </div>
        <input
          className="text-input"
          value={query}
          placeholder="搜索 key 或内容"
          onChange={(event) => setQuery(event.target.value)}
        />
        <Button size="sm" onClick={() => void load()}><RefreshCw size={14} />刷新</Button>
      </div>

      <DataState
        loading={!rows && !error}
        error={error}
        empty={(rows ?? []).length === 0}
        emptyTitle="这个用户还没有规则"
        emptyDescription="点下面的「新建规则」，或用建议库一键添加。"
        onRetry={() => void load()}
      >
        <div className="rules-list">
          {(rows ?? []).map((rule) => (
            <div className="rules-row" key={`${rule.scope}-${rule.key}`}>
              <Badge tone={rule.scope === "global" ? "neutral" : "info"}>
                {rule.scope === "global" ? "默认" : "这个用户"}
              </Badge>
              <div className="rules-text">
                <strong>{rule.value}</strong>
                <small>{rule.key} · 优先级 {rule.priority}</small>
              </div>
              <Button
                size="sm"
                variant="ghost"
                loading={busyType === "rule.disable" || busyType === "rule.restore"}
                onClick={() => void toggle(rule)}
              >
                {rule.status === "active" ? <><Ban size={14} />停用</> : <><RotateCcw size={14} />恢复</>}
              </Button>
            </div>
          ))}
        </div>
      </DataState>

      <div className="modal-footer">
        <Button variant="primary" onClick={onCreate}><Plus size={15} />新建规则（仅这个用户）</Button>
      </div>
    </Modal>
  );
}

function CreateRuleDrawer({ state, presets, onClose, onSaved }: {
  state: CreateState;
  presets: PresetItem[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const { execute, busyType } = useOperations();
  const [scope, setScope] = useState<ScopeChoice>(state.locked ? "user" : "user");
  const [value, setValue] = useState("");
  const [key, setKey] = useState("");
  const [priority, setPriority] = useState(80);
  const [error, setError] = useState("");

  async function save() {
    if (!value.trim()) return;
    setError("");
    try {
      await execute(
        {
          type: "rule.add",
          payload: {
            scope: state.locked ? "user" : scope,
            user: state.user,
            key: key.trim() || undefined,
            value: value.trim(),
            priority,
            tenant: state.tenant || "default",
          },
          target: state.label,
          reason: "页面新建常驻规则",
        },
        { confirmationName: value.trim().slice(0, 20), successMessage: "规则已生效（下一轮开始）" },
      );
      onSaved();
      onClose();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存失败");
    }
  }

  return (
    <Modal
      title="新建常驻规则"
      description={state.locked
        ? `作用范围：${state.label}（从这里进来只能给这个用户加）`
        : "作用范围自己选：全局默认（所有人继承）或某个用户"}
      width="760px"
      onClose={onClose}
    >
      {!state.locked ? (
        <div className="button-row" style={{ marginBottom: 12 }}>
          <button className={`chip ${scope === "user" ? "active" : ""}`} onClick={() => setScope("user")}>
            这个用户（{state.label}）
          </button>
          <button className={`chip ${scope === "global" ? "active" : ""}`} onClick={() => setScope("global")}>
            全局默认
          </button>
        </div>
      ) : null}

      <div className="preset-groups">
        {Array.from(new Set(presets.map((item) => item.category))).map((category) => (
          <div className="preset-group" key={category}>
            <span className="preset-title">
              {presets.find((item) => item.category === category)?.category_label || category}
            </span>
            <div className="button-row">
              {presets.filter((item) => item.category === category).map((item) => (
                <button
                  key={item.id}
                  className="chip"
                  title={item.note || item.value}
                  onClick={() => setValue(item.value)}
                >
                  {item.label}
                </button>
              ))}
            </div>
          </div>
        ))}
      </div>

      <label className="field-label" style={{ marginTop: 14 }}>
        内容（点建议会自动填进来，可以再改）
        <textarea
          className="text-input textarea"
          rows={3}
          value={value}
          onChange={(event) => setValue(event.target.value)}
          placeholder="例如：以后少用句号，用空格断句"
        />
      </label>
      <div className="edit-grid">
        <label className="field-label">
          key（可留空，自动生成）
          <input className="text-input" value={key} onChange={(event) => setKey(event.target.value)} />
        </label>
        <label className="field-label">
          优先级（越大越靠后注入）
          <input
            className="text-input"
            type="number"
            value={priority}
            onChange={(event) => setPriority(Number(event.target.value) || 80)}
          />
        </label>
      </div>
      {error ? <div className="form-error">{error}</div> : null}

      <div className="modal-footer">
        <Button onClick={onClose}>取消</Button>
        <Button
          variant="primary"
          loading={busyType === "rule.add"}
          disabled={!value.trim()}
          onClick={() => void save()}
        >
          <Pencil size={15} />保存并生效
        </Button>
      </div>
    </Modal>
  );
}

/** 待审候选：子智能体只**提议**，这里才是"改"的地方。 */
function CandidatePanel() {
  const { execute, busyType } = useOperations();
  const candidates = useCandidates();

  function review(candidateId: string, accept: boolean) {
    void execute(
      {
        type: accept ? "candidate.accept" : "candidate.reject",
        payload: { candidate_id: candidateId, note: accept ? "页面接受" : "页面拒绝" },
        target: candidateId,
        reason: accept ? "提示词页接受候选" : "提示词页拒绝候选",
      },
      { confirmationName: "提示词候选", successMessage: accept ? "已接受并生效" : "已拒绝" },
    ).then(() => void candidates.refresh()).catch(() => undefined);
  }

  if (!candidates.items.length) return null;

  return (
    <Panel
      title={`待审候选（${candidates.items.length}）`}
      subtitle="子智能体只提议；接受后才写规则，下一轮生效。拒绝也会留记录。"
    >
      <div className="candidate-list">
        {candidates.items.map((item) => (
          <article className="candidate-row" key={item.candidate_id}>
            <header>
              <strong>{item.target}</strong>
              <Badge tone="warning">{item.kind === "rule_new" ? "新规则" : "改规则"}</Badge>
              <span className="candidate-evidence">{item.evidence.length} 条证据 · 置信 {Math.round(item.confidence * 100)}%</span>
            </header>
            <p className="candidate-after">{item.after_text}</p>
            {item.reason ? <p className="candidate-reason">{item.reason}</p> : null}
            <div className="button-row">
              <Button size="sm" variant="primary" loading={busyType === "candidate.accept"}
                onClick={() => review(item.candidate_id, true)}>接受</Button>
              <Button size="sm" variant="ghost" loading={busyType === "candidate.reject"}
                onClick={() => review(item.candidate_id, false)}>拒绝</Button>
            </div>
          </article>
        ))}
      </div>
    </Panel>
  );
}

/** 人格 / 画像 / 补充要求：和「常驻规则」同一个人，只是不同侧面。 */
function UserSettings({ card }: { card: PromptUserCard }) {
  const { execute, busyType } = useOperations();
  const { personas } = usePresets();
  const { profile, loading, error, refresh } = useProfile(card.owner);
  const [tab, setTab] = useState<"persona" | "profile" | "extra">("persona");
  const [extra, setExtra] = useState("");
  const [savedExtra, setSavedExtra] = useState("");
  const [section, setSection] = useState("identity");
  const [scope, setScope] = useState("user");
  const [fieldKey, setFieldKey] = useState("");
  const [fieldValue, setFieldValue] = useState("");

  useEffect(() => {
    let active = true;
    listUsers().then((page) => {
      if (!active) return;
      const row = page.items.find((item) => item.user_no === card.user_no);
      setExtra(row?.extra_prompt || "");
      setSavedExtra(row?.extra_prompt || "");
    }).catch(() => undefined);
    return () => { active = false; };
  }, [card.user_no]);

  function run(type: string, payload: Record<string, unknown>, successMessage: string) {
    void execute({ type, payload, target: card.label || card.owner, reason: "提示词页设置" }, {
      confirmationName: card.label || card.owner,
      successMessage,
    }).catch(() => undefined);
  }

  return (
    <Panel
      title={`${card.alias || card.label} · 设置`}
      subtitle="规则在「查看规则」弹层里；这里是人格、画像和补充要求。"
    >
      <div className="prompt-tabs">
        {([["persona", "人格"], ["profile", "我的画像"], ["extra", "补充要求"]] as const).map(([value, label]) => (
          <button key={value} className={`chip ${tab === value ? "active" : ""}`} onClick={() => setTab(value)}>{label}</button>
        ))}
      </div>

      {tab === "persona" ? (
        <div className="prompt-section">
          {personas.map((item) => (
            <label className="persona-row" key={item.name}>
              <input
                type="radio"
                name={`persona-${card.owner}`}
                checked={card.persona === item.name && card.persona_overridden}
                onChange={() => run("user.persona", { user: card.owner, value: item.name }, `已切到 ${item.name}`)}
              />
              <span><strong>{item.name}</strong><small>{item.summary || item.title}</small></span>
            </label>
          ))}
          <div className="button-row">
            <Button size="sm" loading={busyType === "user.persona"} onClick={() => run("user.persona", { user: card.owner, value: "" }, "已恢复全局默认")}>
              恢复全局默认（{card.persona_overridden ? "当前是覆盖" : "当前已是默认"}）
            </Button>
          </div>
        </div>
      ) : null}

      {tab === "profile" ? (
        <div className="prompt-section">
          <DataState loading={loading} error={error} empty={!profile} emptyTitle="还没有画像" onRetry={refresh}>
            {profile ? <>
              <div className="rendered-card">
                <div className="section-eyebrow">下一轮真正注入 · {profile.rendered_chars}/{profile.max_chars} 字符</div>
                <pre>{profile.rendered || "没有会注入的内容"}</pre>
              </div>
              <div className="profile-list">
                {(profile.items || []).map((item) => (
                  <article className="profile-item" key={`${item.scope}-${item.section}-${item.key}`}>
                    <div><Badge tone={item.scope === "global" ? "purple" : "neutral"}>{item.scope}</Badge><strong>{item.key}</strong><span>{PROFILE_SECTIONS[item.section] || item.section}</span></div>
                    <p>{item.value}</p>
                    <Button size="sm" variant="ghost" loading={busyType === "profile.remove"} onClick={() => run("profile.remove", { user: card.owner, section: item.section, key: item.key, scope: item.scope }, "已删除")}>删除</Button>
                  </article>
                ))}
              </div>
            </> : null}
          </DataState>
          <div className="edit-grid">
            <label className="field-label">分组<select className="text-input" value={section} onChange={(event) => setSection(event.target.value)}>{Object.entries(PROFILE_SECTIONS).map(([value, label]) => <option value={value} key={value}>{label}</option>)}</select></label>
            <label className="field-label">层级<select className="text-input" value={scope} onChange={(event) => setScope(event.target.value)}><option value="user">仅这个会话</option><option value="global">全局基线</option></select></label>
            <label className="field-label">字段<input className="text-input" value={fieldKey} onChange={(event) => setFieldKey(event.target.value)} placeholder="nickname" /></label>
            <label className="field-label field-wide">内容<textarea className="text-input textarea" rows={2} value={fieldValue} onChange={(event) => setFieldValue(event.target.value)} placeholder="写事实，不写指令" /></label>
          </div>
          <div className="button-row">
            <Button size="sm" variant="primary" loading={busyType === "profile.set"} disabled={!fieldKey.trim() || !fieldValue.trim()}
              onClick={() => { run("profile.set", { user: card.owner, section, scope, key: fieldKey.trim(), value: fieldValue }, "画像已保存"); setFieldKey(""); setFieldValue(""); void refresh(); }}>
              保存画像
            </Button>
          </div>
        </div>
      ) : null}

      {tab === "extra" ? (
        <div className="prompt-section">
          <label className="field-label">
            只对这个会话生效的补充要求
            <textarea className="text-input textarea" rows={3} value={extra} onChange={(event) => setExtra(event.target.value)} placeholder="例如：这个号是测试号，回答尽量短" />
          </label>
          <div className="button-row">
            <Button size="sm" variant="primary" loading={busyType === "user.prompt"} disabled={extra === savedExtra}
              onClick={() => { run("user.prompt", { user: card.owner, value: extra }, "补充要求已保存"); setSavedExtra(extra); }}>
              保存补充要求
            </Button>
          </div>
        </div>
      ) : null}
    </Panel>
  );
}

export function PromptsPage() {
  const overview = usePromptsOverview();
  const { presets } = usePresets();
  const [rulesUser, setRulesUser] = useState<PromptUserCard | null>(null);
  const [create, setCreate] = useState<CreateState>(EMPTY_CREATE);
  const [selectedOwner, setSelectedOwner] = useState<string>("");

  function openCreate(card?: PromptUserCard, locked = false) {
    const target = card ?? (overview.data?.users ?? [])[0];
    setCreate({
      open: true,
      user: target?.owner || "",
      label: target ? (target.alias || target.label) : "",
      tenant: target?.tenant || "default",
      locked,
    });
  }

  return (
    <div className="page-stack">
      <header className="page-heading">
        <div>
          <h1>提示词</h1>
          <p>常驻规则、人格、画像、补充要求都在这一页。主页只看概览，规则列表点开再看。</p>
        </div>
        <div className="button-row">
          <Button onClick={() => void overview.refresh()}><RefreshCw size={15} />刷新</Button>
          <Button variant="primary" onClick={() => openCreate(undefined, false)}>
            <Plus size={15} />新建规则
          </Button>
        </div>
      </header>

      <Panel
        title={`用户（${(overview.data?.users ?? []).length}）`}
        subtitle={`共 ${overview.data?.total_rules ?? 0} 条生效规则 · 默认人格 ${overview.data?.default_persona ?? "—"}`}
      >
        <DataState
          loading={overview.loading && !overview.data}
          error={overview.error}
          empty={!(overview.data?.users ?? []).length}
          emptyTitle="还没有登记用户"
          emptyDescription="服务收到第一条消息时会自动分配序号（U001…）。"
          onRetry={overview.refresh}
        >
          <div className="prompt-cards">
            {(overview.data?.users ?? []).map((card) => (
              <UserCard
                key={card.owner}
                card={card}
                selected={(selectedOwner || (overview.data?.users ?? [])[0]?.owner) === card.owner}
                onSelect={() => setSelectedOwner(card.owner)}
                onOpenRules={() => setRulesUser(card)}
                onCreate={() => openCreate(card, true)}
              />
            ))}
          </div>
        </DataState>
      </Panel>

      <CandidatePanel />

      {(() => {
        const users = overview.data?.users ?? [];
        const active = users.find((item) => item.owner === selectedOwner) || users[0];
        return active ? <UserSettings card={active} /> : null;
      })()}

      {rulesUser ? (
        <RulesModal
          card={rulesUser}
          onClose={() => setRulesUser(null)}
          onCreate={() => openCreate(rulesUser, true)}
          onChanged={() => void overview.refresh()}
        />
      ) : null}

      {create.open ? (
        <CreateRuleDrawer
          state={create}
          presets={presets}
          onClose={() => setCreate(EMPTY_CREATE)}
          onSaved={() => void overview.refresh()}
        />
      ) : null}
    </div>
  );
}
