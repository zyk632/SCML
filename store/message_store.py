"""消息与轮次模型：把"一句话分几条发"和"回答分几段发"分开处理。

## 为什么需要它（用户 2026-10-16 提的问题）

> 用户不可能说像我们现在这样一次性全给你说完，大概率是**一句一句分开发的**。
> AI 也不可能一次性回复大量文字，也应当**一句一句的发**。

**现状的伤害**（已实测）：用户一句话分三条发
（"我在复习某门课" / "特别是贝叶斯公式那块" / "总是搞混"），
程序**每条都当一轮回答**，于是库里留下 **6 条记忆**（3 用户 + 3 助手），
而且**第 1 句单独去检索** —— 半句意图命中什么全靠运气。

## 四个实体（外部评审建议，`分句交互设计.md` 第八章）

    raw_message      平台原始消息（真源，含 platform_message_id，负责去重）
    turn_envelope    逻辑轮次（"一次完整表达"）—— 记忆层只处理它
    answer           完整回答（一轮一条）—— 记忆入库的唯一来源
    delivery_chunk   发送分片（**只记发送，不是记忆**）

**关键分工**：③ 和 ④ 必须分开 ——
"发几段"和"记几条"是两件事，否则分片发送会产生多条 `assistant_msg`。

## ⚠️ 与 `memories` 表的关系：**不迁移、不合并**

    raw_message  回答"用户/平台当时**发了什么**"
    memories     回答"这段内容**在记忆里是什么**"

**`raw_message` 是真源；`memories` 里的原话是它的投影。**
（`memories` 已有 `meta` 列，在里面写 `turn_id` 即可挂上，零迁移。）

## 聚合的时序（用户用 CSMA/CA 类比过，很准）

    静默窗口 2.5 秒  → "用户停手多久算说完了" —— **被新消息重置**
    最大窗口 9 秒    → "不能再等了" —— **从第一条起算，绝不重置**

⚠️ 用户提过要不要照搬 CSMA/CD 的二进制指数退避（说得越多等越久）。
**没有采纳**，理由见 `config.py` 里 `MESSAGE_MAX_WINDOW_S` 上面那段注释：
网络里"冲突"是坏事（要拉开距离），而"用户还在说"是好事（要继续等），信号相反。
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import uuid
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import config

# ---------------------------------------------------------------- 状态常量

SENDER_USER = "user"
SENDER_ASSISTANT = "assistant"
SENDER_SYSTEM = "system"
_SENDERS = (SENDER_USER, SENDER_ASSISTANT, SENDER_SYSTEM)

TURN_AGGREGATING = "aggregating"   # 正在攒用户的消息
TURN_GENERATING = "generating"     # 已经交给模型，正在生成回答
TURN_ANSWERED = "answered"         # 回答已写完
TURN_ABANDONED = "abandoned"       # 放弃（比如用户开新会话）

CHUNK_PENDING = "pending"
CHUNK_SENT = "sent"
CHUNK_FAILED = "failed"

# 话题线状态
THREAD_ACTIVE = "active"      # 活跃（用户可能在聊）
THREAD_DORMANT = "dormant"    # 休眠（很久没提）
THREAD_MERGED = "merged"      # 已合并到别的线

# 状态链里"摘要节点"的前缀。
#
# 用它来识别"这个节点是压缩出来的，不是一条真实状态" ——
# `compress_states()` 反复压缩时靠它避免嵌套摘要。
STATE_SUMMARY_PREFIX = "（早期"

_SUMMARY_STEPS_RE = re.compile(r"^（早期\s*(\d+)\s*步：")


def _summary_step_count(text: str) -> int:
    """从一个摘要节点里读出它覆盖了多少步（读不出就当 0）。

    用途：反复压缩时**累加**总步数，否则第一次压掉的步数会消失。
    """
    match = _SUMMARY_STEPS_RE.match(text or "")
    return int(match.group(1)) if match else 0

# `ingest` 的结果
INGEST_DUPLICATE = "duplicate"     # 同一条平台消息重放 → 什么都不做
INGEST_NEW_TURN = "new_turn"       # 开了新轮次
INGEST_APPENDED = "appended"       # 追加到正在聚合的轮次

# `should_close` 的结果
CLOSE_SILENT = "silent_elapsed"    # 静默窗口到了 → 用户说完了
CLOSE_MAX = "max_window"           # 最大窗口到了 → 不能再等
CLOSE_NOT_YET = "not_yet"          # 还该继续等

# 超过这个时长还卡在 `generating`，就认为上一次生成中断了（进程崩了/超时），
# 允许新消息开新一轮而不是永久卡住。
_STUCK_GENERATING_S = 120.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_message (
    id                  TEXT PRIMARY KEY,
    platform_message_id TEXT,
    chat_id             TEXT NOT NULL,
    sender              TEXT NOT NULL CHECK (sender IN ('user','assistant','system')),
    text_raw            TEXT NOT NULL,
    text_normalized     TEXT,
    received_at         TEXT NOT NULL,
    sequence            INTEGER,
    turn_id             TEXT,
    -- ★ 话题线（第 42 节）：这条消息属于哪条线。
    --
    -- ⚠️ **`thread_id` 和 `turn_id` 是两个不同的东西，别搞混**：
    --      `turn_id`   = 一次"完整表达"（用户连发三条 → 一个 turn）
    --      `thread_id` = 一条"话题线"（跨多个 turn 的同一件事）
    --    一条线里有很多 turn；一个 turn 只属于一条线。
    --
    -- 允许 NULL：判不出来时（`thread_router` 返回 clarify）先存着，
    -- 等用户澄清后再回填 —— **不阻塞消息落库**。
    thread_id           TEXT,
    reply_to_chunk_id   TEXT,
    meta                TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_raw_dedup
    ON raw_message(chat_id, platform_message_id)
    WHERE platform_message_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_raw_turn ON raw_message(turn_id);
-- ⚠️ `idx_raw_thread` **不能写在这里**！
--    它是建在 `thread_id` 列上的，而那一列是**后加的**。
--    老库的表已存在时，`CREATE TABLE IF NOT EXISTS` **不会执行** →
--    列不存在 → 这个索引创建会直接报 `no such column: thread_id`，
--    **整个 MessageStore 都起不来**（我在老库测试用例里踩到）。
--    所以它放在 `_migrate()` 里、**补列之后**建。见 `_SCHEMA_THREAD_INDEX`。
CREATE INDEX IF NOT EXISTS idx_raw_chat ON raw_message(chat_id, received_at);

-- ★ 话题线（第 42 节：主线/支线）
--
-- `entities` 是这条线里**累积**出现过的稳定实体（JSON 数组）。
-- 它只增不减（实体是"独立于语境"的东西，能安全缓存 —— 见第 43.3 的修正）。
--
-- ★ `states` 是**状态链**（用户 2026-10-18 的设计）：
--
--       states = ["某公司天才少年计划", "已发邮件", "某公司要求补充文档", "已提交文档"]
--                ↑ 表头（这条线是什么，**稳定不变**）
--                                              ↑ 当前状态（最新）
--
--   用户原话：
--     "把逻辑链用数组来表示 —— 你一查表头就立马知道哦原来这是和某公司天才少年相关的记忆。
--      数组的每一个节点都是持续更新的状态。"
--
--   **为什么用数组不用"一个摘要字符串"**：
--     摘要只能表达"现在是什么"，数组能表达"**怎么走到现在的**"（逻辑链）。
--     而且 `states[0]` 稳定 → `thread_router` 的标题重合匹配不会因为状态更新而失效。
--
--   **只增不减**：状态是历史，删了就丢了逻辑链。
CREATE TABLE IF NOT EXISTS thread (
    thread_id   TEXT PRIMARY KEY,
    chat_id     TEXT NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    -- 表头来源：`entity` = 实体拼接（可参与 title_overlap 匹配）
    --           `truncated` = 消息截断（**只用于展示**，不参与匹配）
    --
    -- ⚠️ 为什么必须区分：真实使用实测（24 条消息）里，截断表头让
    --    `title_overlap` 命中在"直接""回去""那我先"这种普通词上 →
    --    多条线同时命中 → **澄清率 21%**。
    title_source TEXT NOT NULL DEFAULT 'truncated',
    entities    TEXT NOT NULL DEFAULT '[]',
    states      TEXT NOT NULL DEFAULT '[]',
    status      TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active','dormant','merged')),
    -- ★ 2026-10-26：工作集的 CLOCK（二次机会）状态。
    --
    -- `ref_bits` 0~3：3 = 刚提过（满格），0 = 冷（下一次扫描就收回）。
    --   两个降温点：① 换入一条新线时全体 -1；② 扫描经过时 -1
    --   （只跳过不降温的话，全满时指针会一直转，收不掉任何一条）。
    -- `zone`：这条线现在住在哪。
    --   main   = 主集（参与"顺带展开"）
    --   heap   = 堆（证据不足的新线，最多 SLACK 条，不参与展开）
    --   victim = 候补区（刚从主集被挤出，可秒回；不参与展开）
    --   none   = 已遣送（status=dormant；仍可按名定向取回）
    -- `seq`：同一 chat 内的创建序号 —— CLOCK 需要**稳定的环形顺序**
    --   （created_at 可能同秒，光靠它排不出全序）。
    ref_bits    INTEGER NOT NULL DEFAULT 0,
    zone        TEXT NOT NULL DEFAULT 'main',
    seq         INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    meta        TEXT
);
CREATE INDEX IF NOT EXISTS idx_thread_chat ON thread(chat_id, updated_at);
-- ⚠️ idx_thread_zone **不能**写在这里：老库的 thread 表还没有 zone 列，
--    而 executescript 跑在建表之后、迁移之前 → 直接 "no such column: zone"。
--    （2026-10-26 实测：verify_message_model 的 legacy 库就是这么炸的。）
--    它由 `_migrate()` 在补完列之后创建。

-- ★ 当前主线（圆心）：每个 chat 一行
--
-- ⚠️ 用户 2026-10-17 说的"用户主动提及就切主线"就是改这张表。
CREATE TABLE IF NOT EXISTS chat_cursor (
    chat_id          TEXT PRIMARY KEY,
    active_thread_id TEXT,
    -- CLOCK 的指针：上次扫到哪条线的 seq（0 = 还没扫过，从最小的开始）
    clock_pos        INTEGER NOT NULL DEFAULT 0,
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS turn_envelope (
    turn_id        TEXT PRIMARY KEY,
    chat_id        TEXT NOT NULL,
    message_ids    TEXT NOT NULL DEFAULT '[]',
    composite_text TEXT NOT NULL DEFAULT '',
    opened_at      TEXT NOT NULL,
    closed_at      TEXT,
    status         TEXT NOT NULL DEFAULT 'aggregating'
                   CHECK (status IN ('aggregating','generating','answered','abandoned'))
);
CREATE INDEX IF NOT EXISTS idx_turn_chat ON turn_envelope(chat_id, opened_at);
CREATE INDEX IF NOT EXISTS idx_turn_status ON turn_envelope(chat_id, status);

CREATE TABLE IF NOT EXISTS answer (
    answer_id   TEXT PRIMARY KEY,
    turn_id     TEXT NOT NULL,
    full_text   TEXT NOT NULL,
    model       TEXT,
    persona_id  TEXT,
    created_at  TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_answer_turn ON answer(turn_id);

CREATE TABLE IF NOT EXISTS delivery_chunk (
    id                  TEXT PRIMARY KEY,
    answer_id           TEXT NOT NULL,
    seq                 INTEGER NOT NULL,
    text                TEXT NOT NULL,
    send_status         TEXT NOT NULL DEFAULT 'pending'
                        CHECK (send_status IN ('pending','sent','failed')),
    platform_message_id TEXT,
    attempts            INTEGER DEFAULT 0,
    last_error          TEXT,
    updated_at          TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_chunk_seq ON delivery_chunk(answer_id, seq);
"""


