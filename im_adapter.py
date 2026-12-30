"""IM（飞书等聊天机器人）接入层。

设计目标（用户 2026-10-14 要求）：
> "你还要预留接口给我的这个飞书聊天机器人，方便我后续联调接入"

**它怎么接**：`dbot/feishu.py` 的 `FeishuClient` 已经做好了平台抽象 —— 
`client.on_message = <回调>`，回调收到一个中立的 `IncomingMessage`。
所以这里只要提供一个**签名匹配的回调**，学习机器人那边**不用改架构**。

    StudyBot 里加一行：
        from im_adapter import build_feishu_handler
        client.on_message = build_feishu_handler(mind, client)

**刻意不 import dbot**：用鸭子类型对接（协议见下）。
理由：`dbot` 和 `scml` 是两个独立项目，互相 import 会把两个项目的依赖和版本绑死；
而且那样这个文件就没法独立测试了。

---

## 并发说明（用户要求"最次三个进程并发"）

一个**进程**就是一个 `FeishuClient` + 一个 `mind`。要三路并发就开三个进程，
各自连同一个 SQLite 库（WAL 模式，见 巩固与并发架构.md）。

实测（本机）：
    · 一个持有嵌入模型的进程 ≈ **493 MB**
    · 3 个进程 ≈ **1.48 GB**（可用内存的 21%）→ 可行
    · 每进程模型冷启动 ≈ **15 秒**（只付一次，所以进程要常驻，不要每请求起一个）
"""

from __future__ import annotations

import json
import inspect
import random
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from console_io import force_utf8_stdout
from memory.mind import Mind

import config


@runtime_checkable
class Platform(Protocol):
    """宿主平台需要提供的能力。

    与 `deepseek-study-bot/dbot/platform.py` 的 Platform 协议**同形**，
    但这里是独立声明的 —— 同形是有意的（可以无缝对接），
    独立是必要的（两个项目不能互相 import）。
    """

    name: str

    def send_text(
        self,
        chat_id: str,
        text: str,
        reply_to: str | None = ...,
        buttons: list[list[dict[str, str]]] | None = ...,
        title: str = ...,
        quote: bool = ...,
    ) -> str | None: ...

    def update_card(
        self,
        message_id: str,
        text: str,
        buttons: list[list[dict[str, str]]] | None = ...,
    ) -> bool: ...


# ------------------------------------------------------------------ 会话注册表

@dataclass
class SessionState:
    """一个聊天会话在内存里的状态。"""

    session_id: str
    history: list[dict[str, str]] = field(default_factory=list)
    turns: int = 0
    # T2.8 定时巩固用：最后一次说话 / 最后一次尝试巩固的时间
    last_active_at: float = field(default_factory=time.time)
    last_consolidated_at: float = 0.0
    # 用户明确要求"只发一个气泡"后，接下来几轮沿用（不要嘴上答应、下轮又三段）
    bubble_cap: int | None = None
    bubble_cap_turns: int = 0
    # ★ P1-6：**每个 chat 一把自己的锁**。
    #
    # 为什么需要它（外部审查提出，我复核成立）：
    #   `handle_message` 原来的锁只护住"读 history"这一步，`mind.answer()` 在**锁外**。
    #   同一个 chat 的两条消息并发到达时：
    #     · 两个线程读到**同一份** history（彼此都看不到对方那句话）
    #     · 两个 `mind.answer()` 并发跑，回复顺序与提问顺序可能不一致
    #     · 最后 `append` 的顺序也可能交错（历史变成"用户A/用户B/助手B/助手A"）
    #   对聊天机器人来说就是"答非所问 + 忘掉刚说的话"。
    #
    # 为什么是 **per-chat** 而不是一把全局锁：
    #   `verify_interfaces.py` 的第 6 节要求"多个会话**真并发**"（用户明确说过
    #   最次三个进程并发、出题时不能宕机）。全局锁会把不同用户也串起来 ——
    #   那是把已经工作的并发能力搞坏（同"别在 SQLite 之上再加锁"那条经验）。
    #
    # 用 `RLock` 而不是 `Lock`：`handle_message` 里 `_answer_locked` 与 `append`
    # 都在同一线程内、同一把锁下，重入更安全（也不用担心以后加辅助方法时自锁死）。
    lock: "threading.RLock" = field(default_factory=threading.RLock, repr=False)


class SessionRegistry:
    """把"聊天窗口"映射到"记忆层会话"。

    为什么要这一层：记忆层自己不替宿主管会话历史（`Mind` 协议里 history 是宿主传进来的），
    因为"历史留多长""要不要落盘"是宿主的产品决策，不是记忆机制的决策。

    **一个 chat_id = 一个 session_id**：飞书里一个私聊/群聊就是一个窗口，
    里面的对话天然是连续的。
    """

    def __init__(
        self,
        max_history_messages: int | None = None,
        prefix: str = "im",
        state_path: str | Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, SessionState] = {}
        if max_history_messages is None:
            import config as _config

            max_history_messages = int(_config.SESSION_HISTORY_MAX_MESSAGES)
        self.max_history_messages = int(max_history_messages)
        self.prefix = prefix
        self.state_path = Path(state_path) if state_path else None
        self._load()

    def _new_session_id(self) -> str:
        # 审计 P0-1：不能用“消息条数”推导 ID；UUID 才能保证重启/多次 /new 不碰。
        return f"{self.prefix}-{uuid.uuid4().hex}"

    def _load(self) -> None:
        if self.state_path is None or not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            for chat_id, item in (data.get("chats") or {}).items():
                sid = str(item.get("session_id") or "").strip()
                if sid:
                    self._sessions[str(chat_id)] = SessionState(
                        session_id=sid,
                        turns=max(0, int(item.get("turns") or 0)),
                    )
        except (OSError, ValueError, TypeError):
            # 状态文件坏了不能阻止服务启动；宁可新开 session，也不静默复用脏 ID。
            self._sessions = {}

    def _save(self) -> None:
        if self.state_path is None:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "chats": {
                    chat_id: {
                        "session_id": state.session_id,
                        "turns": int(state.turns),
                    }
                    for chat_id, state in self._sessions.items()
                }
            }
            tmp = self.state_path.with_name(
                f".{self.state_path.name}.{uuid.uuid4().hex}.tmp"
            )
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            # 记忆层不替宿主管磁盘；写不了只影响“重启恢复”，不能影响回复。
            pass

    def get(self, chat_id: str) -> SessionState:
        with self._lock:
            state = self._sessions.get(chat_id)
            if state is None:
                state = SessionState(session_id=self._new_session_id())
                self._sessions[chat_id] = state
                self._save()
            return state

    def append(self, chat_id: str, role: str, content: str) -> None:
        """追加一轮对话，并裁到上限。

        裁掉最旧的是必要的：不裁的话历史会无限增长，
        既挤爆 prompt，又会触发用户抱怨过的"上下文太长就出错"（用户习惯手册 C3）。
        """
        with self._lock:
            state = self.get(chat_id)
            state.history.append({"role": role, "content": content})
            state.turns += 1
            state.last_active_at = time.time()
            if len(state.history) > self.max_history_messages:
                state.history = state.history[-self.max_history_messages:]

    def touch(self, chat_id: str) -> None:
        """标记这个会话刚有动静（定时巩固据此判断"空闲多久"）。"""
        with self._lock:
            self.get(chat_id).last_active_at = time.time()

    def reset(self, chat_id: str) -> None:
        """开新会话：换一个**持久 UUID**，但记忆不删（§3.1）。"""
        with self._lock:
            self._sessions[chat_id] = SessionState(
                session_id=self._new_session_id()
            )
            self._save()

    def known_chats(self) -> list[str]:
        with self._lock:
            return sorted(self._sessions)

    def end_all(self) -> list[str]:
        """对所有已知会话调用结束钩子，返回 session_id 列表（供进程退出时用）。"""
        with self._lock:
            return [s.session_id for s in self._sessions.values()]


# ------------------------------------------------------------------ 输出分段

# 中文句子结束符。**刻意不拆英文句号**：小数（0.95）、版本号、URL、代码里
# 到处都是 `.`，按它切会把一条正常回答切碎。
_SENTENCE_END = re.compile(r"(?<=[。！？!?])\s*")


