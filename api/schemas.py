"""管理 API 的请求/响应模型（Pydantic）。

## 为什么单独一个文件

Kimi 的需求 §15.1 要求"**唯一生成链**"：后端声明一次 Schema → `/openapi.json` →
前端生成 types。所以页面上出现的每个字段都必须在这里有类型，
**不允许用裸 `dict` 当契约**。

## 命名约定

- 数据库字段**照抄**原名（`trace_id`、`bubble_count`、`ref_bits`…），不另起名字；
- 页面专用的派生字段加前缀说清楚（如 `label`）；
- 可空与缺省是两回事：模型里 `str | None` 表示"可能是 null"，
  没给默认值表示"必须有"，`= ""` 表示"可能缺省，缺省即空串"。
"""

from __future__ import annotations

from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class ErrorBody(BaseModel):
    """统一错误结构（HTTP 状态码同时正确使用，不是全部 200）。"""

    code: str = Field(description="稳定的机器码，如 not_found / unauthorized / busy")
    message: str
    request_id: str = ""
    details: dict[str, Any] | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class Page(BaseModel, Generic[T]):
    """游标分页：`items` + `next_cursor`（没有下一页时为 null）。"""

    items: list[T]
    next_cursor: str | None = None


class Health(BaseModel):
    ok: bool
    version: str
    time: str


class ServiceStatus(BaseModel):
    ok: bool
    alive: bool
    directory: str | None = None
    state: str | None = None
    pid: int | None = None
    persona: str | None = None
    started_at: str | None = None
    updated_at: str | None = None
    stats: dict[str, Any] | None = None


class HandlerInfo(BaseModel):
    type: str
    label: str
    requires: list[str]
    danger: bool
    long: bool
    lock_scope: str
    notes: str = ""


class TraceSummary(BaseModel):
    """列表页用：**不含大块**（prompt/检索/配置）。"""

    trace_id: str
    chat_id: str
    session_id: str = ""
    thread_id: str = ""
    started_at: str
    finished_at: str | None = None
    status: str
    stage: str = ""
    error: str = ""
    input_text: str = ""
    reply_text: str = ""
    bubble_count: int = 0
    latency_ms: float | None = None
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    confidence: str = ""
    source_layer: str = ""
    memory_route: str = ""
    memory_route_reason: str = ""
    route_signal: str = ""
    route_why: str = ""
    persona: str = ""
    extra_prompt: str = ""
    git_version: str = ""
    tenant: str = ""


class ProactiveConfigItem(BaseModel):
    """一个主动消息配置项（带继承来源）。"""

    key: str
    value: str
    source: str = Field(description="default / global / user")
    scope: str = "default"


class ProactiveState(BaseModel):
    """一个会话的主动消息状态。"""

    chat_id: str
    owner_id: str = ""
    base_at: str = ""
    target_at: str = ""
    next_due_at: str = ""
    last_user_at: str = ""
    last_send_at: str = ""
    unanswered: int = 0
    today_count: int = 0
    busy: bool = False
    busy_until: str = ""
    paused_until: str = ""
    note: str = ""
    updated_at: str = ""


class ProactiveEvent(BaseModel):
    event_id: str
    chat_id: str
    kind: str
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""


class ProactiveView(BaseModel):
    enabled: bool = False
    config: list[ProactiveConfigItem] = Field(default_factory=list)
    states: list[ProactiveState] = Field(default_factory=list)
    events: list[ProactiveEvent] = Field(default_factory=list)


class PromptCandidate(BaseModel):
    """一条提示词候选：子智能体写、人审后才生效。"""

    candidate_id: str
    kind: str = Field(description="rule_new / rule_update")
    target: str
    before_text: str = ""
    after_text: str
    reason: str = ""
    evidence: list[str] = Field(default_factory=list, description="证据 trace_id")
    confidence: float = 0.5
    status: str = Field(default="pending", description="pending/accepted/rejected")
    run_id: str = ""
    reviewed_by: str = ""
    review_note: str = ""
    reviewed_at: str | None = None
    created_at: str = ""


