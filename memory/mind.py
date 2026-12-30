"""记忆层的对外接口（给宿主用的那个"标准接口"）。

规格依据：设计原则 1「**记忆层与宿主解耦**：`memory/` 不依赖任何 Agent 框架，
只暴露标准接口 —— 这是"通用记忆层"定位的根基」（ARCHITECTURE §1）

所以这个文件的作用是：**定义宿主看到的东西，并规定它不许看到什么。**

    ┌──────────────┐   只通过 Mind 协议    ┌────────────────────┐
    │ 宿主（飞书机器人 │ ◀──────────────────▶ │ SCML 记忆层         │
    │  / CLI / 别的） │   remember/recall/   │ （LogStore + 检索） │
    └──────────────┘    answer/on_session_end└────────────────────┘

宿主**不应该**知道：SQLite、embedding、langgraph、DeepSeek、FEATURE_* 开关。
换掉其中任何一个，宿主代码都不该改一行。

⚠️ 关于签名（CODING_STANDARDS §六.4 的真实事故）：
    `@runtime_checkable` 的 isinstance **只看方法在不在，不看签名**。
    一个缺失的参数能让宿主的每一条回复都抛异常、一条都发不出去。
    所以这里提供 `check_mind_conformance()`，用 `inspect.signature` 逐字比对协议与实现。
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(slots=True, kw_only=True)
class RecallHit:
    """一条召回结果。宿主能看到的记忆长这样 —— 就这些字段，不给原始记录。"""

    content: str
    score: float
    when_text: str = ""      # "3 小时前"这种人话，宿主可以直接展示
    layer: str = "log"       # log / condensed
    memory_id: str = ""


@dataclass(slots=True, kw_only=True)
class Answer:
    """一次回答的完整结果。"""

    reply: str
    session_id: str
    hits: list[RecallHit] = field(default_factory=list)
    confidence: str = "high"       # high / mid / low
    memory_ids: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    # ★ 2026-10-27 逐轮追踪（管理页面的诊断功能要用）：
    #   `prompt_messages` 是**当时真正发给模型的那份 messages**（不是事后重拼）；
    #   `retrieved_raw` 带分数分解，页面要能拆开看。
    prompt_messages: list[dict[str, Any]] = field(default_factory=list)
    retrieved_raw: list[dict[str, Any]] = field(default_factory=list)
    persona: str = ""
    extra_prompt: str = ""
    working_set_block: str = ""
    # 这一轮的追踪 id（宿主发完回复后用它补写"实际发出了什么"）
    trace_id: str = ""


@dataclass(slots=True, kw_only=True)
class MemoryContext:
    """新会话开场要注入的东西（规格 P6：注入该用户浓缩画像作开场上下文）。

    M1 阶段还没有浓缩层，所以内容为空；**接口先立在这里**，
    等 M2 的浓缩层与用户习惯手册落地后直接往里填，宿主不用改。
    """

    profile_snippets: list[str] = field(default_factory=list)
    recent_highlights: list[str] = field(default_factory=list)
    philosophy_notes: list[str] = field(default_factory=list)
    # 原理举例教材（用户 2026-10-14 要求："先加哲学，然后举一个下辖的经验"）。
    #
    # ⚠️ 与 `philosophy_notes` 的区别：
    #     `philosophy_notes` = **沟通原则**（"不要说教"这类 L2 行为默认值）
    #     `teaching_block`   = **做法级原理 + 跨域实例**（"扬长避短"配军事/数学两个例子）
    #     两者内容和用途都不同，别混用。
    #
    # ⚠️ 只在**对话前期**注入（`as_prompt_block(enable_teaching=True)`），
    #     之后关掉 —— 用户明确要求"后续不再加入，因为会额外占用上下文"。
    teaching_block: str = ""

    @property
    def is_empty(self) -> bool:
        return not (
            self.profile_snippets or self.recent_highlights
            or self.philosophy_notes or self.teaching_block
        )

    def as_prompt_block(self, *, enable_teaching: bool = True) -> str:
        """拼成可注入提示词的一段文本。空的时候返回空串（别塞一段空标题进去）。

        `enable_teaching`：**对话前期传 True，后期传 False** ——
        教材是"教它怎么用"的，用户要求只在前期出现（省上下文）。
        默认 True 是为了让不传的人拿到完整内容（保守：宁可多给）。
        """
        parts: list[str] = []
        if self.profile_snippets:
            parts.append("【关于你】\n" + "\n".join(f"- {s}" for s in self.profile_snippets))
        if self.recent_highlights:
            parts.append("【最近的事】\n" + "\n".join(f"- {s}" for s in self.recent_highlights))
        if self.philosophy_notes:
            parts.append("【沟通原则】\n" + "\n".join(f"- {s}" for s in self.philosophy_notes))
        if enable_teaching and self.teaching_block:
            parts.append(self.teaching_block)
        return "\n\n".join(parts)


@runtime_checkable
class Mind(Protocol):
    """记忆层标准接口。宿主只认这个。"""

    name: str

    def remember(
        self,
        text: str,
        *,
        session_id: str,
        kind: str = "user_msg",
        domain: str | None = None,
        importance: float | None = None,
    ) -> str:
        """写一条记忆，返回记忆 id。

        `kind` 用日志层的类型：user_msg / assistant_msg / reflection / observation / seed。
        （lesson / bridge 属浓缩层，走巩固流程产生，不由宿主直接写。）
        """
        ...

    def recall(
        self,
        query: str,
        *,
        session_id: str | None = None,
        top_k: int | None = None,
        exclude_ids: set[str] | list[str] | None = None,
    ) -> list[RecallHit]:
        """按加权公式召回。`session_id` 只作标注，**记忆是跨会话共享的**（§3.1 跨会话 P6）。"""
        ...

    def answer(
        self,
        text: str,
        *,
        session_id: str,
        history: list[dict[str, str]] | None = None,
        recall_top_k: int | None = None,
        thread_id: str | None = None,
        chat_id: str | None = None,
    ) -> Answer:
        """召回 + 生成回答。宿主调这一个方法就能完成一轮对话。

        `chat_id`：**哪个聊天窗口**（2026-10-25 加）。会话（session）回答"这段对话
        从哪天开始"，而"这人手上同时有哪几条线"是按窗口算的 —— 回顾型问题
        （"我最近在忙什么"）要摊开这个窗口的工作集，所以记忆层需要它。
        不传 = 不做工作集展开（老宿主不受影响）。
        """
        ...

    def note_sent(
        self, trace_id: str, bubbles: list[str] | None = None,
        *, status: str = "ok", stage: str = "",
    ) -> bool:
        """宿主发完回复后，把"**实际发出去的气泡**"补进这一轮的追踪。

        为什么要有这个方法：生成是记忆层的事、发送是宿主的事。
        两边都不能替对方编 —— 所以一个先记录"生成了什么"，一个后补"发出什么"。
        追踪失败**不许抛**（它是旁路）。
        """
        ...

    def on_session_end(self, *, session_id: str) -> dict[str, Any]:
        """会话结束钩子（规格 P6）。

        M1 是占位；M2 会在这里触发**窗口内提取**（见 巩固与并发架构.md 第二节路径 A）。
        规则：这个钩子**不许阻塞、不许抛异常**——它是收尾通知，不是关键路径。
        """
        ...

    def open_context(self, *, session_id: str) -> MemoryContext:
        """新会话开场上下文（P6）。M1 返回空；M2 填浓缩画像 + 用户习惯。"""
        ...


def check_mind_conformance(mind: Mind) -> list[str]:
    """逐字比对协议与实现的签名，返回不一致的地方（空列表 = 一致）。

    为什么不能只用 isinstance：见模块 docstring。
    """
    problems: list[str] = []
    for method_name in ("remember", "recall", "answer", "on_session_end", "open_context"):
        expected = inspect.signature(getattr(Mind, method_name))
        impl = getattr(type(mind), method_name, None)
        if impl is None:
            problems.append(f"{type(mind).__name__} 缺方法 {method_name}")
            continue
        actual = inspect.signature(impl)
        if list(expected.parameters) != list(actual.parameters):
            problems.append(
                f"{type(mind).__name__}.{method_name} 参数不一致："
                f"协议 {list(expected.parameters)} vs 实现 {list(actual.parameters)}"
            )
        if expected.return_annotation != actual.return_annotation:
            # 返回标注不一致通常是漏了 -> Answer 之类，宿主按协议取值会 AttributeError
            problems.append(
                f"{type(mind).__name__}.{method_name} 返回标注不一致："
                f"{expected.return_annotation} vs {actual.return_annotation}"
            )
    return problems