# ---------------------------------------------------------------- 追问节流
#
# 从真机日志里量出来的（2026-10-27）：96 轮里 30% 结尾在追问，
# 而且出现过**连续 6 轮**都以"是 A 还是 B"结尾 ——
#       "那阵子身边有人知道吗 还是全憋在心里"
#       "最严重的时候是什么样 是打扮上 还是心里天天想着"
# 人不会这么问：连问六次像审讯，显得机械、也显得"蠢"。
#
# 所以：连续追问超过 N 轮时，把最后一个问句去掉（改成陈述收尾），
# 让它这一轮先给判断，下一轮再问。
_PROBE_TAILS = ("还是", "是不是", "吗", "呢", "要不要", "能不能", "会不会",
                "什么", "哪", "几", "多少")
_PROBE_MAX_STREAK = 2


def looks_like_probe(text: str) -> bool:
    """这条回复结尾是不是在追问（"是 A 还是 B"也算）。"""
    raw = (text or "").strip()
    if not raw:
        return False
    tail = raw[-16:]
    if "？" in tail or "?" in tail:
        return True
    return any(word in tail for word in _PROBE_TAILS)


def drop_last_probe(text: str) -> str:
    """去掉结尾那个问句（问句可能是一整行，也可能只是最后几个空格隔开的意群）。

    实测的两种形态：
        "听着都沉\n\n那你现在照镜子的时候 是先看你自己 还是先想起他们说的那句"  → 去掉最后一行
        "原来是自己代入那种 看的时候是解气 还是越看越堵"                        → 去掉"还是越看越堵"
    只剩问句、没有可保留的陈述时，原样返回（不能把话删光）。
    """
    raw = (text or "").strip()
    if not raw or not looks_like_probe(raw):
        return raw

    lines = [line for line in raw.split("\n") if line.strip()]
    if len(lines) >= 2 and looks_like_probe(lines[-1]):
        kept = "\n".join(lines[:-1]).strip()
        if kept and not looks_like_probe(kept):
            return kept

    chunks = [c for c in raw.split(" ") if c.strip()]
    for k in range(1, len(chunks)):
        kept = " ".join(chunks[:-k]).strip()
        if not kept:
            break
        if not looks_like_probe(kept):
            return kept
    return raw


def trim_technical_reply(text: str, user_text: str) -> str:
    """技术/解释类回复的长度上限（2026-10-27）。

    为什么需要：`trim_casual_reply` 只对**闲聊**生效，所以讨论"上下文/记忆系统/
    token"这种话题时它一分钱都不管 —— 实测最长 273 字、拆成 3 个 90 字气泡，
    用户的原话就是"一大段"。

    但有代码块 / 链接 / 报错栈时不截：那种地方少一行就看不懂了。
    """
    raw = (text or "").strip()
    if not raw:
        return text
    if any(mark in raw for mark in ("```", "`", "http://", "https://", "Traceback")):
        return text
    if any(mark in (user_text or "") for mark in ("```", "http://", "https://")):
        return text
    return trim_casual_reply(
        raw, user_text,
        max_chars=int(getattr(config, "TECH_REPLY_MAX_CHARS", 180)),
        max_sentences=3, force=True,
    )


def _share_idle_delay(message_count: int, jitter_ratio: float = 0.0) -> float:
    """等用户说完的静默窗口：**每条新消息让窗口指数变长**（2026-10-27）。

    用户的原话：
        > 静默窗口建议长点 我还是打字跟不上机器人回复的速度
        > 可以改成 5 + (2^k - 1)  如果已经是 5 了可以再加长点

    所以：
        k=1 → 6 秒    k=2 → 8    k=3 → 12    k=4 → 20    k=5 → 36
    再加上 `MESSAGE_JITTER_S` 的随机抖动（避免每次都一样）。
    上限由 `MESSAGE_MAX_WAIT_S` 在外面兜（超了就直接回答，不能让用户干等）。
    """
    k = max(1, int(message_count))
    base = float(getattr(config, "MESSAGE_IDLE_S", 5.0)) + float(2 ** k - 1)
    return base + max(0.0, float(jitter_ratio)) * float(
        getattr(config, "MESSAGE_JITTER_S", 2.0)
    )


def split_bubbles(text: str, max_bubbles: int = 3) -> list[str]:
    """把一条回复拆成"一个气泡一句话"。

    ## 为什么要拆（2026-10-19 真机首测）

    用户发了一张截图问："为什么一个气泡连发三句话"。
    模型用**空行**分段，但 `send_text` 把整段（含换行）一次发出去 ——
    QQ 里就变成一个气泡里塞三段。他要的是"一句话一个气泡"。

    ## 拆法（保守优先）

    1. **先按空行/换行拆** —— 空行是模型自己划的段落边界，最可靠；
    2. 一段里有多句（≥20 字）→ 按 `。！？!?` 拆；
    3. **代码块 / 行内代码 / URL 一律不拆** —— 拆了会把代码和链接弄断；
    4. 超过 `max_bubbles` 就把剩下的合并进最后一个气泡（QQ 被动回复次数有限）；
    5. 一句太长 → 在 `，、；` 或**空格**处断开（用户 2026-10-26：
       "按逗号划分也是可以的"）；
    6. ★ **绝不切进引号/括号里面**（2026-10-27 用户实测）：
       > 双引号一个在上一个气泡 一个在下一个气泡 这很明显是强行拆分的

       以前长句没有逗号时会**按字数硬切**，正好切在 `“被喜欢”` 中间 ——
       所以现在只在"外面"断，宁可让一个气泡略长，也不切开一对引号。

    返回的每个元素都非空；空输入返回 `[]`。
    """
    raw = (text or "").strip()
    if not raw:
        return []
    limit = max(1, int(max_bubbles))
    if limit == 1:
        return [raw]
    if any(mark in raw for mark in ("```", "`", "http://", "https://")):
        return [raw]

    parts = [part.strip() for part in re.split(r"\n\s*\n|\n", raw) if part.strip()]
    bubbles: list[str] = []
    for part in parts:
        sentences = _split_sentences(part)
        if len(sentences) > 1 and len(part) >= 20:
            bubbles.extend(sentences)
        else:
            bubbles.append(part)

    # ★ 还是太长 → 在标点/空格处断（不切进引号）
    max_chars = int(getattr(config, "MESSAGE_BUBBLE_MAX_CHARS", 0) or 0)
    if max_chars > 0:
        bubbles = [
            piece
            for bubble in bubbles
            for piece in _split_long(bubble, max_chars)
        ]

    if len(bubbles) > limit:
        bubbles = [*bubbles[: limit - 1], "\n".join(bubbles[limit - 1:])]
    return bubbles


# ---------------------------------------------------------------- 引号安全切分
#
# 用户 2026-10-27：
#   > 双引号一个在上一个气泡 一个在下一个气泡 这很明显是强行拆分的
#
# 根因是"长句按字数硬切"。现在改成：先算"哪些位置在引号/括号**里面**"，
# 只在外面找断点；找不到就让它整段超长（宁可长，也不切碎一对引号）。

_QUOTE_OPEN = {
    "\u300c": "\u300d", "\u300e": "\u300f", "\u300a": "\u300b", "\u3008": "\u3009",
    "\uff08": "\uff09", "(": ")", "\u3010": "\u3011", "[": "]",
    "\u201c": "\u201d", "\u2018": "\u2019",
}
_QUOTE_CLOSE = set(_QUOTE_OPEN.values())
# 断点：标点 + 空格（模型按"少用标点、用空格断句"的偏好写，所以空格必须算断点）
_BREAK_CHARS = "，,、；;。！？!?… \t"


def _inside_quote_mask(text: str) -> list[bool]:
    """每个字符是否在引号/括号**内部**（含打开与闭合字符本身）。

    直引号 `"` 没有方向，用奇偶计数判断。
    """
    mask = [False] * len(text)
    stack: list[str] = []
    straight = False
    for i, ch in enumerate(text):
        if straight:
            mask[i] = True
            if ch == '"':
                straight = False
            continue
        if ch in _QUOTE_OPEN:
            stack.append(_QUOTE_OPEN[ch])
            mask[i] = True
            continue
        if stack and ch == stack[-1]:
            stack.pop()
            mask[i] = True
            continue
        if ch == '"':
            straight = True
            mask[i] = True
            continue
        mask[i] = bool(stack)
    return mask


def _split_sentences(text: str) -> list[str]:
    """按 `。！？!?` 断句，但**不切进引号里**。"""
    raw = text or ""
    mask = _inside_quote_mask(raw)
    out: list[str] = []
    start = 0
    for i, ch in enumerate(raw):
        if ch in "。！？!?" and not mask[i]:
            piece = raw[start: i + 1].strip()
            if piece:
                out.append(piece)
            start = i + 1
    tail = raw[start:].strip()
    if tail:
        out.append(tail)
    return out or [raw.strip()]