class AgentRow(BaseModel):
    """一个子智能体（后台任务执行者）。默认停用。"""

    name: str
    label: str = ""
    kind: str = Field(default="scan", description="scan（确定性扫描）/ llm（有界循环）")
    enabled: bool = False
    trigger: str = "manual"
    max_rounds: int = 3
    max_calls: int = 5
    timeout_s: int = 120
    tools: list[str] = Field(default_factory=list)
    updated_at: str = ""
    last_run: "AgentRun | None" = None


class AgentRun(BaseModel):
    run_id: str
    agent: str
    status: str = Field(description="ok/failed/skipped/budget_exceeded/running")
    trigger: str = "manual"
    tenant: str = ""
    tokens: int = 0
    cost_note: str = ""
    error: str = ""
    created_at: str = ""
    finished_at: str | None = None
    output: dict[str, Any] = Field(default_factory=dict)


class TenantInfo(BaseModel):
    """一个会话库（一个 chat = 一个租户）。"""

    name: str
    db: str = ""
    trace_count: int = 0
    last_trace_at: str = ""


class TraceBlobs(BaseModel):
    """详情页才加载的大块。缺块时给空值，页面要能显示"这一块没采集到"。"""

    prompt: list[dict[str, Any]] = Field(default_factory=list)
    retrieval: list[dict[str, Any]] = Field(default_factory=list)
    working_set: str = ""
    config: dict[str, Any] = Field(default_factory=dict)
    trim: dict[str, Any] = Field(default_factory=dict)
    bubbles: list[str] = Field(default_factory=list)


class TraceDetail(TraceSummary):
    """单轮详情。

    **默认只返回汇总 + 各块的元信息**（大小/条数），不返回大块正文 ——
    prompt 可能几 MB，一次全拉会让详情页卡住。
    要正文就带 `?include=prompt,retrieval` 或单独取 `/traces/{id}/blobs/{name}`。
    """

    blobs: TraceBlobs | None = None
    blob_meta: dict[str, int] = Field(
        default_factory=dict,
        description="各块的大小/条数（如 prompt_messages / prompt_chars / retrieval_hits）",
    )
    included: list[str] = Field(default_factory=list, description="这次实际返回了哪些大块")


class TraceBlob(BaseModel):
    name: str
    value: Any = None


class OpConfirm(BaseModel):
    """确认一次 dry-run 的结果（必须带原预检的指纹）。"""

    preview_hash: str = Field(description="dry-run 返回的 preview_hash，原样回传")


class UserRow(BaseModel):
    user_no: int
    chat_id: str
    alias: str = ""
    persona: str = ""
    extra_prompt: str = ""
    note: str = ""
    created_at: str = ""
    updated_at: str = ""
    label: str = ""


class MuteEntry(BaseModel):
    chat_id: str
    reason: str = ""
    until: str | None = None
    at: str = ""


class RuleRow(BaseModel):
    key: str
    value: str
    scope: str = ""
    owner_id: str = ""
    priority: int = 0
    status: str = ""


class KeyRow(BaseModel):
    """LLM API Key 登记行。API 只返回掩码，不回显明文。"""

    key_id: str
    label: str
    provider: str = "deepseek"
    base_url: str = ""
    masked: str
    active: bool = False
    note: str = ""
    created_at: str = ""
    updated_at: str = ""


class KeyCurrent(BaseModel):
    masked: str
    label: str
    source: str = Field(description="key_store / env / none")



class PromptUserCard(BaseModel):
    """提示词主页的一张卡片：**只有数字**，规则内容在弹层里看。"""

    user_no: int
    owner: str
    chat_id: str = ""
    tenant: str = ""
    alias: str = ""
    label: str = ""
    persona: str = ""
    persona_overridden: bool = False
    rule_total: int = 0
    rule_default: int = 0
    rule_user: int = 0
    profile_count: int = 0
    extra_prompt_len: int = 0
    updated_at: str = ""


class PromptOverview(BaseModel):
    users: list[PromptUserCard] = Field(default_factory=list)
    default_persona: str = ""
    total_rules: int = 0


class RuleItem(BaseModel):
    key: str
    value: str
    scope: str = Field(description="global（默认）/ user（这个用户）/ thread（这条线）")
    owner_id: str = ""
    status: str = "active"
    priority: int = 50
    origin: str = Field(default="", description="base（内置）/ user（人工）/ auto（对话抽出）")
    updated_at: str = ""