def _now() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def _iso(moment: datetime | None = None) -> str:
    return (moment or _now()).isoformat(timespec="milliseconds")


def _parse(text: str | None) -> datetime | None:
    """解析时间戳，**容错**：naive 的当本地时间（我在这上面翻过车）。"""
    if not text:
        return None
    cleaned = text.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except (ValueError, TypeError):
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


def _load_list(text: str | None) -> list[str]:
    """把 JSON 数组列读回 list —— **坏了就当空**（不抛异常，不让一行脏数据把查询搞崩）。"""
    if not text:
        return []
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    return [str(x) for x in data]


# ---------------------------------------------------------------- 分片切分（纯函数，不碰 AI）

def split_into_chunks(text: str, *, max_chars: int | None = None) -> list[str]:
    """把完整回答切成**发送分片**。

    两步（外部评审的建议）：
        ① 先按**空行**分段 —— 段是模型自己划的语义单位，比句号切稳
        ② 某段超过 `max_chars` 时，再按句末标点切；还超就硬切

    ⚠️ 这是**发送**用的，**不是记忆**用的 ——
    调用方拿到分片只管发，记忆入库仍然用完整的 `answer.full_text`。
    """
    limit = int(max_chars or config.MESSAGE_CHUNK_MAX_CHARS)
    if limit <= 0:
        raise ValueError(f"max_chars 必须是正数，收到 {limit}")

    out: list[str] = []
    for paragraph in (text or "").split("\n\n"):
        para = paragraph.strip()
        if not para:
            continue
        if len(para) <= limit:
            out.append(para)
            continue
        # 超长段落：先按句末标点切
        for piece in _split_by_sentence(para, limit):
            out.append(piece)
    return out