def _split_long(text: str, max_chars: int) -> list[str]:
    """把一段话断成若干块：只在**引号外**的标点/空格处断；不硬切。"""
    rest = (text or "").strip()
    if not rest or len(rest) <= max_chars:
        return [rest] if rest else []
    pieces: list[str] = []
    guard = 0
    while len(rest) > max_chars and guard < 50:
        guard += 1
        mask = _inside_quote_mask(rest)
        cut = 0
        # 先往前找最后一个断点（不超过 max_chars）
        for i in range(min(max_chars, len(rest) - 1), 0, -1):
            if rest[i] in _BREAK_CHARS and not mask[i]:
                cut = i if rest[i].isspace() else i + 1
                break
        if not cut:
            # 前面没有断点 → 往后找最近的断点（让这块略长，也不硬切）
            for i in range(max_chars, len(rest)):
                if rest[i] in _BREAK_CHARS and not mask[i]:
                    cut = i if rest[i].isspace() else i + 1
                    break
        if not cut:
            break                      # 整段都在引号里 → 不切
        piece = rest[:cut].strip()
        if piece:
            pieces.append(piece)
        rest = rest[cut:].strip()
    if rest:
        pieces.append(rest)
    return pieces


_MURMUR_PATTERN = re.compile(r"(?:^|\n)\s*碎碎念[:：]\s*(.*)\s*$", re.S)


def trim_casual_reply(
    text: str,
    user_text: str,
    *,
    max_chars: int | None = None,
    max_sentences: int | None = None,
    force: bool = False,
) -> str:
    """闲聊回复的**动态长度上限**：按用户这句话的长短决定。

    为什么提示词不够：用户 2026-10-22 真机反馈"依旧大段大段"。
    模型会遵守"短"一阵，但长对话/情绪话题里又会写回 100+ 字；
    代码层兜底比继续加提示词可靠。

    2026-10-23：固定 100 字仍然"每条都大段"，改成按用户消息长度：
        用户 <= 6 字   → 32 字 / 1 句
        用户 <= 30 字  → 60 字 / 2 句
        用户更长       → 100 字 / 2 句
    只对**闲聊**生效；技术/报错/代码/链接不截。
    """
    raw = (text or "").strip()
    if not raw:
        return text
    if not force and not is_casual_text(user_text):
        return text
    if any(mark in raw for mark in ("```", "`", "http://", "https://")):
        return text

    if max_chars is None:
        user_len = len((user_text or "").strip())
        if user_len <= 6:
            max_chars = 24
        elif user_len <= 30:
            max_chars = 40
        else:
            max_chars = 60
    if max_sentences is None:
        max_sentences = 1 if max_chars <= 32 else 2
    if len(raw) <= max_chars:
        return text

    units = [
        unit.strip()
        for unit in re.split(r"(?<=[。！？!?])\s*|\n+", raw)
        if unit.strip()
    ]
    if not units:
        return text

    kept: list[str] = []
    total = 0
    for unit in units:
        if len(kept) >= max_sentences:
            break
        if kept and total + len(unit) > max_chars:
            break
        if not kept and len(unit) > max_chars:
            return unit[:max_chars].rstrip() + "…"
        kept.append(unit)
        total += len(unit)

    if not kept:
        return raw[:max_chars].rstrip() + "…"
    trimmed = "".join(kept).strip()
    if len(trimmed) < len(raw) and trimmed and trimmed[-1] not in "。！？!?…":
        trimmed += "…"
    return trimmed


def trim_share_reply(text: str, user_text: str) -> str:
    """聊天记录/多图分享的硬上限：最多 3 段、约 220 字。

    提示词说了“不要逐句分析”，但模型会写长；这里做确定性兜底。
    用户明确要“详细/完整分析”时不截。
    """
    raw = (text or "").strip()
    if not raw:
        return text
    if any(word in (user_text or "") for word in
           ("详细", "展开", "完整分析", "具体说说", "逐条说")):
        return text
    return trim_casual_reply(
        raw, user_text, max_chars=220, max_sentences=3, force=True
    )


# ★ 2026-10-26："分享"里有两类东西，第一反应完全不同。
#
# 用户实测（真实 QQ）：他把**朋友的审稿意见**截图发过来，机器人一条气泡里
# 回了 222 字的逐条分析（"这个拒得站得住脚…摘要偏差…未授权准确率…"）。
# 用户的原话：
#   > 正常人的第一反应不都是说 我看完了 然后呢之类的，机器人直接上手分析了
#
# 所以两类要分开：
#   · 聊天记录/截图 —— 他在"给你看个乐子/破事"，想听你的反应 → 2~3 句看法；
#   · 一份材料（审稿意见/文档/报告/长文）—— 他在"把东西交给你看"，
#     第一反应是"看完了 + 一句感受 + 然后呢"，**不是**当场逐条分析。
#
# 为什么用规则而不是让模型自己判断：模型看到"评审表单/摘要/表格"这些词，
# 默认倾向就是给分析（它以为这叫"有用"），必须用确定性规则压住。
_MATERIAL_WORDS: tuple[str, ...] = (
    "审稿", "评审", "批注", "返修", "修改稿", "投稿", "稿件", "摘要",
    "报告", "简历", "合同", "方案", "表格", "表单", "公式", "附录",
    "引言", "参考文献", "意见书", "标书",
)
_CHATLOG_WORDS: tuple[str, ...] = (
    "聊天记录", "对话", "他说", "她说", "我说", "我：", "他：", "对方",
    "群里", "评论区", "楼主", "帖主",
)
# 明确要分析时**别拦**：这是"你自己说要看"的。
#
# ⚠️ 不能只写"详细"两个字：审稿意见的 OCR 里本来就可能有
#    "Q11 要求**详细**评估论文"（2026-10-26 实测踩到，差点又把材料判成"用户要分析"）。
_ASK_FOR_DETAIL: tuple[str, ...] = (
    "怎么改", "帮我看", "帮我分析", "细说", "展开说", "展开讲",
    "逐条", "详细说", "详细分析", "具体说说", "你怎么看", "说说你的看法",
)


def is_material_share(text: str) -> bool:
    """这份分享是不是"一份材料"（而不是聊天记录/截图）。

    判据刻意**保守**：
    1. 有聊天记录的痕迹（他说/我：/楼主…）→ 不是材料（那是让你看戏）；
    2. 用户已经明确要分析（怎么改/细说…）→ 不是"等你第一反应"的场景；
    3. 出现材料类词（审稿/评审/摘要/表格/报告…）→ 是材料。
    """
    raw = str(text or "")
    if not raw:
        return False
    if any(word in raw for word in _CHATLOG_WORDS):
        return False
    if any(word in raw for word in _ASK_FOR_DETAIL):
        return False
    return any(word in raw for word in _MATERIAL_WORDS)


def trim_material_reply(text: str, user_text: str) -> str:
    """材料型分享的硬上限：**一句半**，约 60 字，一个气泡。

    和 `trim_share_reply`（220 字）分开：那份是"聊天记录看法"的长度，
    对"看完了，然后呢"来说 220 字就已经是长篇分析了。
    """
    raw = (text or "").strip()
    if not raw:
        return text
    if any(word in (user_text or "") for word in _ASK_FOR_DETAIL):
        return text
    return trim_casual_reply(
        raw, user_text, max_chars=60, max_sentences=2, force=True
    )


def split_murmur(text: str) -> tuple[str, str]:
    """把模型最后一行 `碎碎念：...` 拆出来，返回 `(正文, 碎碎念)`。

    没有标记 → `(原样, "")`。**只认最后一行**，正文里提到"碎碎念"不动。
    """
    raw = text or ""
    match = _MURMUR_PATTERN.search(raw)
    if not match:
        return raw, ""
    murmur = match.group(1).strip()
    clean = raw[: match.start()].rstrip()
    if not murmur:
        return clean, ""
    return clean, murmur


_ACK_PUNCT = set("，。！？!?、,…~ \n\t")

# ---------------------------------------------------------------- 符号自然化
#
# 用户 2026-10-26 的原话（解释了"为什么"）：
#   > 活人聊天更喜欢方便快捷 很少会有人专门去找符号的 甚至阿拉伯数字用的都少
#   > 为什么逗号和句号常用 因为这两个符号就和中文拼音26键在一个界面 不用来回切换
#
# 所以：**手机上要切输入法才能打出来的符号**（% → × ≈ 等、ASCII 标点、markdown 标记）
# 在闲聊里一律换成中文说法；代码/链接/技术回答**不动**（那里准确性优先）。
_CN_DIGITS = "零一二三四五六七八九"