class RulePage(BaseModel):
    user: str = ""
    owner: str = ""
    items: list[RuleItem] = Field(default_factory=list)
    next_cursor: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)


class PresetItem(BaseModel):
    id: str
    category: str
    category_label: str = ""
    label: str
    value: str
    note: str = ""


class PersonaItem(BaseModel):
    name: str
    title: str = ""
    summary: str = ""


class ToolRow(BaseModel):
    """一个内置工具（默认列表）在**当前用户**下的生效状态。"""

    name: str
    label: str
    description: str = ""
    default_enabled: bool = False
    enabled: bool = False
    scope: str = Field(default="", description="这一层的覆盖赢了：global/user/thread；空=用内置默认")
    owner: str = ""
    config: dict[str, Any] = Field(default_factory=dict)
    cost_note: str = ""


class ToolOverride(BaseModel):
    scope: str
    owner: str = ""
    tool: str
    enabled: bool
    config: dict[str, Any] = Field(default_factory=dict)
    note: str = ""
    updated_at: str = ""


class McpServer(BaseModel):
    name: str
    label: str = ""
    transport: str = "stdio"
    command: str = ""
    args: list[str] = Field(default_factory=list)
    url: str = ""
    enabled: bool = False
    note: str = ""
    created_at: str = ""
    updated_at: str = ""


class ToolsView(BaseModel):
    user: str = ""
    owner: str = ""
    thread_id: str = ""
    items: list[ToolRow] = Field(default_factory=list)
    overrides: list[ToolOverride] = Field(default_factory=list)
    mcp: list[McpServer] = Field(default_factory=list)


class LogLine(BaseModel):
    line_no: int
    time: str = ""
    level: str = "info"
    text: str
    focus: bool = False


class LogSource(BaseModel):
    source: str
    label: str
    note: str = ""
    available: bool = False
    file: str = ""
    size: int = 0


class LogView(BaseModel):
    source: str
    file: str = ""
    total: int = 0
    available: bool = True
    items: list[LogLine] = Field(default_factory=list)
    sources: list[LogSource] = Field(default_factory=list)


class ProfileRow(BaseModel):
    """一条画像（合并后的有效值，带它来自哪一层）。"""

    scope: str = Field(description="global / user / thread —— 这层赢了，所以页面能显示继承来源")
    owner: str = ""
    section: str = Field(description="identity / preference / context")
    key: str
    value: str
    source: str = Field(default="human", description="human / auto")
    locked: bool = False
    confidence: float = 1.0
    source_refs: str = ""
    updated_at: str = ""


class ProfileView(BaseModel):
    user: str = Field(description="U003 或完整 chat_id")
    owner: str = Field(description="内部用的 owner（U003）")
    thread_id: str = ""
    items: list[ProfileRow] = Field(default_factory=list)
    rendered: str = Field(default="", description="下一轮会注入的画像块原文")
    rendered_chars: int = 0
    max_chars: int = 400


class OpSubmit(BaseModel):
    """提交一个写操作。**危险操作请先 `dry_run=true`**。"""

    type: str = Field(description="必须是 GET /api/v1/handlers 里列出的 type")
    payload: dict[str, Any] = Field(default_factory=dict)
    target: str = ""
    reason: str = ""
    dry_run: bool = False
    idempotency_key: str | None = Field(
        default=None,
        description="幂等键：同键同内容返回原操作；同键不同内容返回 409",
    )
    confirm_of: str | None = Field(
        default=None,
        description="要确认的 dry-run 操作号（带它时不再新建操作，直接执行那一条）",
    )
    preview_hash: str | None = Field(
        default=None,
        description="dry-run 返回的 preview_hash；和 confirm_of 一起用",
    )


class Operation(BaseModel):
    operation_id: str
    op_type: str
    target: str = ""
    requested_by: str = ""
    reason: str = ""
    status: str
    stage: str = ""
    error: str = ""
    dry_run: bool = False
    preview_hash: str = ""
    expires_at: str | None = None
    confirmed_at: str | None = None
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    payload: dict[str, Any] | None = None
    before: Any = None
    after: Any = None
    result: Any = None


class PaginationQuery(BaseModel):
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = None


SortOrder = Literal["desc"]