def _split_by_sentence(paragraph: str, limit: int) -> list[str]:
    import re

    sentences = [s for s in re.split(r"(?<=[。！？!?；;])", paragraph) if s.strip()]
    pieces: list[str] = []
    buffer = ""
    for sentence in sentences:
        # 单句就超长 → 只能硬切（没有更好的办法，但不能丢字）
        while len(sentence) > limit:
            if buffer:
                pieces.append(buffer)
                buffer = ""
            pieces.append(sentence[:limit])
            sentence = sentence[limit:]
        if len(buffer) + len(sentence) <= limit:
            buffer += sentence
        else:
            if buffer:
                pieces.append(buffer)
            buffer = sentence
    if buffer.strip():
        pieces.append(buffer)
    return [p.strip() for p in pieces if p.strip()]


# ---------------------------------------------------------------- 存储

class MessageStore:
    """消息 / 轮次 / 回答 / 分片 的存取（**所有 SQL 都在这个类里**）。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else config.LOG_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    # ------------------------------------------------------------ 连接
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=config.SQLITE_TIMEOUT_S)
        conn.row_factory = sqlite3.Row
        return conn

    @contextlib.contextmanager
    def _cursor(self) -> Iterator[sqlite3.Connection]:
        """显式 close —— `with sqlite3.connect(...)` **不关连接**，Windows 会锁库。"""
        conn = self._connect()
        try:
            if config.SQLITE_WAL:
                conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(f"PRAGMA busy_timeout={int(config.SQLITE_TIMEOUT_S * 1000)}")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init(self) -> None:
        with self._cursor() as conn:
            conn.executescript(_SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """老库补列。

        ⚠️ `thread_id` 是后加的列（第 42 节落地时才需要）。
        `CREATE TABLE IF NOT EXISTS` 对**已存在**的表不起作用，
        所以老库不会自动有这个列 —— 必须显式 ALTER。

        用 `PRAGMA table_info` 而不是 migrations 框架，和 `job_store` 的做法一致：
        **同一张表加一列**不需要版本管理，幂等检查就够。
        """
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(raw_message)")}
        if "thread_id" not in columns:
            conn.execute("ALTER TABLE raw_message ADD COLUMN thread_id TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_raw_thread ON raw_message(thread_id)"
        )
        # `thread.states`（状态链）也是后加的列，同样需要补
        thread_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(thread)")
        }
        if thread_columns and "states" not in thread_columns:
            conn.execute("ALTER TABLE thread ADD COLUMN states TEXT NOT NULL DEFAULT '[]'")
        if thread_columns and "title_source" not in thread_columns:
            conn.execute(
                "ALTER TABLE thread ADD COLUMN title_source TEXT NOT NULL "
                "DEFAULT 'truncated'"
            )
        # ★ CLOCK / 分区（2026-10-26）：老库补三列 + 给 seq 初始化。
        #
        # `seq` 必须**回填**，不能全留 0：CLOCK 靠它排环形顺序，
        # 全 0 的话"从指针往后找下一条"就退化成任意顺序（结果不可复现）。
        # 回填规则：同一 chat 内按 created_at 升序编号 —— 这是唯一无损的次序。
        if thread_columns and "ref_bits" not in thread_columns:
            conn.execute("ALTER TABLE thread ADD COLUMN ref_bits INTEGER NOT NULL DEFAULT 0")
        if thread_columns and "zone" not in thread_columns:
            conn.execute("ALTER TABLE thread ADD COLUMN zone TEXT NOT NULL DEFAULT 'main'")
        # ⚠️ 回填**只能在"刚加列的那一次"做**（2026-10-26 实测踩到）：
        #    如果每次打开库都跑这条相关子查询 UPDATE，它是一次**全表写**，
        #    多进程（verify_multiprocess 起 8 个 worker）同时打开同一个库时
        #    互相抢写锁 → 整个门禁批次卡到 600 秒超时。
        added_seq = False
        if thread_columns and "seq" not in thread_columns:
            conn.execute("ALTER TABLE thread ADD COLUMN seq INTEGER NOT NULL DEFAULT 0")
            added_seq = True
        if added_seq:
            conn.execute(
                """UPDATE thread SET seq = (
                       SELECT COUNT(*) FROM thread AS other
                       WHERE other.chat_id = thread.chat_id
                         AND (other.created_at < thread.created_at
                              OR (other.created_at = thread.created_at
                                  AND other.thread_id <= thread.thread_id))
                   )
                   WHERE seq = 0"""
            )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_thread_zone ON thread(chat_id, zone)")
        cursor_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(chat_cursor)")
        }
        if cursor_columns and "clock_pos" not in cursor_columns:
            conn.execute(
                "ALTER TABLE chat_cursor ADD COLUMN clock_pos INTEGER NOT NULL DEFAULT 0"
            )

    # ------------------------------------------------------------ 话题线（第 42 节）
    #
    # ⚠️ 分层：`store/` 是**底层**，**不 import `memory/`**（那是反向依赖）。
    #    所以这里只做"存取"，**不调用** `thread_router`。
    #    谁来判断归属？调用方（将来的宿主层 / `memory/` 里的集成函数）。
    #    这样 store 保持纯粹，而 router 换算法时不用动存储。

    def create_thread(
        self,
        chat_id: str,
        *,
        title: str = "",
        title_source: str = "truncated",
        entities: Iterable[str] = (),
        states: Iterable[str] = (),
        meta: dict | None = None,
        zone: str = "main",
        now: datetime | None = None,
    ) -> str:
        """建一条新线，返回 thread_id。

        `states` 是**状态链**（用户 2026-10-18 的设计）：
        `states[0]` 是表头（这条线是什么，稳定），后面是逐步发生的状态。

        `zone`：这条线落在哪个区（2026-10-26）。
            `main` = 主集；`heap` = 堆（证据不足的新线）。
            分区判断在 `memory/thread_clock.py`，store 只负责存。
        """
        if not chat_id:
            raise ValueError("chat_id 不能为空")
        thread_id = str(uuid.uuid4())
        moment = _iso(now)
        chain = [str(s).strip() for s in states if str(s).strip()]
        with self._cursor() as conn:
            # seq：同一 chat 内递增，给 CLOCK 一个稳定的环形顺序。
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS m FROM thread WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
            next_seq = int(row["m"]) + 1
            conn.execute(
                """INSERT INTO thread
                   (thread_id, chat_id, title, title_source, entities, states, status,
                    ref_bits, zone, seq, created_at, updated_at, meta)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (thread_id, chat_id, title, str(title_source or "truncated"),
                 json.dumps(list(entities), ensure_ascii=False),
                 json.dumps(chain, ensure_ascii=False),
                 THREAD_ACTIVE, 3, str(zone or "main"), next_seq, moment, moment,
                 json.dumps(meta or {}, ensure_ascii=False)),
            )
        return thread_id

    def get_thread(self, thread_id: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM thread WHERE thread_id = ?", (thread_id,)
            ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["entities"] = _load_list(item.get("entities"))
        item["states"] = _load_list(item.get("states"))
        return item

    def list_threads(
        self, chat_id: str, *, with_states: bool = False
    ) -> list[dict[str, Any]]:
        """这条 chat 的所有线（按最近更新倒序）。

        ## ★ `with_states=False`（默认）**不加载状态链**

        这是个**有意的性能选择**，不是遗漏：

        | 调用方 | 需要 states 吗 |
        |---|---|
        | `track_message`（判断归属） | ❌ 只需要 `title` / `entities` |
        | `thread_graph`（图展开） | ❌ 只需要 `updated_at` / `title` |
        | 排查/展示 | ✅ 用 `get_thread()` 或 `get_states()` |

        如果不加这个开关，每轮对话都会把所有线的 JSON 数组解析一遍
        （50 条线 × 30 个状态 = 1500 个字符串），**全是白费**。

        ⚠️ 未加载时 `states` 是 **`None`**（不是 `[]`）——
        刻意和"这条线真的没有状态"区分开，免得调用方误判。
        """
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT * FROM thread WHERE chat_id = ? ORDER BY updated_at DESC",
                (chat_id,),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["entities"] = _load_list(item.get("entities"))
            item["states"] = _load_list(item.get("states")) if with_states else None
            out.append(item)
        return out

    def active_thread(self, chat_id: str) -> str | None:
        """当前主线（圆心）。没有就 None。"""
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT active_thread_id FROM chat_cursor WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
        return str(row["active_thread_id"]) if row and row["active_thread_id"] else None

    def last_thread(
        self, chat_id: str, *, max_gap_s: float = 120.0,
        now: datetime | None = None,
    ) -> str | None:
        """上一条消息所在的线（限定时间窗）。

        用于“这12张/你呀/重新说”这种紧跟前一条的追问：不能因为
        实体匹配跑去上午的旧线，手里却没有刚才那组图。
        """
        moment = now or _now()
        with self._cursor() as conn:
            row = conn.execute(
                """SELECT thread_id, received_at FROM raw_message
                   WHERE chat_id = ? AND thread_id IS NOT NULL
                     AND thread_id != ''
                   ORDER BY received_at DESC, rowid DESC LIMIT 1""",
                (chat_id,),
            ).fetchone()
        if row is None or not row["thread_id"]:
            return None
        last = _parse(row["received_at"])
        if last is None or (moment - last).total_seconds() > float(max_gap_s):
            return None
        return str(row["thread_id"])

    def open_turn_thread(
        self, chat_id: str, *, max_gap_s: float = 10.0,
        now: datetime | None = None,
    ) -> str | None:
        """当前正在聚合的这一轮，最近一条消息归到哪条线（没有就 None）。

        用途：一组图片会被平台拆成多条消息，但它们属于同一轮、同一件事；
        后续图片应继承这一轮已有的话题线，不能每张图各判一次、各开一条线。

        `max_gap_s` 必须限制：本项目的 turn_envelope 目前没有及时 close，
        如果无条件继承，几分钟后的新话题也会被塞回旧线。
        """
        moment = now or _now()
        with self._cursor() as conn:
            turn = conn.execute(
                """SELECT turn_id FROM turn_envelope
                   WHERE chat_id = ? AND status IN ('aggregating', 'generating')
                   ORDER BY opened_at DESC LIMIT 1""",
                (chat_id,),
            ).fetchone()
            if turn is None:
                return None
            row = conn.execute(
                """SELECT thread_id, received_at FROM raw_message
                   WHERE turn_id = ? AND thread_id IS NOT NULL AND thread_id != ''
                   ORDER BY rowid DESC LIMIT 1""",
                (str(turn["turn_id"]),),
            ).fetchone()
        if row is None or not row["thread_id"]:
            return None
        last = _parse(row["received_at"])
        if last is None or (moment - last).total_seconds() > float(max_gap_s):
            return None
        return str(row["thread_id"])

    def set_active_thread(
        self, chat_id: str, thread_id: str | None, *, now: datetime | None = None
    ) -> None:
        """切主线（用户主动提及时调用 —— 第 42.4 的 git checkout）。"""
        if thread_id:
            thread = self.get_thread(thread_id)
            if thread is None:
                raise ValueError(f"没有这条线：{thread_id}")
            if thread["chat_id"] != chat_id:
                raise ValueError(
                    f"线 {thread_id} 属于 {thread['chat_id']}，不是 {chat_id}"
                )
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO chat_cursor (chat_id, active_thread_id, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(chat_id) DO UPDATE SET
                       active_thread_id = excluded.active_thread_id,
                       updated_at = excluded.updated_at""",
                (chat_id, thread_id, _iso(now)),
            )

    # ------------------------------------------------ CLOCK / 分区（2026-10-26）
    #
    # 这里只做**存取**：读某区有哪些线、改一条线的计数/分区/状态、推进指针。
    # "什么时候降级、什么时候收回、谁进堆"这些**策略**在
    # `memory/thread_clock.py` —— 和 thread_router 一样，store 保持纯粹。

    def set_thread_lifecycle(
        self,
        thread_id: str,
        *,
        ref_bits: int | None = None,
        zone: str | None = None,
        status: str | None = None,
    ) -> bool:
        """改一条线的 CLOCK 状态。只改传进来的字段，其余不动。"""
        sets: list[str] = []
        params: list[Any] = []
        if ref_bits is not None:
            sets.append("ref_bits = ?")
            params.append(max(0, min(3, int(ref_bits))))
        if zone is not None:
            sets.append("zone = ?")
            params.append(str(zone))
        if status is not None:
            sets.append("status = ?")
            params.append(str(status))
        if not sets:
            return False
        params.append(str(thread_id))
        with self._cursor() as conn:
            cur = conn.execute(
                f"UPDATE thread SET {', '.join(sets)} WHERE thread_id = ?", tuple(params)
            )
            return cur.rowcount > 0

    def threads_in_zone(self, chat_id: str, zone: str) -> list[dict[str, Any]]:
        """某个区里的线，**按 seq 升序**（CLOCK 的环形顺序）。"""
        with self._cursor() as conn:
            rows = conn.execute(
                """SELECT * FROM thread
                   WHERE chat_id = ? AND zone = ? AND status != 'merged'
                   ORDER BY seq ASC""",
                (chat_id, str(zone)),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["entities"] = _load_list(item.get("entities"))
            item["states"] = None
            out.append(item)
        return out

    def decay_ref_bits(
        self,
        chat_id: str,
        *,
        zones: tuple[str, ...] = ("main", "heap"),
        exclude_thread_id: str | None = None,
    ) -> int:
        """全体降温（每次换入一条新线时调一次）。返回被降的条数。

        `MAX(ref_bits - 1, 0)`：SQLite 的 `max()` 两参数形式是标量函数。
        """
        if not zones:
            return 0
        marks = ", ".join("?" for _ in zones)
        params: list[Any] = [*[str(z) for z in zones], str(chat_id)]
        sql = (
            f"UPDATE thread SET ref_bits = MAX(ref_bits - 1, 0) "
            f"WHERE zone IN ({marks}) AND chat_id = ? AND status = 'active'"
        )
        if exclude_thread_id:
            sql += " AND thread_id != ?"
            params.append(str(exclude_thread_id))
        with self._cursor() as conn:
            return conn.execute(sql, tuple(params)).rowcount

    def clock_pos(self, chat_id: str) -> int:
        """CLOCK 指针停在哪（seq）。没有行 = 0（从头扫）。"""
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT clock_pos FROM chat_cursor WHERE chat_id = ?", (chat_id,)
            ).fetchone()
        return int(row["clock_pos"]) if row is not None else 0

    def set_clock_pos(self, chat_id: str, pos: int) -> None:
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO chat_cursor (chat_id, active_thread_id, clock_pos, updated_at)
                   VALUES (?, NULL, ?, ?)
                   ON CONFLICT(chat_id) DO UPDATE SET
                       clock_pos = excluded.clock_pos,
                       updated_at = excluded.updated_at""",
                (chat_id, int(pos), _iso()),
            )

    def all_chat_ids(self) -> list[str]:
        """所有出现过话题线的 chat_id（维护/迁移用）。"""
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT DISTINCT chat_id FROM thread"
            ).fetchall()
        return [str(r["chat_id"]) for r in rows]

    def set_entities(self, thread_id: str, names: Iterable[str]) -> bool:
        """**整体替换**一条线的实体列表（只给维护脚本用，正常路径用 add_entities）。

        为什么需要它：英文 OCR 曾把 Overall/Table/Please 这类普通词当实体写进线里，
        这些词留在线上会让**以后任何英文截图都归进这条线**。清理只能整体重写。
        """
        clean = sorted({str(n).strip() for n in names if str(n).strip()})
        with self._cursor() as conn:
            cur = conn.execute(
                "UPDATE thread SET entities = ? WHERE thread_id = ?",
                (json.dumps(clean, ensure_ascii=False), str(thread_id)),
            )
            return cur.rowcount > 0

    def add_entities(self, thread_id: str, names: Iterable[str]) -> list[str]:
        """给一条线**累积**实体（只增不减）。返回**新增**的那些。

        ⚠️ 为什么只增不减：实体是"独立于语境"的（第 43.3），
        能安全缓存。而**指代不能缓存** —— 那条界限在本模块之外保证
        （调用方只应把 `entity_extractor` 抽出的实体传进来）。
        """
        existing = self.get_thread(thread_id)
        if existing is None:
            raise ValueError(f"没有这条线：{thread_id}")
        current = list(existing["entities"])
        seen = set(current)
        added: list[str] = []
        for raw in names:
            name = (str(raw) or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            added.append(name)
        if added:
            with self._cursor() as conn:
                conn.execute(
                    "UPDATE thread SET entities = ?, updated_at = ? WHERE thread_id = ?",
                    (json.dumps(current + added, ensure_ascii=False), _iso(), thread_id),
                )
        return added

    def append_state(self, thread_id: str, label: str, *, detail: str = "") -> bool:
        """给线的**状态链**追加一个状态。返回是否真的加了。

        ## 用户的设计（2026-10-18）

        > 把逻辑链用数组来表示……数组的每一个节点都是**持续更新的状态**。

        ```
        ["某公司天才少年计划", "已发邮件", "某公司要求补充文档", "已提交文档"]
         ↑ 表头（稳定）                                  ↑ 最新
        ```

        ## 两条刻意的规则

        1. **只增不减** —— 状态是历史，删了就丢逻辑链。
           （要"改"就再追加一个新的，让链自然表达"从 A 变成 B"。）
        2. **连续重复不加** —— 用户连说三句"还在准备"，
           链上不该出现三个"在准备"（那就是在浪费注意力，用户明确反对）。
        """
        name = (str(label) or "").strip()
        if not name:
            return False
        existing = self.get_thread(thread_id)
        if existing is None:
            raise ValueError(f"没有这条线：{thread_id}")
        chain = list(existing["states"])
        if chain and chain[-1] == name:
            return False          # 连续重复 → 不加
        chain.append(name)
        with self._cursor() as conn:
            conn.execute(
                "UPDATE thread SET states = ?, updated_at = ? WHERE thread_id = ?",
                (json.dumps(chain, ensure_ascii=False), _iso(), thread_id),
            )
        return True

    def get_states(self, thread_id: str) -> list[str]:
        """线的状态链（`[0]` 是表头，`[-1]` 是当前状态）。"""
        thread = self.get_thread(thread_id)
        return list(thread["states"]) if thread else []

    # ------------------------------------------------------------ 状态链压缩
    #
    # 用户 2026-10-18：
    #   > 逻辑链太长了肯定是要截断的。最极端情况无非就是一整个会话内都在和你说一个主题。
    #   > 我在想要不要把这么多无用的中间状态压缩成一句长点的话。
    #
    #   > 会话内压缩只会由**长期记忆兜底**。
    #
    # 所以压缩是**安全的**：原文（`raw_message`）永不删，
    # 巩固后的经验进 `condensed`。状态链只是"摘要"，压粗了不丢信息。
    #
    # ⚠️ 但**表头（states[0]）永远不压** —— 它是这条线的身份，
    #    `thread_router` 的 `title_overlap` 靠它。压掉了线就认不出来了。

    def compress_states(
        self,
        thread_id: str,
        *,
        keep_last: int = 10,
        min_compress: int = 10,
        preview: int = 3,
    ) -> bool:
        """把**早期的中间状态**压成一个摘要节点。返回是否真的压了。

        参数：
            keep_last     链尾保留几条（近期的进展，不压）
            min_compress  至少积累这么多条早期状态才值得压（避免频繁压）
            preview       摘要里列几个代表

        ## 压完长什么样

        ```
        压缩前： [表头, s1, s2, ..., s25]              （27 个节点）
        压缩后： [表头, （早期 15 步：s1、s2、s3…）, s16..s25]   （13 个节点）
        ```

        **表头保留**、**摘要占 1 个节点**、**最近 `keep_last` 条原样保留**。

        ## 反复压缩会怎样

        摘要节点**会被下一次压缩吸收**（它也在"早期"里），
        所以链不会越压越多。代价是摘要的细节会逐层变粗 ——
        这正是"多尺度"该有的样子，而且原文一直都在。
        """
        if keep_last < 1:
            raise ValueError("keep_last 至少为 1")
        thread = self.get_thread(thread_id)
        if thread is None:
            raise ValueError(f"没有这条线：{thread_id}")
        chain = list(thread["states"])
        if len(chain) <= 1:
            return False

        header, body = chain[0], chain[1:]
        if len(body) <= keep_last + min_compress:
            return False

        old = body[:-keep_last]
        kept = body[-keep_last:]

        # ⚠️ 旧摘要**不参与"代表"**，但它的**步数要累加**。
        #
        # 不剥掉会得到嵌套摘要：
        #   （早期 21 步：（早期 17 步：状态00、状态01…）、状态17、状态18…）
        # 又长又难读。剥掉之后：
        #   （早期 21 步：状态17、状态18、状态19…）
        #
        # 但步数必须**累计**，否则第一次压掉的 17 步会从记忆里消失
        # （"总共走到第几步"是有用信息）。
        old_summaries = [x for x in old if x.startswith(STATE_SUMMARY_PREFIX)]
        plain = [x for x in old if not x.startswith(STATE_SUMMARY_PREFIX)]
        total_steps = len(plain) + sum(_summary_step_count(x) for x in old_summaries)

        # ★ 摘要取 **首、中、尾**，不是"前 3 个"。
        #
        # ⚠️ 这是修一个真缺陷：原来 `shown = plain[:preview]` 只取最早的几个，
        #    于是**压 25 步和压 10 步的摘要文字几乎一样**
        #    （都只显示"打算申请、看了报名条件、开始补项目…"），
        #    被压掉的中段和末段**完全不可见**。
        #
        #    实测（30 步的"某公司申请"链）："发了申请书""催了一次"这些关键节点消失了。
        #
        #    用户要的是"压缩成**一句长点的话**"（§47.1），不是"前几个 + 省略号"。
        if len(plain) <= preview:
            shown = list(plain)
        else:
            candidates = [plain[0], plain[len(plain) // 2], plain[-1]]
            shown = []
            for item in candidates:
                if item not in shown:
                    shown.append(item)
        summary = f"（早期 {total_steps} 步：{' … '.join(shown)}）"

        new_chain = [header, summary] + kept
        with self._cursor() as conn:
            conn.execute(
                "UPDATE thread SET states = ?, updated_at = ? WHERE thread_id = ?",
                (json.dumps(new_chain, ensure_ascii=False), _iso(), thread_id),
            )
        return True

    def assign_thread(self, message_ids: Iterable[str], thread_id: str) -> int:
        """把若干条消息挂到某条线上（**澄清之后回填**用）。返回改了几条。"""
        ids = [str(m) for m in message_ids if m]
        if not ids:
            return 0
        if self.get_thread(thread_id) is None:
            raise ValueError(f"没有这条线：{thread_id}")
        placeholders = ",".join("?" for _ in ids)
        with self._cursor() as conn:
            cur = conn.execute(
                f"UPDATE raw_message SET thread_id = ? WHERE id IN ({placeholders})",
                (thread_id, *ids),
            )
            return cur.rowcount

    def last_message_at(self, thread_id: str) -> str | None:
        """这条线**最后一条消息**的时间（ISO 字符串）；空线返回 None。

        给"连续性"判断用（第 43 节 ④'）：距上一条多久，
        决定这条消息算不算"顺着讲"。
        """
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT received_at FROM raw_message WHERE thread_id = ? "
                "ORDER BY received_at DESC, rowid DESC LIMIT 1",
                (thread_id,),
            ).fetchone()
        return str(row["received_at"]) if row else None

    def messages_of_thread(
        self, thread_id: str, *, limit: int = 200, newest_first: bool = False
    ) -> list[dict[str, Any]]:
        """一条线里的消息（默认按时间**升序**）。

        `newest_first=True` 时倒序 —— 图展开要"从最新点往外走"，
        所以需要"最新 N 条"而不是"最早 N 条"。
        """
        order = "DESC" if newest_first else "ASC"
        with self._cursor() as conn:
            rows = conn.execute(
                f"""SELECT * FROM raw_message WHERE thread_id = ?
                    ORDER BY received_at {order}, rowid {order} LIMIT ?""",
                (thread_id, int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ 入站
    def ingest(
        self,
        *,
        chat_id: str,
        text: str,
        sender: str = SENDER_USER,
        platform_message_id: str | None = None,
        received_at: datetime | None = None,
        sequence: int | None = None,
        meta: dict | None = None,
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        """收下一条平台原始消息，并决定它**属于哪一轮**。

        这就是评审那六条反例的落点：

        | 反例 | 靠什么满足 |
        |---|---|
        | 同一平台消息重放不触发第二轮 | `(chat_id, platform_message_id)` 唯一索引 → `duplicate` |
        | 三条连续输入只触发一次回答 | 三条都是 `appended`，**不在这时调模型** |
        | 原始三条都可回溯 | 三条都写进了 `raw_message` |
        | 生成中收到新消息不改已发起的轮次 | 见 `generating` 就**新建一轮** |

        返回：`{action, turn_id, message_id, message_ids, status}`
        """
        if sender not in _SENDERS:
            raise ValueError(f"sender 必须是 {_SENDERS} 之一，收到 {sender!r}")
        if not chat_id:
            raise ValueError("chat_id 不能为空")
        if not (text or "").strip():
            raise ValueError("text 不能为空（空白消息不该进消息模型）")

        moment = received_at or _now()
        with self._cursor() as conn:
            # ---- ① 收下这条消息（有平台 id 时**顺带原子去重**）
            #
            # ⚠️ 这里有两个我踩过的坑，都记下来：
            #
            # 坑 1（**真 bug**）：我第一版把"插入"写在 `if platform_message_id:` 里面 ——
            #   于是**没有平台 id 的消息从来没被插入过**，但函数照样返回 `new_turn`，
            #   轮次也建了、还被挂上了一个**根本不存在**的 message_id。
            #   是测试里那条"没带 id 的消息"断言把它抓出来的
            #   （`raw_message` 计数一直是 3，而调用返回 new_turn —— 对不上）。
            #   **教训：分支里只该放"去重"，不该把"插入"也关进去。**
            #
            # 坑 2（原来的竞态）：原来是"先 SELECT 查有没有、再 INSERT" ——
            #   两个进程同时查、都查不到、都去插，第二个会撞唯一索引抛异常。
            #   改成 `INSERT OR IGNORE`，**冲突交给数据库裁决**（实测冲突时 `rowcount == 0`）。
            #   这正是本项目 P1-2 的教训：去重交给数据库，别在应用层先查后插。
            message_id = str(uuid.uuid4())
            if platform_message_id:
                cur = conn.execute(
                    """INSERT OR IGNORE INTO raw_message
                       (id, platform_message_id, chat_id, sender, text_raw,
                        received_at, sequence, turn_id, thread_id, meta)
                       VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)""",
                    (message_id, platform_message_id, chat_id, sender, text.strip(),
                     _iso(moment), sequence, thread_id,
                     json.dumps(meta or {}, ensure_ascii=False)),
                )
                if cur.rowcount == 0:
                    # 别人已经收下过这条消息 → 什么都不做（反例 3）
                    prior = conn.execute(
                        """SELECT * FROM raw_message
                           WHERE chat_id = ? AND platform_message_id = ?""",
                        (chat_id, platform_message_id),
                    ).fetchone()
                    prior_turn = prior["turn_id"] if prior else None
                    return {
                        "action": INGEST_DUPLICATE,
                        "turn_id": prior_turn,
                        "message_id": prior["id"] if prior else None,
                        "message_ids": self._message_ids(conn, prior_turn),
                        "status": self._turn_status(conn, prior_turn),
                        "thread_id": prior["thread_id"] if prior else thread_id,
                    }
            else:
                # 没有平台 id：无法判重（如实接受），但**消息必须落库**
                conn.execute(
                    """INSERT INTO raw_message
                       (id, platform_message_id, chat_id, sender, text_raw,
                        received_at, sequence, turn_id, thread_id, meta)
                       VALUES (?, NULL, ?, ?, ?, ?, ?, NULL, ?, ?)""",
                    (message_id, chat_id, sender, text.strip(),
                     _iso(moment), sequence, thread_id,
                     json.dumps(meta or {}, ensure_ascii=False)),
                )

            # ---- ② 决定它属于哪一轮（**必须在插入之后**，否则会白建空轮次）
            turn_id = self._pick_open_turn(conn, chat_id, moment)

            # ---- ③ 把消息挂到轮次上
            conn.execute(
                "UPDATE raw_message SET turn_id = ? WHERE id = ?",
                (turn_id, message_id),
            )

            # ---- ③' ★ 消息进了线，线的"最近说过"时间要跟着走
            #
            # ⚠️ 这是个**真 bug 的修复**（图展开时发现的）：
            #    `thread.updated_at` 原来只在 `create_thread` / `add_entities` 时更新，
            #    于是它反映的是"建线时间"，不是"最近一条消息的时间"。
            #    图展开的同距离排序（第 42.7）用的就是这个字段，
            #    不修的话"最近说过的线"排序是错的。
            #
            # 用**消息的 received_at** 而不是 `now`：
            # 补录旧消息时不该把线"刷成新的"。
            if thread_id:
                conn.execute(
                    "UPDATE thread SET updated_at = ? WHERE thread_id = ?",
                    (_iso(moment), thread_id),
                )

            # ---- ④ 挂到轮次上
            ids = self._message_ids(conn, turn_id)
            ids.append(message_id)
            conn.execute(
                "UPDATE turn_envelope SET message_ids = ? WHERE turn_id = ?",
                (json.dumps(ids, ensure_ascii=False), turn_id),
            )
            status = self._turn_status(conn, turn_id)
            action = INGEST_NEW_TURN if len(ids) == 1 else INGEST_APPENDED
            return {
                "action": action, "turn_id": turn_id, "message_id": message_id,
                "message_ids": ids, "status": status, "thread_id": thread_id,
            }

    def _pick_open_turn(self, conn: sqlite3.Connection, chat_id: str,
                        moment: datetime) -> str:
        """找该挂到哪一轮；没有合适的就新开一轮。

        ⚠️ 这里是反例 6（"生成中收到新消息不改变已发起的轮次"）的落点：
           看到 `generating` 且**没卡太久** → **不追加**，另开一轮。
        """
        row = conn.execute(
            """SELECT * FROM turn_envelope
               WHERE chat_id = ? AND status IN (?, ?)
               ORDER BY opened_at DESC LIMIT 1""",
            (chat_id, TURN_AGGREGATING, TURN_GENERATING),
        ).fetchone()

        if row is not None:
            if row["status"] == TURN_AGGREGATING:
                return str(row["turn_id"])
            # `generating`：只有在"卡太久"（进程中断）时才复用它，
            # 否则必须另开一轮 —— 已经交给模型的轮次不能被后面的消息改变。
            opened = _parse(row["opened_at"])
            if opened is not None and (moment - opened).total_seconds() < _STUCK_GENERATING_S:
                pass        # 落到下面开新轮次
            else:
                # 判定为中断：标成 abandoned，也开新轮次（不复用，避免语义混淆）
                conn.execute(
                    "UPDATE turn_envelope SET status = ? WHERE turn_id = ?",
                    (TURN_ABANDONED, row["turn_id"]),
                )

        turn_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO turn_envelope
               (turn_id, chat_id, message_ids, composite_text, opened_at, status)
               VALUES (?, ?, '[]', '', ?, ?)""",
            (turn_id, chat_id, _iso(moment), TURN_AGGREGATING),
        )
        return turn_id

    @staticmethod
    def _message_ids(conn: sqlite3.Connection, turn_id: str | None) -> list[str]:
        if not turn_id:
            return []
        row = conn.execute(
            "SELECT message_ids FROM turn_envelope WHERE turn_id = ?", (turn_id,)
        ).fetchone()
        if row is None:
            return []
        try:
            data = json.loads(row["message_ids"] or "[]")
        except json.JSONDecodeError:
            return []
        return [str(x) for x in data] if isinstance(data, list) else []

    @staticmethod
    def _turn_status(conn: sqlite3.Connection, turn_id: str | None) -> str:
        if not turn_id:
            return ""
        row = conn.execute(
            "SELECT status FROM turn_envelope WHERE turn_id = ?", (turn_id,)
        ).fetchone()
        return str(row["status"]) if row else ""

    # ------------------------------------------------------------ 该不该回答
    def should_close(self, turn_id: str, *,
                     now: datetime | None = None) -> dict[str, Any]:
        """现在能不能把这一轮交出去（"用户说完了吗"）。

        两条判据（用户用 CSMA/CA 类比过）：

            · 静默窗口（2.5s）—— 从**最后一条消息**算起，被新消息重置
            · 最大窗口（9s）  —— 从**第一条消息**算起，**绝不重置**

        谁先满足听谁的。这就是 CSMA/CA 里"最大退避/放弃等待"的角色，
        防"用户一直说、永远不回"。
        """
        moment = now or _now()
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM turn_envelope WHERE turn_id = ?", (turn_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"没有这个轮次：{turn_id}")
            ids = self._message_ids(conn, turn_id)
            last = conn.execute(
                """SELECT received_at FROM raw_message
                   WHERE turn_id = ? ORDER BY received_at DESC, rowid DESC LIMIT 1""",
                (turn_id,),
            ).fetchone()

        opened = _parse(row["opened_at"])
        last_at = _parse(last["received_at"]) if last else opened
        elapsed_total = (moment - opened).total_seconds() if opened else 0.0
        elapsed_silent = (moment - last_at).total_seconds() if last_at else 0.0

        if elapsed_silent >= config.MESSAGE_SILENT_WINDOW_S:
            reason = CLOSE_SILENT
        elif elapsed_total >= config.MESSAGE_MAX_WINDOW_S:
            reason = CLOSE_MAX
        else:
            reason = CLOSE_NOT_YET

        return {
            "should_close": reason != CLOSE_NOT_YET,
            "reason": reason,
            "elapsed_silent": round(elapsed_silent, 3),
            "elapsed_total": round(elapsed_total, 3),
            "message_count": len(ids),
            "message_ids": ids,
            "status": str(row["status"]),
        }

    def composite_text(self, turn_id: str) -> str:
        """把一轮里的多条用户消息拼成"一个完整意图"。

        ⚠️ 这是**交给模型的那一份**，不是 raw_message 的替代 ——
        原文永久保留在 `raw_message` 里（评审反例 2）。
        """
        with self._cursor() as conn:
            rows = conn.execute(
                """SELECT text_raw FROM raw_message
                   WHERE turn_id = ? AND sender = ?
                   ORDER BY received_at, rowid""",
                (turn_id, SENDER_USER),
            ).fetchall()
            text = "\n".join(str(r["text_raw"]) for r in rows)
            conn.execute(
                "UPDATE turn_envelope SET composite_text = ? WHERE turn_id = ?",
                (text, turn_id),
            )
        return text

    def close_turn(self, turn_id: str, *, now: datetime | None = None) -> str:
        """关闭聚合、转入生成。返回拼好的 `composite_text`。

        之后再来的消息**不会**追加到这一轮（`_pick_open_turn` 会另开一轮）。
        """
        text = self.composite_text(turn_id)
        with self._cursor() as conn:
            conn.execute(
                """UPDATE turn_envelope
                   SET status = ?, closed_at = ? WHERE turn_id = ?""",
                (TURN_GENERATING, _iso(now), turn_id),
            )
        return text

    # ------------------------------------------------------------ 回答与分片
    def add_answer(self, turn_id: str, full_text: str, *, model: str = "",
                   persona_id: str = "") -> dict[str, Any]:
        """写**完整回答**（一轮一条）。

        ★ 反例 4 的落点：回答分几片发送，**记忆入库只认这一条**。
        ★ 幂等：一轮已经有回答时**返回原来那条**，不新建、不报错
          （重试/重放不许产出第二条 —— 唯一索引 `idx_answer_turn` 兜底）。
        """
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM answer WHERE turn_id = ?", (turn_id,)
            ).fetchone()
            if row is not None:
                return {"answer_id": row["answer_id"], "created": False,
                        "full_text": row["full_text"]}
            answer_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO answer
                   (answer_id, turn_id, full_text, model, persona_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (answer_id, turn_id, full_text, model, persona_id, _iso()),
            )
            conn.execute(
                "UPDATE turn_envelope SET status = ? WHERE turn_id = ?",
                (TURN_ANSWERED, turn_id),
            )
        return {"answer_id": answer_id, "created": True, "full_text": full_text}

    def add_chunks(self, answer_id: str, texts: list[str]) -> list[dict[str, Any]]:
        """登记发送分片（`seq` 从 1 开始）。

        ★ 反例 5 的落点：`(answer_id, seq)` 唯一索引 ——
          第二片失败后重试**不会重复第一片**（同 seq 返回原来那条）。
        """
        out: list[dict[str, Any]] = []
        with self._cursor() as conn:
            for index, text in enumerate(texts, start=1):
                row = conn.execute(
                    "SELECT * FROM delivery_chunk WHERE answer_id = ? AND seq = ?",
                    (answer_id, index),
                ).fetchone()
                if row is not None:
                    out.append({"chunk_id": row["id"], "seq": index,
                                "status": row["send_status"], "created": False})
                    continue
                chunk_id = str(uuid.uuid4())
                conn.execute(
                    """INSERT INTO delivery_chunk
                       (id, answer_id, seq, text, send_status, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (chunk_id, answer_id, index, text, CHUNK_PENDING, _iso()),
                )
                out.append({"chunk_id": chunk_id, "seq": index,
                            "status": CHUNK_PENDING, "created": True})
        return out

    def mark_chunk(self, chunk_id: str, *, status: str,
                   platform_message_id: str | None = None,
                   error: str = "") -> bool:
        """记分片的发送结果（成功/失败）。失败可幂等重试，不重复发前一片。"""
        if status not in (CHUNK_PENDING, CHUNK_SENT, CHUNK_FAILED):
            raise ValueError(f"未知的分片状态：{status!r}")
        with self._cursor() as conn:
            cur = conn.execute(
                """UPDATE delivery_chunk
                   SET send_status = ?, platform_message_id = COALESCE(?, platform_message_id),
                       attempts = attempts + 1, last_error = ?, updated_at = ?
                   WHERE id = ?""",
                (status, platform_message_id, error, _iso(), chunk_id),
            )
            return cur.rowcount > 0

    def pending_chunks(self, answer_id: str) -> list[dict[str, Any]]:
        """还没发成功的分片（按 seq 升序）—— 重试时只发这些。"""
        with self._cursor() as conn:
            rows = conn.execute(
                """SELECT * FROM delivery_chunk
                   WHERE answer_id = ? AND send_status != ?
                   ORDER BY seq""",
                (answer_id, CHUNK_SENT),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ 查询（测试与排查用）
    def get_turn(self, turn_id: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM turn_envelope WHERE turn_id = ?", (turn_id,)
            ).fetchone()
        return dict(row) if row else None

    def messages_of_turn(self, turn_id: str) -> list[dict[str, Any]]:
        """这一轮的所有原始消息（**原话，按时间序**）—— 反例 2 靠它验证。"""
        with self._cursor() as conn:
            rows = conn.execute(
                """SELECT * FROM raw_message WHERE turn_id = ?
                   ORDER BY received_at, rowid""",
                (turn_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_answer(self, turn_id: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM answer WHERE turn_id = ?", (turn_id,)
            ).fetchone()
        return dict(row) if row else None

    def chunks_of_answer(self, answer_id: str) -> list[dict[str, Any]]:
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT * FROM delivery_chunk WHERE answer_id = ? ORDER BY seq",
                (answer_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def counts(self) -> dict[str, int]:
        """各表各有多少行（排查"到底记了什么"第一眼要看这个）。"""
        with self._cursor() as conn:
            return {
                name: int(conn.execute(f"SELECT COUNT(*) AS n FROM {name}").fetchone()["n"])
                for name in ("raw_message", "turn_envelope", "answer", "delivery_chunk",
                             "thread", "chat_cursor")
            }