def _cn_int(value: int) -> str:
    """0~9999 的整数 → 中文（"35" → "三十五"）。范围外的原样返回。"""
    if value < 0 or value > 9999:
        return str(value)
    if value < 10:
        return _CN_DIGITS[value]
    if value < 20:
        return "十" + (_CN_DIGITS[value % 10] if value % 10 else "")
    if value < 100:
        tens, ones = divmod(value, 10)
        return _CN_DIGITS[tens] + "十" + (_CN_DIGITS[ones] if ones else "")
    thousands, rest = divmod(value, 1000)
    hundreds, rest = divmod(rest, 100)
    tens, ones = divmod(rest, 10)
    parts = []
    if thousands:
        parts.append(_CN_DIGITS[thousands] + "千")
    if hundreds:
        parts.append(_CN_DIGITS[hundreds] + "百")
    elif thousands and (tens or ones):
        parts.append("零")
    if tens:
        parts.append(_CN_DIGITS[tens] + "十")
    elif (thousands or hundreds) and ones:
        parts.append("零")
    if ones:
        parts.append(_CN_DIGITS[ones])
    return "".join(parts)


_PERCENT_RE = re.compile(r"(\d+)\s*[%％]")
_PERCENT_CN_RE = re.compile(r"百分之(\d+)")


def naturalize_chat_text(text: str) -> str:
    """把"像从键盘输入法里翻出来的"符号，换成聊天里更自然的中文。

    只做**确定性**的几件事（提示词能建议，但管不住）：

    1. `3%` → `百分之三`（用户示例："摘要里写偏差小于百分之3"）；
    2. 全角/半角 ASCII 标点 → 中文标点（`,` `,` `;` `:` `!` `?`）；
    3. 去掉 markdown 标记（`**`、`__`、行首 `#`/`-`）—— 聊天里它们会显示成字符；
    4. `→ × ÷ ≈ ~` 换成中文说法。

    **阿拉伯数字本身不动**：用户自己也写"5.71 个点"，数字不是问题；
    真正的问题是"要找符号"。
    """
    raw = text or ""
    if not raw.strip():
        return text

    # ① 百分比：先处理"3%"，再处理"百分之3"
    raw = _PERCENT_RE.sub(lambda m: "百分之" + _cn_int(int(m.group(1))), raw)
    raw = _PERCENT_CN_RE.sub(lambda m: "百分之" + _cn_int(int(m.group(1))), raw)

    # ② 符号 → 中文说法
    #
    # 用户 2026-10-26 又补充了为什么：
    #   > 像数学符号、希腊字母什么阿尔法贝塔 伽马什么的 都太难找了
    #   > 但是邮件里的 @ 或者用来 @ 某个人的这个符号 会专门去找的
    #   > 因为这个不适合用中文的音译去代替
    # 所以：希腊字母/数学符号一律说中文，**@ 例外，原样保留**。
    for symbol, word in (
        ("％", "百分之"),
        # 希腊字母
        ("α", "阿尔法"), ("β", "贝塔"), ("γ", "伽马"), ("δ", "德尔塔"),
        ("ε", "艾普西龙"), ("θ", "西塔"), ("λ", "兰姆达"), ("μ", "缪"),
        ("π", "派"), ("σ", "西格玛"), ("φ", "斐"), ("ω", "欧米伽"),
        ("Δ", "德尔塔"), ("Σ", "求和"), ("Ω", "欧米伽"), ("Π", "派"),
        # 数学符号
        ("√", "根号"), ("∫", "积分"), ("∑", "求和"), ("∏", "连乘"),
        ("±", "正负"), ("≠", "不等于"), ("≥", "大于等于"), ("≤", "小于等于"),
        ("×", "乘"), ("÷", "除以"), ("≈", "约等于"), ("∞", "无穷"),
        ("°", "度"), ("℃", "摄氏度"), ("→", "到"), ("←", "来自"),
    ):
        raw = raw.replace(symbol, word)

    # ②b 幂：x^2 → x 的平方（用户："2 的多少多少次方啊 都是这样的"）
    raw = re.sub(r"(\w)\s*\^\s*2\b", r"\1 的平方", raw)
    raw = re.sub(r"(\w)\s*\^\s*3\b", r"\1 的立方", raw)
    raw = re.sub(r"(\w)\s*\^\s*(\d+)", r"\1 的 \2 次方", raw)

    # ③ markdown 去掉（聊天里 ** 会原样显示）
    raw = raw.replace("**", "").replace("__", "")
    raw = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", raw)
    raw = re.sub(r"(?m)^\s{0,3}[-*]\s+", "", raw)

    # ④ ASCII 标点 → 中文标点；句点只在"不是小数点"时换
    for ascii_punct, cn_punct in (
        (",", "，"), (";", "；"), (":", "："), ("!", "！"), ("?", "？"),
    ):
        raw = raw.replace(ascii_punct, cn_punct)
    # ⚠️ 句点只换"中文句子结尾"的那种（前面是汉字、后面是空白或结尾）。
    #    不能一刀切：`a@b.com`、`5.71`、`v2.0` 的点儿换掉就成乱码了
    #    （实测：邮箱被改成 a@b。com）。
    raw = re.sub(r"([\u4e00-\u9fff])\s*\.(?=\s|$)", r"\1。", raw)
    return raw


def soften_ack(text: str) -> str:
    """把开头孤零零的一个「嗯」换成「嗯嗯」。

    为什么不在提示词里说说就算（2026-10-19 用户明确要求）：

    > "用嗯代替回复知道了的时候 不要就一个嗯……要用嗯嗯 这样语气更好"

    提示词能"建议"，但模型不一定遵守；而这条**规则确定、无副作用**：
    只改动**开头单独的一个"嗯"**（后面跟标点/空白/结尾），
    "嗯嗯""嗯…那行""不知道"都不动。所以用确定性后处理兜底。
    """
    raw = text or ""
    stripped = raw.lstrip()
    if not stripped or not stripped.startswith("嗯"):
        return raw
    if stripped.startswith("嗯嗯"):
        return raw
    rest = stripped[1:]
    if rest and rest[0] not in _ACK_PUNCT:
        return raw
    return raw[: len(raw) - len(stripped)] + "嗯嗯" + rest


@dataclass
class ReplyBudget:
    """被动回复的次数预算（QQ 单聊 4 次 / 群 5 次）。"""

    limit: int
    used: int = 0

    @property
    def remaining(self) -> int:
        return max(0, int(self.limit) - int(self.used))

    def take(self) -> bool:
        if self.remaining <= 0:
            return False
        self.used += 1
        return True


# 正经求助的关键词：命中就不加"内心戏/碎碎念"，免得打断
_SERIOUS_WORDS = (
    "报错", "代码", "帮我", "原理", "作业", "论文", "申请",
    "复习", "计划", "为什么", "怎么", "解释",
)


def is_casual_text(text: str) -> bool:
    """粗略判断是不是闲聊（用于决定要不要加内心戏/碎碎念）。"""
    value = (text or "").strip()
    if not value or len(value) > 80:
        return False
    return not any(word in value for word in _SERIOUS_WORDS)


# 用户明确说"别发那么多"时，记录一个气泡上限
_BUBBLE_REQUEST_WORDS = (
    "只发一个", "一个气泡", "别发三个", "不要三个", "别发那么多",
    "少发点", "话痨", "分条",
)


def requested_bubble_cap(text: str) -> int | None:
    """用户明确要求"只发一个"时返回 1，否则 None。"""
    value = (text or "").strip()
    if any(word in value for word in _BUBBLE_REQUEST_WORDS):
        return 1
    return None


def choose_bubble_cap(text: str) -> int:
    """按内容长度挑一个气泡上限（1~3），再加一点随机抖动。

    "每条都三个气泡"本身就是新规律；所以同一段内容也不总是切三刀。
    """
    length = len((text or "").strip())
    base = 1 if length <= 35 else 2 if length <= 90 else 3
    return max(1, min(3, base + random.choice((-1, 0, 0, 1))))


# ------------------------------------------------------------------ 适配器

