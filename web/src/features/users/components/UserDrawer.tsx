import { Ban, Plus, RotateCcw, Save, ShieldAlert, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import type { MuteEntry, UserRow } from "../../../api/contracts";
import { Drawer } from "../../../components/Overlay";
import { DataState } from "../../../components/DataState";
import { JsonView } from "../../../components/JsonView";
import { Badge, Button, CopyButton, KeyValue } from "../../../components/ui";
import { chatKind, formatDateTime, userNumber } from "../../../format";
import { labelOf, PROFILE_SECTIONS } from "../../../labels";
import { useOperations } from "../../ops/hooks/OperationContext";
import { useProfile } from "../../profiles/hooks/useProfile";

const MUTE_REASONS = ["辱骂", "越界", "测试号", "误触发", "其他"];

export function UserDrawer({ user, muted, onClose }: { user: UserRow; muted?: MuteEntry; onClose: () => void }) {
  const number = userNumber(user.user_no);
  const { execute, busyType } = useOperations();
  const { profile, loading, error, refresh } = useProfile(number);
  const [alias, setAlias] = useState(user.alias);
  const [persona, setPersona] = useState(user.persona);
  const [extraPrompt, setExtraPrompt] = useState(user.extra_prompt);
  const [muteReason, setMuteReason] = useState(MUTE_REASONS[0]);
  const [muteDays, setMuteDays] = useState("");
  const [section, setSection] = useState("identity");
  const [scope, setScope] = useState("user");
  const [profileKey, setProfileKey] = useState("");
  const [profileValue, setProfileValue] = useState("");
  const [threadId, setThreadId] = useState("");

  useEffect(() => {
    setAlias(user.alias);
    setPersona(user.persona);
    setExtraPrompt(user.extra_prompt);
  }, [user]);

  function run(type: string, payload: Record<string, unknown>, successMessage: string) {
    void execute({ type, payload, target: user.label || number, reason: "管理页用户设置" }, {
      confirmationName: user.label || number,
      successMessage,
    }).catch(() => undefined);
  }

  function addProfile() {
    const payload: Record<string, unknown> = { user: number, section, key: profileKey.trim(), value: profileValue, scope };
    if (scope === "thread") payload.thread_id = threadId.trim();
    run("profile.set", payload, "画像已保存");
  }

  return (
    <Drawer title={<span>{user.label || number}</span>} subtitle={<code>{user.chat_id}</code>} onClose={onClose} wide>
      <div className="user-detail">
        <section className="user-hero">
          <div className="avatar">{number.slice(-2)}</div>
          <div><Badge tone="info">{chatKind(user.chat_id)}</Badge>{muted ? <Badge tone="danger" dot>已停服</Badge> : <Badge tone="success" dot>服务中</Badge>}<h3>{user.alias || "未命名会话"}</h3><p>人格 {user.persona || "全局默认"} · 更新于 {formatDateTime(user.updated_at)}</p></div>
        </section>
        <section className="detail-section">
          <h3>基础设置</h3>
          <dl className="key-value-grid"><KeyValue label="序号" value={number} mono /><KeyValue label="类型" value={chatKind(user.chat_id)} /><KeyValue label="创建时间" value={formatDateTime(user.created_at, true)} /><KeyValue label="停服到期" value={muted?.until ? formatDateTime(muted.until, true) : muted ? "永久" : "—"} /></dl>
          <div className="edit-grid">
            <label className="field-label">备注名<input className="text-input" value={alias} onChange={(event) => setAlias(event.target.value)} /></label>
            <label className="field-label">人格（留空继承全局）<input className="text-input" value={persona} onChange={(event) => setPersona(event.target.value)} placeholder="blue_fish" /></label>
            <label className="field-label field-wide">补充要求<textarea className="text-input textarea" value={extraPrompt} onChange={(event) => setExtraPrompt(event.target.value)} placeholder="只对这个会话生效，例如：这个号是测试号，回答尽量短" /></label>
          </div>
          <div className="button-row">
            <Button size="sm" loading={busyType === "user.alias"} disabled={alias === user.alias} onClick={() => run("user.alias", { user: number, value: alias }, "备注名已保存")}><Save size={14} />保存备注</Button>
            <Button size="sm" loading={busyType === "user.persona"} disabled={persona === user.persona} onClick={() => run("user.persona", { user: number, value: persona }, "人格已保存")}><Save size={14} />保存人格</Button>
            <Button size="sm" loading={busyType === "user.prompt"} disabled={extraPrompt === user.extra_prompt} onClick={() => run("user.prompt", { user: number, value: extraPrompt }, "补充要求已保存")}><Save size={14} />保存要求</Button>
          </div>
        </section>
        <section className="detail-section">
          <h3>{muted ? "恢复服务" : "停服"}</h3>
          {muted ? <div className="reason-box"><strong>当前停服原因</strong><p>{muted.reason || "未填写"} · {muted.until ? `至 ${formatDateTime(muted.until, true)}` : "永久"}</p><Button variant="primary" loading={busyType === "mute.remove"} onClick={() => run("mute.remove", { chat_id: user.chat_id }, "已恢复服务")}><RotateCcw size={15} />恢复这个会话</Button></div> : <div className="mute-form">
            <label className="field-label">原因<select className="text-input" value={muteReason} onChange={(event) => setMuteReason(event.target.value)}>{MUTE_REASONS.map((item) => <option key={item}>{item}</option>)}</select></label>
            <label className="field-label">天数（空 = 永久）<input className="text-input" type="number" min="1" value={muteDays} onChange={(event) => setMuteDays(event.target.value)} /></label>
            <Button variant="danger" loading={busyType === "mute.add"} onClick={() => run("mute.add", { chat_id: user.chat_id, reason: muteReason, ...(muteDays ? { until: new Date(Date.now() + Number(muteDays) * 86_400_000).toISOString() } : {}) }, "已停服")}><Ban size={15} />停服这个会话</Button>
            <p className="field-help"><ShieldAlert size={14} />私聊只影响这个私聊；群聊会影响整个群。</p>
          </div>}
        </section>
        <section className="detail-section">
          <h3>画像事实 <small>真正注入模型的只有下方 rendered 文本</small></h3>
          <DataState loading={loading} error={error} empty={!profile} emptyTitle="还没有画像数据" onRetry={refresh}>
            {profile ? <>
              <div className="rendered-card"><div className="section-eyebrow">下一轮注入 · {profile.rendered_chars}/{profile.max_chars} 字符</div><pre>{profile.rendered || "没有会注入的内容"}</pre><CopyButton text={profile.rendered || ""} /></div>
              <div className="profile-list">{(profile.items || []).map((item) => <article className="profile-item" key={`${item.scope}-${item.section}-${item.key}`}>
                <div><Badge tone={item.scope === "global" ? "purple" : item.scope === "thread" ? "info" : "neutral"}>{item.scope}</Badge><strong>{item.key}</strong><span>{labelOf(PROFILE_SECTIONS, item.section)}</span></div>
                <p>{item.value || <em>显式清空，不再继承</em>}</p>
                <footer>{item.locked ? "锁定 · " : ""}{item.source} · {formatDateTime(item.updated_at)}</footer>
                <Button size="sm" variant="ghost" loading={busyType === "profile.remove"} onClick={() => run("profile.remove", { user: number, section: item.section, key: item.key, scope: item.scope, ...(item.scope === "thread" && profile.thread_id ? { thread_id: profile.thread_id } : {}) }, "画像条目已删除")}><Trash2 size={14} />删除</Button>
              </article>)}</div>
            </> : null}
          </DataState>
        </section>
        <section className="detail-section">
          <h3><Plus size={16} />新增画像条目</h3>
          <div className="edit-grid profile-editor">
            <label className="field-label">分组<select className="text-input" value={section} onChange={(event) => setSection(event.target.value)}>{Object.entries(PROFILE_SECTIONS).map(([value, label]) => <option value={value} key={value}>{label}</option>)}</select></label>
            <label className="field-label">层级<select className="text-input" value={scope} onChange={(event) => setScope(event.target.value)}><option value="user">仅当前会话</option><option value="global">全局基线</option><option value="thread">指定话题线</option></select></label>
            <label className="field-label">字段<input className="text-input" value={profileKey} onChange={(event) => setProfileKey(event.target.value)} placeholder="nickname" /></label>
            {scope === "thread" ? <label className="field-label">话题线 ID<input className="text-input" value={threadId} onChange={(event) => setThreadId(event.target.value)} /></label> : null}
            <label className="field-label field-wide">内容<textarea className="text-input textarea" value={profileValue} onChange={(event) => setProfileValue(event.target.value)} placeholder="写事实，不写指令；空值表示显式清空继承" /></label>
          </div>
          <div className="button-row"><Button variant="primary" loading={busyType === "profile.set"} disabled={!profileKey.trim()} onClick={addProfile}><Save size={14} />预检并保存</Button><span className="field-help">危险操作会先展示 before / after，确认的是同一条预检。</span></div>
        </section>
        <section className="detail-section"><h3>原始记录</h3><JsonView value={user} /></section>
      </div>
    </Drawer>
  );
}