class MindAdapter:
    """把记忆层接到任意聊天平台。

    宿主只需要两件事：
        1. `client.on_message = adapter.handle_message`
        2. 进程退出前调 `adapter.shutdown()`（触发各会话的结束钩子）
    """

    name = "mind-adapter"

    def __init__(
        self,
        mind: Mind,
        platform: Platform,
        *,
        session_registry: SessionRegistry | None = None,
        session_state_path: str | Path | None = None,
        log: Callable[[str], None] = print,
        error_reply: str = "刚卡了一下 没接上 你再说一遍？",   # = prompts.FAILURE_REPLY
        message_store: Any | None = None,
        message_model_enabled: bool | None = None,
        media_resolver: Any | None = None,
        media_enabled: bool | None = None,
        share_buffer_enabled: bool = False,
        has_pending: Callable[[str], bool] | None = None,
    ) -> None:
        self.mind = mind
        self.platform = platform
        # 这个 Mind 的 `answer()` 收哪些参数（决定 thread_id / chat_id 要不要传）。
        # 读不出来（比如是 `Mock`、或者是个老掉牙的对象）就当作"都不收"。
        try:
            self._mind_answer_params: set[str] = set(
                inspect.signature(mind.answer).parameters
            )
        except (TypeError, ValueError, AttributeError):
            self._mind_answer_params = set()
        self.sessions = session_registry or SessionRegistry(
            state_path=session_state_path
        )
        self.log = log
        self.error_reply = error_reply
        self._lock = threading.RLock()
        self._share_buffer_enabled = bool(share_buffer_enabled)
        self._share_buffers: dict[str, dict[str, Any]] = {}
        self._share_timers: dict[str, threading.Timer] = {}
        self._share_lock = threading.RLock()
        self._has_pending = has_pending
        # 生成中插话：平台/调度器在用户发新消息时调用 notify_interjection。
        self._generating: set[str] = set()
        self._interjections: dict[str, list[str]] = {}
        self._interjection_lock = threading.RLock()
        # 引用只在“隔了很久”时用；近处的回复不挂引用。
        self._last_exchange_at: dict[str, float] = {}
        # 连续追问计数（2026-10-27）：连问太多了就像审讯
        self._probe_streak: dict[str, int] = {}

        # ★ 消息模型 + 话题线（第 42/45 节）：**可选的旁路，默认关**。
        #
        # 关着的时候 `self.messages is None`，`_track_message` 直接 return，
        # 行为与以前**完全一致**（连 import 都不发生 —— 延迟导入，零开销）。
        #
        # 开关由 `MESSAGE_MODEL_ENABLED` 控制；也可以直接注入 `message_store`
        # （测试和"只想接一半"的场景用）。
        if message_store is not None:
            self.messages = message_store
        else:
            import config as _config

            enabled = (_config.MESSAGE_MODEL_ENABLED
                       if message_model_enabled is None else message_model_enabled)
            if enabled:
                # ⚠️ 只能经由 `memory/` 的门面拿 —— **不能直接 import store**。
                #    `verify_interfaces.py` 有硬约束："宿主不该知道存储实现"。
                #    我第一版写了 `from store.message_store import MessageStore`，
                #    当场被门禁抓到。
                from memory.message_model import build_message_store

                self.messages = build_message_store()
                self.log("[thread] 消息模型已启用（MESSAGE_MODEL_ENABLED=1）")
            else:
                self.messages = None

        # ★ 媒体理解（2026-10-19）：图片/链接 → 文字。
        #
        # 只在**有附件或链接**时才发请求；普通文字零开销。
        # 默认开启（`MEDIA_UNDERSTANDING_ENABLED`），关掉时行为与以前一致。
        if media_resolver is not None:
            self.media = media_resolver
        else:
            import config as _config

            want_media = (
                _config.MEDIA_UNDERSTANDING_ENABLED
                if media_enabled is None else media_enabled
            )
            if want_media:
                from media_understanding import MediaResolver

                self.media = MediaResolver(
                    llm_client=getattr(mind, "llm", None), log=log
                )
                self.log("[media] 媒体理解已启用（图片 OCR / 链接元数据）")
            else:
                self.media = None

    # ---------- 生成中插话
    def notify_interjection(self, incoming: Any) -> None:
        """用户在当前回答生成期间又说话了：先接住，别等整段输出完。"""
        chat_id = str(getattr(incoming, "chat_id", "") or "")
        text = str(getattr(incoming, "text", "") or "").strip()
        if not chat_id:
            return
        with self._interjection_lock:
            if chat_id not in self._generating:
                return
            self._interjections.setdefault(chat_id, []).append(text)
        # 不自动发“嗯 我在听”。真实的人会先停下，让用户说，再回答。

    def _take_interjection(self, chat_id: str) -> bool:
        with self._interjection_lock:
            return bool(self._interjections.pop(chat_id, None))

    # ---------- 引用判定
    def _should_quote(self, chat_id: str, text: str) -> bool:
        """只在隔了很久/用户明确要求引用时，才给回复挂引用。"""
        import config as _config

        if not getattr(_config, "QQ_QUOTE_ENABLED", True):
            return False
        if any(word in (text or "") for word in ("引用", "上面那条", "之前那条")):
            return True
        last = self._last_exchange_at.get(chat_id)
        if last is None:
            return False
        return (time.time() - last) >= float(
            getattr(_config, "QQ_QUOTE_GAP_S", 1800.0)
        )

    # ---------- 分享缓冲（图片/聊天记录连发）
    def _enqueue_share(
        self, chat_id: str, text: str, message_id: str,
        thread_id: str | None, *, is_attachment: bool,
        quote: bool = False,
    ) -> str | None:
        """分享期间只短句接住；静默一段时间后合并回答一次。"""
        if not self._share_buffer_enabled:
            return None
        import config as _config

        with self._share_lock:
            buffer = self._share_buffers.setdefault(chat_id, {
                "texts": [], "message_id": message_id,
                "thread_id": thread_id, "has_attachment": False,
                "started_at": time.monotonic(), "quote": bool(quote),
            })
            buffer["texts"].append(text)
            buffer["message_id"] = message_id
            buffer["thread_id"] = thread_id or buffer.get("thread_id")
            buffer["has_attachment"] = bool(
                buffer.get("has_attachment") or is_attachment
            )

            old = self._share_timers.pop(chat_id, None)
            if old is not None:
                old.cancel()
            import random as _random

            if is_attachment:
                idle = float(_config.SHARE_LISTEN_S)
            else:
                idle = _share_idle_delay(
                    len(buffer["texts"]), _random.uniform(0.0, 1.0)
                )
            remaining = (
                float(buffer["started_at"]) + float(_config.MESSAGE_MAX_WAIT_S)
                - time.monotonic()
            )
            delay = max(0.1, min(idle, remaining))
            timer = threading.Timer(delay, self._flush_share, args=(chat_id,))
            timer.daemon = True
            self._share_timers[chat_id] = timer
            timer.start()
        # 不自动发“我在看/原来是这样”这类填充话；等用户说完再统一回应。
        return None

    def _flush_share(self, chat_id: str) -> None:
        """静默后把分享内容合并成一轮，只回答一次。"""
        with self._share_lock:
            buffer = self._share_buffers.get(chat_id)
            if not buffer:
                return
            started = float(buffer.get("started_at") or time.monotonic())
            import config as _config

            max_reached = (
                time.monotonic() >= started + float(_config.MESSAGE_MAX_WAIT_S)
            )
            if not max_reached and self._has_pending is not None:
                try:
                    if self._has_pending(chat_id):
                        timer = threading.Timer(
                            1.0, self._flush_share, args=(chat_id,)
                        )
                        timer.daemon = True
                        self._share_timers[chat_id] = timer
                        timer.start()
                        return
                except Exception:  # noqa: BLE001 —— 侦听失败按没消息处理
                    pass
        with self._share_lock:
            buffer = self._share_buffers.pop(chat_id, None)
            self._share_timers.pop(chat_id, None)
        if not buffer:
            return
        texts = [t for t in buffer.get("texts") or [] if str(t).strip()]
        if not texts:
            return
        aggregate = "\n\n".join(texts)
        is_share_aggregate = any(
            t.startswith("[用户分享的内容]") or "（图片内容：" in t for t in texts
        )
        # 材料（审稿意见/文档/报告）和聊天记录不是一回事：前者第一反应是
        # "看完了，然后呢"，不是逐条分析（2026-10-26 用户实测反馈）。
        material = bool(is_share_aggregate and is_material_share(aggregate))
        message_id = str(buffer.get("message_id") or "")
        thread_id = buffer.get("thread_id")
        state = self.sessions.get(chat_id)
        try:
            with state.lock:
                self.log(
                    f"[share] 合并 {len(texts)} 条消息，静默后回答一次"
                    + ("（材料型：先接住，不展开）" if material else "")
                )
                answer = self._answer_locked(
                    chat_id, aggregate, thread_id=thread_id
                )
                clean, _murmur = split_murmur(answer.reply)
                clean = soften_ack(clean)
                if material:
                    clean = trim_material_reply(clean, aggregate)
                elif is_share_aggregate:
                    clean = trim_share_reply(clean, aggregate)
                else:
                    clean = trim_casual_reply(clean, aggregate)
                # 符号自然化（2026-10-26）：% → 百分之、ASCII 标点 → 中文标点。
                if bool(getattr(config, "CHAT_NATURALIZE_ENABLED", True)):
                    clean = naturalize_chat_text(clean)
                clean = self._throttle_probe(chat_id, clean)
                with self._lock:
                    self.sessions.append(chat_id, "user", aggregate)
                    self.sessions.append(chat_id, "assistant", clean)
                budget = self._new_budget(chat_id)
                share_bubbles: list[str] = []
                self._send_reply(
                    chat_id, clean, message_id, budget=budget, sent_out=share_bubbles,
                    # 分享型也给 2 个气泡（2026-10-26）：用户明确说
                    # "把回复拆成一个个气泡，按逗号划分也可以" —— 关键在于
                    # **一个气泡别塞一大段**，而不是死守"只发一个气泡"。
                    max_bubbles=2,
                    quote=bool(buffer.get("quote")),
                )
                self._last_exchange_at[chat_id] = time.time()
                self._note_sent(answer, share_bubbles)
        except Exception as exc:  # noqa: BLE001
            self.log(f"[!] 分享合并回答失败：{type(exc).__name__}: {exc}")
            # ★ 2026-11-03：这里原来只写日志 —— 用户那边就是**一直沉默**。
            #   实测 17:16 一次 LLM 超时（180 秒三段重试全失败），
            #   用户以为"机器人有情绪不想理我"。失败也必须说一句。
            try:
                self._send(chat_id, self.error_reply, message_id)
            except Exception as send_exc:  # noqa: BLE001
                self.log(f"[!] 兜底回复也发不出去：{type(send_exc).__name__}: {send_exc}")

    # ---------- 入站
    def handle_message(self, incoming: Any) -> str | None:
        """处理一条入站消息。**签名与 dbot/feishu.py 的 on_message 回调一致。**

        返回发出的消息 id（拿不到就 None）。

        容错原则：
            · 消息本身是空/按钮事件 → 不处理，返回 None（不回复废话）
            · 记忆层出错 → **仍然回复用户**（说一句"没记住"），绝不静默
              理由：用户最反感的是"发出去没反应"，而不是"回了一句出错了"
        """
        if incoming is None:
            return None
        if getattr(incoming, "is_card_action", False):
            return self.handle_card_action(incoming)

        text = (getattr(incoming, "text", "") or "").strip()
        chat_id = getattr(incoming, "chat_id", "") or ""
        message_id = getattr(incoming, "message_id", "") or ""
        if not chat_id:
            return None
        self.sessions.touch(chat_id)

        # 会话重置指令（用户想在同一个窗口开新会话时用）
        if text in {"/new", "/reset", ":new"}:
            chat_state = self.sessions.get(chat_id)
            with chat_state.lock:
                with self._lock:
                    self.mind.on_session_end(session_id=chat_state.session_id)
                    self.sessions.reset(chat_id)
                # `/new` 是“干净起点”：换 epoch，也清掉当前主线；
                # 旧 Thread/L2 仍然可检索，不删除，只是不再默认延续。
                if self.messages is not None:
                    try:
                        self.messages.set_active_thread(chat_id, None)
                    except Exception as exc:  # noqa: BLE001
                        self.log(
                            f"[!] 清主线失败（不影响 /new）："
                            f"{type(exc).__name__}: {exc}"
                        )
            return self._send(chat_id, "好，开了个新会话。之前的记忆还在。", message_id)

        # 媒体理解：把图片/链接转述拼到文本里。**失败不阻断回答**。
        if getattr(self, "media", None) is not None:
            try:
                text = self.media.enrich(incoming)
            except Exception as exc:  # noqa: BLE001
                self.log(f"[media] 媒体理解出错（不影响回答）：{type(exc).__name__}: {exc}")
                text = (getattr(incoming, "text", "") or "").strip()
        if not text.strip():
            # 空文本且没有可读附件 → 不回复废话
            return None

        # ★ P1-6：**整轮处理都放在这个 chat 自己的锁里**。
        #
        # 锁必须覆盖"读历史 → 生成回答 → 追加历史 → 发出回复"整段，
        # 否则同一 chat 的并发消息会读到同一份 history（互相看不见），
        # 回复顺序与提问顺序错位、历史里两个回合交错。
        # 不同 chat 各用各的锁，所以**跨会话的真并发不受影响**。
        chat_state = self.sessions.get(chat_id)
        with chat_state.lock:
            requested_cap = requested_bubble_cap(text)
            if requested_cap is not None:
                # 用户明确说"别发三个"：接下来 10 轮都只发一个，
                # 不要嘴上答应、下一轮又三段。
                chat_state.bubble_cap = requested_cap
                chat_state.bubble_cap_turns = 10
            # ★ 消息模型旁路（默认关）：**先记下来，再回答**。
            #
            # 为什么顺序不能反：后面的消息要能看到前面已经建好的线
            # （否则"某公司"这条线永远是空的，router 每次都判成新话题）。
            #
            # 为什么放在锁里：同一个 chat 的消息必须串行，否则两条并发消息
            # 可能各自建一条线（同一个话题被拆成两条）。
            #
            # ⚠️ **独立的 try**：`_track_message` 内部虽然自己吞异常，
            #    但那是"它自己可知的失败"。这里再包一层是防"它自己没料到的"
            #    （比如 log 回调本身抛、或者以后有人把它改坏）。
            #    旁路崩了绝不能让用户收不到回复 —— 这是接线的第一原则。
            tracked = None
            try:
                tracked = self._track_message(
                    chat_id, text, message_id,
                    has_attachments=bool(getattr(incoming, "attachments", None)),
                )
            except Exception as exc:  # noqa: BLE001
                self.log(
                    f"[!] 消息模型接线出错（不影响回复）：{type(exc).__name__}: {exc}"
                )

            # 所有消息都进 CSMA 缓冲：用户可能把一句话拆成多个气泡。
            is_attachment = bool(getattr(incoming, "attachments", None))
            is_share_text = (
                text.startswith("[用户分享的内容]") or "（图片内容：" in text
            )
            if self._share_buffer_enabled:
                ack_id = self._enqueue_share(
                    chat_id, text, message_id,
                    (tracked or {}).get("thread_id"),
                    is_attachment=is_attachment,
                    quote=self._should_quote(chat_id, text),
                )
                return ack_id

            budget = self._new_budget(chat_id)
            extra = self._choose_extra(text)
            quote = self._should_quote(chat_id, text)

            # 开场"内心戏"：在调 LLM 之前发，缓解等待感。
            # 只有还剩至少 2 次被动回复时才加（要给正文留位置）。
            if extra == "teaser" and budget.remaining > 1:
                import config as _config

                line = random.choice(_config.PERSONA_TEASER_LINES)
                if self._send(chat_id, line, message_id) is not None:
                    budget.take()

            try:
                with self._interjection_lock:
                    self._generating.add(chat_id)
                answer = self._answer_locked(
                    chat_id, text, thread_id=(tracked or {}).get("thread_id")
                )
            except Exception as exc:  # noqa: BLE001
                with self._interjection_lock:
                    self._generating.discard(chat_id)
                # 任何异常都不能让用户面对沉默
                self.log(f"[!] 记忆层出错：{type(exc).__name__}: {exc}")
                # 这一轮的 error trace 由记忆层在 answer() 里写（它知道停在哪一步）
                return self._send(chat_id, self.error_reply, message_id)

            clean, murmur = split_murmur(answer.reply)
            # 用户明确要求：不要只回一个"嗯"，用"嗯嗯"
            clean = soften_ack(clean)
            if extra != "murmur" and murmur:
                # 这轮不单独发碎碎念，但**不丢内容**：并回正文最后
                clean = f"{clean}\n{murmur}".strip()
            # 闲聊硬长度上限：提示词管不住时，代码兜底。
            # ⚠️ 非闲聊（技术/解释）原来**完全没有上限**，实测出现过 273 字、
            #    拆成 3 个 90 字气泡 —— 就是用户说的"一大段"。现在也给个更宽的上限。
            if is_casual_text(text):
                clean = trim_casual_reply(clean, text)
                # 符号自然化：技术/代码回答保留原符号，准确性优先。
                if bool(getattr(config, "CHAT_NATURALIZE_ENABLED", True)):
                    clean = naturalize_chat_text(clean)
            else:
                clean = trim_technical_reply(clean, text)
            # 连续追问节流（连问 6 轮像审讯）
            clean = self._throttle_probe(chat_id, clean)

            # 生成期间用户插话：已经回过“我在听”，这轮长回答不再发。
            # 用户的新消息已经进队列，下一轮会接着回。
            interrupted = self._take_interjection(chat_id)
            with self._interjection_lock:
                self._generating.discard(chat_id)
            if interrupted:
                self.log("[i] 生成期间收到新消息，丢弃本轮长回答，先接住用户")
                return None

            # "人在打字"的首条延迟：模型 2 秒吐 100 字，用户会觉得秒回一大段。
            # 只对闲聊生效；测试替身没有 supports_human_delay，不会被拖慢。
            if getattr(self.platform, "supports_human_delay", False) and is_casual_text(text):
                import config as _config

                base = float(_config.MESSAGE_FIRST_REPLY_DELAY_S)
                if base > 0:
                    time.sleep(base * random.uniform(0.7, 1.3))

            with self._lock:
                self.sessions.append(chat_id, "user", text)
                self.sessions.append(chat_id, "assistant", clean)
            # 发出回复也放在锁内：这样**同一 chat 的消息顺序与回复顺序一致**
            # （用户看到的顺序不会因为调度而颠倒）。代价是"发送慢会阻塞该 chat 的
            # 下一条消息"——这正是我们要的语义：同一个对话窗口本来就该串行。
            cap: int | None = None
            if chat_state.bubble_cap_turns > 0:
                cap = chat_state.bubble_cap
                chat_state.bubble_cap_turns -= 1
            sent_bubbles: list[str] = []
            reply_id = self._send_reply(
                chat_id, clean, message_id, budget=budget, max_bubbles=cap,
                quote=quote, sent_out=sent_bubbles,
            )
            self._last_exchange_at[chat_id] = time.time()
            self._note_sent(answer, sent_bubbles)

            # 结尾"碎碎念"：模型自己写的那句，单独一条气泡（预算够才发）
            if extra == "murmur" and murmur and budget.remaining > 0:
                if self._send(chat_id, murmur, message_id) is not None:
                    budget.take()
            return reply_id

    def handle_card_action(self, incoming: Any) -> str | None:
        """卡片按钮回调。

        M1 没有按钮交互，这里**只记录不处理** —— 不假装支持。
        M2 的"教训卡/纠错回路"（P5）会用到按钮（比如"这条记错了"）。
        """
        self.log(f"[i] 收到按钮事件（M1 未实现处理）：{getattr(incoming, 'action_value', {})}")
        return None

    # ---------- 消息模型旁路（第 42/45 节，默认关）
    def _track_message(
        self, chat_id: str, text: str, platform_message_id: str,
        *, has_attachments: bool = False,
    ) -> None:
        """把这条消息记进消息模型，并判断它属于哪条**话题线**。

        真正的实现全在 `memory/message_model.py` —— 这里只是薄薄一层，
        因为**宿主不该知道存储/判断的细节**（`verify_interfaces.py` 有硬约束）。

        这一层只负责：旁路没启用就跳过、出错时留痕。
        """
        store = self.messages
        if store is None:
            return None
        try:
            # 延迟导入：开关关着时这个模块根本不会被加载（零开销）
            from memory.message_model import track_message

            return track_message(
                store, chat_id, text, platform_message_id,
                has_attachments=has_attachments, log=self.log,
            )
        except Exception as exc:  # noqa: BLE001
            # `track_message` 自己已经吞了异常，这里再兜一层是防"导入就炸"
            self.log(
                f"[!] 消息模型接线出错（不影响回复）：{type(exc).__name__}: {exc}"
            )
            return None

    def _answer_locked(self, chat_id: str, text: str, *, thread_id: str | None = None):
        """生成回答。**调用方必须已经持有这个 chat 的锁**（P1-6）。

        名字里带 `_locked` 是刻意的：提醒后来的人"别在这里再抢全局锁、
        也别把它挪到锁外调用"—— 挪出去就退回 P1-6 那个缺陷了。
        """
        with self._lock:
            state = self.sessions.get(chat_id)
            history = list(state.history)
            session_id = state.session_id
        # 主力：按当前话题线取 L0 历史；最近 N 条只是兜底。
        loader = getattr(self.mind, "recent_history", None)
        if thread_id and loader is not None:
            try:
                import config as _config

                line_history = list(loader(
                    session_id,
                    limit=int(_config.HISTORY_PROMPT_MESSAGES),
                    thread_id=thread_id,
                ))
                if line_history:
                    history = line_history
            except Exception:  # noqa: BLE001 —— 取线历史失败退回兜底
                pass
        # 进程重启/老数据没有 thread_id 标记时，仍从 L0 补最近原文。
        if not history and loader is not None:
            try:
                history = list(loader(session_id, limit=6))
            except Exception:  # noqa: BLE001
                history = []
        try:
            # 只传这个 Mind **真的收**的参数（2026-10-25）。
            # 以前是"先全传、抓到 TypeError 再退一步"—— 那个写法会把
            # Mind 内部真出的 TypeError 也当成"参数不支持"，静默降级成老调用。
            # 现在按签名判断，参数不支持是**构造时就知道**的事。
            kwargs: dict[str, Any] = {}
            if "thread_id" in self._mind_answer_params:
                kwargs["thread_id"] = thread_id
            if "chat_id" in self._mind_answer_params:
                kwargs["chat_id"] = chat_id
            return self.mind.answer(
                text, session_id=session_id, history=history, **kwargs
            )
        except TypeError:
            # 兼容旧 Mind 实现（连签名都读不出来那种）；功能退化但不丢回答。
            return self.mind.answer(text, session_id=session_id, history=history)

    def _expand_emotes(self, text: str) -> str:
        """把 `[表情:xxx]` 换成平台认识的写法。

        ## 为什么只给 `onebot-qq`

        CQ 码是 **OneBot 的方言**，飞书不认 —— 直接发过去会变成乱码。

        所以这里按平台能力分派：
        - `supports_cq_code = True`（QQ）→ 展开成 `[CQ:image,file=...]`
        - 其它平台 → **原样返回**（表情标记会被当普通文字显示，虽然不好看，
          但至少不会破坏消息）

        ⚠️ 不认识的标记**原样保留**（不静默吞掉）—— 见 `memory/emotes.py`。
        """
        if not text or "[表情" not in text:
            return text
        if not getattr(self.platform, "supports_cq_code", False):
            return text
        try:
            from memory.emotes import expand_marks

            return expand_marks(text)
        except Exception:  # noqa: BLE001
            # 表情包是装饰，不能因为它毁掉一条回答
            return text

    # ------------------------------------------------------------ 逐轮追踪
    #
    # 记录本身在**记忆层**（`ScmlMind._write_trace`）：`verify_interfaces` 有一条
    # 硬约束"宿主不该知道存储实现"，落盘属于存储，宿主只负责**报告事实**：
    # 这一轮实际发出去哪几个气泡、发送成功还是失败。
    def _note_sent(self, answer, bubbles: list[str]) -> None:
        """把"实际发出什么"补进这一轮的追踪。永不抛（旁路）。"""
        trace_id = str(getattr(answer, "trace_id", "") or "")
        if not trace_id:
            return
        note = getattr(self.mind, "note_sent", None)
        if note is None:
            return
        try:
            note(
                trace_id, list(bubbles or []),
                status="ok" if bubbles else "send_failed",
                stage="" if bubbles else "send",
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"[trace] 补写发送结果失败（不影响回复）：{type(exc).__name__}: {exc}")

    def _throttle_probe(self, chat_id: str, text: str) -> str:
        """连续追问节流：超过 `_PROBE_MAX_STREAK` 轮就收一次陈述。

        实测（96 轮真机日志）：30% 结尾在追问，最长**连续 6 轮**
        都是"是 A 还是 B"—— 这不是像人，这是审讯。
        """
        raw = (text or "").strip()
        if not raw:
            return text
        streak = int(self._probe_streak.get(chat_id, 0))
        if looks_like_probe(raw):
            streak += 1
            if streak > _PROBE_MAX_STREAK:
                cleaned = drop_last_probe(raw)
                if cleaned != raw:
                    self._probe_streak[chat_id] = 0
                    self.log(f"[throttle] 连续追问 {streak} 轮 → 这轮改成陈述收尾")
                    return cleaned
            self._probe_streak[chat_id] = streak
            return raw
        self._probe_streak[chat_id] = 0
        return raw

    def _reply_limit(self, chat_id: str) -> int:
        """这个会话最多能被动回复几次。QQ 单聊 4 / 群 5；其它平台不限。"""
        getter = getattr(self.platform, "passive_reply_limit", None)
        if getter is None:
            return 99
        try:
            limit = int(getter(chat_id))
        except Exception:  # noqa: BLE001
            return 99
        return limit if limit > 0 else 99

    def _new_budget(self, chat_id: str) -> ReplyBudget:
        return ReplyBudget(self._reply_limit(chat_id))

    def _choose_extra(self, text: str) -> str:
        """这一轮加不加料：`teaser` / `murmur` / 空。

        只在 QQ（`supports_side_chat`）+ 闲聊时加；正经求助不加。
        每轮最多一个，避免"每轮先来一句"变成新规律。
        """
        import config as _config

        if not getattr(_config, "PERSONA_SIDE_CHAT_ENABLED", True):
            return ""
        if not getattr(self.platform, "supports_side_chat", False):
            return ""
        if not is_casual_text(text):
            return ""

        teaser = random.random() < float(getattr(_config, "PERSONA_TEASER_PROB", 0.25))
        murmur = random.random() < float(getattr(_config, "PERSONA_MURMUR_PROB", 0.25))
        if teaser and murmur:
            return random.choice(("teaser", "murmur"))
        if teaser:
            return "teaser"
        if murmur:
            return "murmur"
        return ""

    def _send_reply(
        self,
        chat_id: str,
        text: str,
        reply_to: str = "",
        *,
        budget: ReplyBudget | None = None,
        max_bubbles: int | None = None,
        quote: bool = False,
        sent_out: list[str] | None = None,
    ) -> str | None:
        """按平台能力发一条回复。

        ## 三条路

        1. **QQ 官方 API v2**：文字按"一个气泡一句话"分开发
           （`split_bubbles`），表情再单独发图（`msg_type=7`）；
        2. **OneBot 11**（旧）：CQ 码拼进同一条文本（`_expand_emotes`）；
        3. **飞书等**：整条文本一次发。

        ⚠️ 官方接口的被动回复有次数上限（单聊 4 次 / 群 5 次），
        所以文字气泡最多 3 个，且平台侧在超限时会降级 —— 这里不重复处理。
        """
        if not text:
            return None

        # 先摘表情标记（摘完 clean 才是要发出去的文字）
        clean, names = text, []
        if getattr(self.platform, "supports_emote_message", False) and "[表情" in text:
            from memory.emotes import split_marks

            clean, names = split_marks(text)

        if getattr(self.platform, "split_bubbles", False):
            import config as _config

            cap = int(getattr(_config, "MESSAGE_MAX_BUBBLES", 3))
            if (
                max_bubbles is None
                and getattr(self.platform, "supports_bubble_variation", False)
                and getattr(_config, "MESSAGE_BUBBLE_VARIATION", True)
            ):
                # 不再"每条都三刀"：按内容长度 + 抖动选 1~3
                cap = min(cap, choose_bubble_cap(clean))
            if max_bubbles is not None:
                cap = min(cap, max(1, int(max_bubbles)))
            if budget is not None:
                # 预算里已经花掉的（比如开场内心戏）要扣掉
                cap = min(cap, max(0, budget.remaining))
            if cap <= 0:
                return None
            bubbles = split_bubbles(clean, max_bubbles=cap)
            base_gap = max(0.0, float(getattr(_config, "MESSAGE_BUBBLE_GAP_S", 0.0)))
            message_id: str | None = None
            for index, bubble in enumerate(bubbles):
                if budget is not None and not budget.take():
                    break
                if index and base_gap:
                    # 人是"说完一句、停一下、再说下一句"，不是复制粘贴。
                    # 再加 0.7~1.3 倍抖动，避免每条间隔都一模一样。
                    time.sleep(base_gap * random.uniform(0.7, 1.3))
                sent = self._send(
                    chat_id, bubble, reply_to,
                    quote=bool(quote and index == 0),
                )
                if sent is not None:
                    message_id = sent
                    if sent_out is not None:
                        # 逐轮追踪：记**真正发出去的那几个气泡**，不是拆分结果
                        sent_out.append(bubble)
        else:
            if budget is not None and not budget.take():
                return None
            payload = self._expand_emotes(text)
            message_id = self._send(
                chat_id, payload, reply_to, quote=quote
            )
            if message_id is not None and sent_out is not None:
                sent_out.append(payload)
            return message_id

        # 表情放在文字之后单独发（用户原话：先文字、再单图才像人）
        for name in names:
            if budget is not None and budget.remaining <= 0:
                self.log("[!] 被动回复次数用完，表情不发了")
                break
            try:
                sent = self.platform.send_emote(chat_id, name, reply_to)
            except Exception as exc:  # noqa: BLE001
                # 表情包是装饰，不能因为它毁掉一条回答
                self.log(f"[!] 表情发送失败（{name}）：{type(exc).__name__}: {exc}")
                sent = None
            if budget is not None and sent is not None:
                budget.take()
            if message_id is None:
                message_id = sent
        return message_id

    def _send(
        self, chat_id: str, text: str, reply_to: str = "", *,
        quote: bool = False,
    ) -> str | None:
        try:
            if quote:
                try:
                    return self.platform.send_text(
                        chat_id, text, reply_to or None, quote=True
                    )
                except TypeError:
                    # 旧平台替身不接受 quote；退回普通发送。
                    pass
            return self.platform.send_text(chat_id, text, reply_to or None)
        except Exception as exc:  # noqa: BLE001
            self.log(f"[!] 发送失败：{type(exc).__name__}: {exc}")
            return None

    # ---------- 生命周期

    def consolidate_idle(
        self,
        *,
        max_idle_s: float,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """把**空闲超过 `max_idle_s`** 的会话就地巩固一次（T2.8）。

        为什么需要：`on_session_end` 原来只在**停服务**时跑；服务长期挂着，
        会话永远不结束，L2 就永远长不出来。

        安全点：
        - 拿 per-chat 锁：正在回答的会话不会被插进来巩固；
        - 拿锁后再判一次空闲（防"判断后用户刚好说话"）；
        - 失败吞掉并留痕，**不抛给调度线程**；
        - 无论成败都记 `last_consolidated_at`，避免每分钟重复打同一个会话。
        """
        moment = time.time() if now is None else float(now)
        results: list[dict[str, Any]] = []
        for chat_id in self.sessions.known_chats():
            state = self.sessions.get(chat_id)
            if moment - max(state.last_active_at, state.last_consolidated_at) < max_idle_s:
                continue
            with state.lock:
                if moment - max(state.last_active_at, state.last_consolidated_at) < max_idle_s:
                    continue
                try:
                    result = self.mind.on_session_end(session_id=state.session_id)
                except Exception as exc:  # noqa: BLE001
                    self.log(
                        f"[consolidate] 空闲巩固出错（{chat_id}）："
                        f"{type(exc).__name__}: {exc}"
                    )
                    result = {"error": f"{type(exc).__name__}: {exc}"}
                state.last_consolidated_at = time.time()
                results.append({
                    "chat_id": chat_id,
                    "session_id": state.session_id,
                    "result": result,
                })
        return results

    def shutdown(self) -> list[dict[str, Any]]:
        """进程退出前调用：对每个会话触发结束钩子。

        M2 起，钩子里会做"窗口内提取"（把这次会话里的关联内容就地提炼）。
        现在返回占位结果。
        """
        results: list[dict[str, Any]] = []
        for session_id in self.sessions.end_all():
            try:
                results.append(self.mind.on_session_end(session_id=session_id))
            except Exception as exc:  # noqa: BLE001
                results.append({"session_id": session_id,
                                "error": f"{type(exc).__name__}: {exc}"})
        return results


def build_feishu_handler(
    mind: Mind,
    platform: Platform,
    *,
    log: Callable[[str], None] = print,
) -> Callable[[Any], str | None]:
    """给飞书机器人用的快捷工厂。

    学习机器人那边只要：
        from im_adapter import build_feishu_handler
        on_message = build_feishu_handler(mind, client)
        client.on_message = on_message
        ...
        on_message.adapter.shutdown()        # 进程退出前

    ⚠️ 这里**必须用闭包包一层**，不能直接返回 `adapter.handle_message`：
    绑定方法（bound method）是只读对象，**挂不上自定义属性** ——
    直接 `handler.adapter = adapter` 会 AttributeError（踩过）。
    包一层普通函数之后，才能把 adapter 挂在它身上供宿主取用。
    """
    force_utf8_stdout()  # 保证中文日志在 Windows 控制台正常显示
    adapter = MindAdapter(mind, platform, log=log)

    def on_message(incoming: Any) -> str | None:
        return adapter.handle_message(incoming)

    # 普通函数对象可以挂属性，宿主机退出时靠它拿到 adapter 调 shutdown()
    on_message.adapter = adapter  # type: ignore[attr-defined]
    return on_message
