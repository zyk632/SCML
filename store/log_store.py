"""日志层存储（海马体）。

规格来源：ARCHITECTURE.md §3.1 签名 / §5.1 SQLite Schema / §5.3 记忆类型分布

铁律（CODING_STANDARDS §二.2）：**全项目的 SQL 只出现在 store/ 这两个文件里**。
业务代码一律不直接写 SQL，改 schema 时改动半径就锁死在 store/。

另一个容易写错的地方：`type='seed'` 的 protected 语义是**代码守卫**，不是 SQL 约束
（§5.3 写的是「由代码守卫永不归档」）。所以 mark_archived / mark_consolidated
会主动把 seed 排除掉，而不是指望调用方记得。
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config
from store import migrations

# §5.3：只有这几种 type 允许进日志层。
# lesson / bridge 不在这里——它们是巩固产物，物理落在浓缩层（§5.1 的 v1.11 说明）。
LOG_MEMORY_TYPES: tuple[str, ...] = (
    "user_msg", "assistant_msg", "reflection", "observation", "seed",
)

# 永不参与巩固 / 归档降级的类型（protected）
PROTECTED_TYPES: frozenset[str] = frozenset({"seed"})

# ★ P1-10：schema 版本与迁移表。
#
# ⚠️ **给老库加不上 CHECK 约束** —— 这是 SQLite 的限制，不是漏了：
#    `ALTER TABLE ... ADD CONSTRAINT` 在 SQLite 里不存在，CHECK 只能写在 CREATE TABLE 里。
#    所以：
#      · **新建的库** → 下面的 `_SCHEMA_SQL` 直接建出带 CHECK 的表
#      · **已存在的老库** → 拿不到 CHECK；要加只能**重建表**（有真实破坏风险）
#    决定：新库有、老库保留现状，并在 `store/migrations.py` 的模块 docstring 里写明理由。
#    （Python 侧本来就在查这些字段，见 `add()` 的校验。）
_SCHEMA_VERSION = 1
_MIGRATION_STORE = "log_store"

# §5.1 的建表语句，逐列对齐，不增不减。
#
# ★ P1-10 加的三条 CHECK（只对**新建**的库生效）：
#     type IN (...)            —— 附录 J 的枚举
#     intent_trust IN (...)    —— 可信度只有 high / low 两档
#     consolidated / archived IN (0,1)、importance 在 [0,1]
#   为什么值得加：现在全靠 Python 侧 `add()` 校验，
#   而**任何绕过 `add()` 的写入路径**（迁移脚本、手工 INSERT、别的工具）都能写进脏数据。
#   数据库层约束是**最后一道**防线。
_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS memories (
    id           TEXT PRIMARY KEY,
    session_id   TEXT,
    -- ★ 2026-10-25：Thread 跨 Session 的**真列**（不再只躺在 meta 里）。
    --   为什么要有它：`session_id` 回答"这件事发生在哪个 epoch"，
    --   `thread_id` 回答"这条线跨 epoch 的原文在哪"。两者不是一回事，
    --   把后者塞进 JSON 只能靠表达式索引，且"最近 N 条"这种按线取尾巴的查询
    --   在 SQL 层没法干净表达（见 query_by_thread 的注释）。
    thread_id    TEXT,
    content      TEXT NOT NULL,
    importance   REAL DEFAULT 0.5 CHECK (importance >= 0.0 AND importance <= 1.0),
    timestamp    TEXT NOT NULL,
    -- CHECK 写成**单行**：多行的话，"删掉所有含 CHECK 的行"这种故障注入
    -- 会留下续行的括号片段、把 SQL 弄成语法错（注入就变成"崩掉"而不是"断言失败"）。
    type         TEXT NOT NULL CHECK (type IN ('user_msg','assistant_msg','reflection','observation','seed')),
    domain       TEXT,
    source_ref   TEXT,
    embedding    BLOB,
    intent_trust TEXT DEFAULT 'high' CHECK (intent_trust IN ('high','low')),
    consolidated INTEGER DEFAULT 0 CHECK (consolidated IN (0,1)),
    archived     INTEGER DEFAULT 0 CHECK (archived IN (0,1)),
    meta         TEXT
);
CREATE INDEX IF NOT EXISTS idx_mem_ts      ON memories(timestamp);
CREATE INDEX IF NOT EXISTS idx_mem_cons    ON memories(consolidated);
CREATE INDEX IF NOT EXISTS idx_mem_domain  ON memories(domain);
CREATE INDEX IF NOT EXISTS idx_mem_session ON memories(session_id);

-- 常驻偏好：不靠检索，每轮回答都注入。scope 先只有 private。
CREATE TABLE IF NOT EXISTS standing_rule (
    rule_id      TEXT PRIMARY KEY,
    key          TEXT NOT NULL,
    value        TEXT NOT NULL,
    scope        TEXT NOT NULL DEFAULT 'user'
                 CHECK (scope IN ('global','user','thread')),
    owner_id     TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'active'
                 CHECK (status IN ('active','inactive')),
    priority     INTEGER NOT NULL DEFAULT 50,
    source_refs  TEXT NOT NULL DEFAULT '[]',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_standing_active
    ON standing_rule(scope, owner_id, key) WHERE status = 'active';
"""

# 允许写入的列，防止调用方塞进一个不存在的字段名（比如误写 content_）
_ALLOWED_COLUMNS: frozenset[str] = frozenset({
    "id", "session_id", "thread_id", "content", "importance", "timestamp", "type",
    "domain", "source_ref", "embedding", "intent_trust", "consolidated",
    "archived", "meta",
})

_DEFAULT_PATH: Path | None = None


def _resolve_default_path() -> Path:
    """默认库路径。DATA_DIR 可以在运行期被改，所以这里延迟求值而不是模块导入时定死。"""
    global _DEFAULT_PATH
    if _DEFAULT_PATH is None:
        _DEFAULT_PATH = config.LOG_DB_PATH
    return _DEFAULT_PATH


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _encode_embedding(vector: Any) -> bytes | None:
    """把向量序列化成 BLOB。

    用 Json+float32 的紧凑写法：先转 float32 再 tobytes，比 pickle 可移植，
    也不会因为 numpy 大版本变化读不回来。
    """
    if vector is None:
        return None
    import numpy as np

    arr = np.asarray(vector, dtype=np.float32).ravel()
    return arr.tobytes()


def _decode_embedding(blob: bytes | None) -> list[float]:
    if not blob:
        return []
    import numpy as np

    return np.frombuffer(blob, dtype=np.float32).tolist()


class LogStore:
    """日志层。所有原始记忆记录都在这里。

    可以当模块级函数用的写法（路线图批次 1 的验收命令就是这样）：
        from store.log_store import LogStore
        s = LogStore()          # 不传路径 = 用 config.LOG_DB_PATH
        i = s.add({...})
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else _resolve_default_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        with self._cursor() as conn:
            self._migrate_rule_scopes(conn)

    # ------------------------------------------------------------ 连接与建表

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=config.SQLITE_TIMEOUT_S)
        conn.row_factory = sqlite3.Row
        return conn

    def _apply_pragmas(self, conn: sqlite3.Connection) -> None:
        """并发相关的 PRAGMA。每次连接都要设，因为 PRAGMA 是**连接级**的。

        · `journal_mode=WAL` —— 允许多读 + 一写并行；默认模式下一次写锁全库，
          多进程会退化成串行并偶发 "database is locked"（见 巩固与并发架构.md 第五节）
        · `busy_timeout` —— 遇到锁时等一会儿再报错，而不是立刻失败
        · `synchronous=NORMAL` —— WAL 下的推荐值：断电最多丢最后一个事务，
          但省掉每次提交的 fsync。对一个"记忆层"来说这是合适的取舍
        · `foreign_keys=ON` —— SQLite 默认不开外键约束，这里打开防止以后加关系表时踩坑
        """
        if config.SQLITE_WAL:
            # 注意：journal_mode 的返回值才是真实生效的模式。
            # 网络盘 / 某些文件系统上 WAL 会失败并静默回落到 delete 模式，
            # 所以这里不假设成功。
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            applied = (mode[0] if mode else "").lower()
            if applied != "wal":
                # 不抛异常（功能仍可用，只是并发变差），但要说清楚
                print(f"[log_store] 警告：WAL 模式没生效，当前是 {applied!r}；"
                      f"多进程并发下可能出现锁等待")
        conn.execute(f"PRAGMA busy_timeout={int(config.SQLITE_TIMEOUT_S * 1000)}")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")

    @contextlib.contextmanager
    def _cursor(self) -> Iterator[sqlite3.Connection]:
        """开一个连接、用完保证关掉。

        ⚠️ 这里**必须显式 close**，不能用 `with sqlite3.connect(...) as conn:`。
        后者在 Python 里只负责提交/回滚事务，**不会关闭连接**——连接一直开着，
        Windows 就会锁住 .db 文件，于是"删掉工作目录重跑"会 PermissionError，
        幂等性（CODING_STANDARDS §五 / 六.4）直接被破坏。这是真踩过的坑。
        """
        conn = self._connect()
        try:
            self._apply_pragmas(conn)
            with conn:
                yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------ 作用域迁移
    #
    # 2026-10-28：`shared/private` 改名成 `global/user`。
    # 为什么改：画像、工具都用 `global/user/thread`，规则再来一套说法，
    # 页面和文档就得记两份。现在统一（`shared`→全局默认、`private`→这个用户）。
    #
    # ⚠️ CHECK 约束改不了名字，只能重建表（SQLite 的限制）；整个操作在**一个事务**里，
    #    失败就整体回滚，不会留下半张表。
    _SCOPE_ALIASES = {"shared": "global", "private": "user",
                      "global": "global", "user": "user", "thread": "thread"}

    @classmethod
    def _norm_scope(cls, scope: str) -> str:
        """旧名字也能用（`shared`/`private`），统一成新名字。"""
        return cls._SCOPE_ALIASES.get(str(scope or "").strip(), str(scope or "").strip())

    def _migrate_rule_scopes(self, conn: sqlite3.Connection) -> None:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='standing_rule'"
        ).fetchone()
        if row is None:
            return
        ddl = str(row[0] or "")
        if "'global'" in ddl:
            return                     # 已经是新表
        conn.executescript("""
            BEGIN;
            ALTER TABLE standing_rule RENAME TO standing_rule_old;
            CREATE TABLE standing_rule (
                rule_id      TEXT PRIMARY KEY,
                key          TEXT NOT NULL,
                value        TEXT NOT NULL,
                scope        TEXT NOT NULL DEFAULT 'user'
                             CHECK (scope IN ('global','user','thread')),
                owner_id     TEXT NOT NULL DEFAULT '',
                status       TEXT NOT NULL DEFAULT 'active'
                             CHECK (status IN ('active','inactive')),
                priority     INTEGER NOT NULL DEFAULT 50,
                source_refs  TEXT NOT NULL DEFAULT '[]',
                created_at   TEXT NOT NULL,
                updated_at   TEXT NOT NULL
            );
            INSERT INTO standing_rule
                (rule_id, key, value, scope, owner_id, status, priority,
                 source_refs, created_at, updated_at)
            SELECT rule_id, key, value,
                   CASE scope WHEN 'shared' THEN 'global'
                              WHEN 'private' THEN 'user'
                              ELSE scope END,
                   owner_id, status, priority, source_refs, created_at, updated_at
            FROM standing_rule_old;
            DROP TABLE standing_rule_old;
            CREATE UNIQUE INDEX IF NOT EXISTS idx_standing_active
                ON standing_rule(scope, owner_id, key) WHERE status = 'active';
            COMMIT;
        """)

    def _init_schema(self) -> None:
        """建表建索引 + 跑迁移。幂等：跑多少次结果都一样（CODING_STANDARDS §五）。

        P1-10 之后，迁移不再靠散落的幂等判据，而是走 `store/migrations.py` 的版本表。

        ⚠️ **不登记"基线版本"** —— 所有库（新、老）都从版本 0 开始按序跑迁移。
        为什么：
          · 迁移函数本身是幂等的（`ALTER TABLE ADD COLUMN` 前先 `PRAGMA table_info` 查），
            新库跑一遍是空操作，没有代价；
          · 如果给新库登记一个高基线，那些迁移就会被**登记动作本身跳过** ——
            这正是我第一版写错的地方（`_SCHEMA_VERSION = 1` 当基线 → 迁移永远不跑）。
        版本号只用来回答"这个库跑过哪些迁移"，不用来"跳过检查"。
        """
        with self._cursor() as conn:
            conn.executescript(_SCHEMA_SQL)
            migrations.apply_migrations(
                conn, store=_MIGRATION_STORE, migrations=_MIGRATIONS)
            # 老库的 meta / thread_id 列由迁移补，索引必须放在迁移之后建；
            # 放在 _SCHEMA_SQL 里会在“还没有这些列”的老库上直接报错。
            #
            # ⚠️ 表达式索引 `idx_mem_thread`（json_extract(meta,'$.thread_id')）
            #    已经由 m003 换成真列索引 —— 留着它只会多一份写放大，且它是
            #    **另一份真值**（哪次写入忘了同步 meta 就会和列不一致）。
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_mem_thread_id "
                "ON memories(thread_id)"
            )

    @staticmethod
    def _m001_add_meta(conn: sqlite3.Connection) -> None:
        """给老库补 `meta TEXT` 扩展列（P1：新字段塞这里，免得每加一个想法都 ALTER）。"""
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(memories)")}
        if "meta" not in existing:
            conn.execute("ALTER TABLE memories ADD COLUMN meta TEXT")

    @staticmethod
    def _m002_standing_owner(conn: sqlite3.Connection) -> None:
        """常驻规则加 owner_id：private=用户级，thread=<thread_id>，shared=基类。"""
        existing = {
            row["name"] for row in conn.execute("PRAGMA table_info(standing_rule)")
        }
        if "owner_id" not in existing:
            conn.execute(
                "ALTER TABLE standing_rule ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''"
            )
        conn.execute("DROP INDEX IF EXISTS idx_standing_active")
        conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_standing_active
               ON standing_rule(scope, owner_id, key) WHERE status = 'active'"""
        )

    @staticmethod
    def _m003_thread_column(conn: sqlite3.Connection) -> None:
        """把 `thread_id` 从 meta 里搬成**真列**（2026-10-25，会话交接审计 P0-1 方案 A）。

        为什么值得单独一列（而不只是"JSON 里能取出来就行"）：

        1. **查询语义**：按线取原文要的是"这条线**最近** N 条"。
           只靠 `json_extract` 也能写，但 ORDER BY 的索引利用很差；
           有真列 + 普通索引时，"按线倒序取尾巴"是索引扫描。
        2. **少一处真值**：表达式索引把 `meta.thread_id` 又复制了一份；
           一旦某次写入忘了同步 meta，两份就不一致，而**不一致不会报错**。

        回填只抄 `meta` 里**已经写着**的值 —— 这不是"猜线"（审计明确允许老数据为空），
        只是把同一个值换个位置。真的没有线的行保持 NULL，谁也不替它编一个。
        """
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(memories)")}
        if "thread_id" not in existing:
            conn.execute("ALTER TABLE memories ADD COLUMN thread_id TEXT")
        conn.execute(
            """UPDATE memories SET thread_id = json_extract(meta, '$.thread_id')
               WHERE thread_id IS NULL
                 AND meta IS NOT NULL
                 AND json_extract(meta, '$.thread_id') IS NOT NULL"""
        )
        # 表达式索引换成真列索引：留着旧的只会多一份写放大，且它是**第二份真值**。
        conn.execute("DROP INDEX IF EXISTS idx_mem_thread")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mem_thread_id ON memories(thread_id)"
        )

    # ------------------------------------------------------------ 写入

    def add(self, memory: dict) -> str:
        """写入一条记忆，返回 id。

        `memory` 是 ARCHITECTURE §3.1 定义的 dict（缺的字段走默认值）：
            {id, session_id, content, importance, timestamp, type, domain,
             source_ref, embedding, intent_trust, consolidated, archived, meta}
        """
        if not isinstance(memory, dict):
            raise TypeError("add() 只接受 dict，请传 ARCHITECTURE §3.1 定义的 memory dict")
        if not memory.get("content"):
            raise ValueError("记忆内容不能为空")

        mem_type = memory.get("type") or "observation"
        if mem_type not in LOG_MEMORY_TYPES:
            raise ValueError(
                f"type='{mem_type}' 不是日志层合法类型，只能是 {', '.join(LOG_MEMORY_TYPES)}；"
                "lesson/bridge 属于浓缩层，请用 CondensedStore.add"
            )

        unknown = set(memory) - _ALLOWED_COLUMNS
        if unknown:
            raise ValueError(f"memory dict 里有未知字段 {sorted(unknown)}；新字段请放进 meta")

        # ★ Thread 跨 Session：`thread_id` 既可以在 meta 里（历史写法，
        #   写入方都是 `extra={"thread_id": ...}`），也可以作为顶层字段传进来。
        #   两处**必须合成一个值**，否则会出现"meta 有、列没有"的行 ——
        #   那种行在按线查原文时会**悄悄消失**（最坏的一类错：不报错，只是少几条）。
        meta_value = memory.get("meta")
        meta_thread = (
            str(meta_value.get("thread_id") or "")
            if isinstance(meta_value, dict) else ""
        )
        thread_id = str(memory.get("thread_id") or meta_thread or "") or None
        if (
            memory.get("thread_id") and meta_thread
            and str(memory["thread_id"]) != meta_thread
        ):
            # 两处给了不一样的值：这是调用方的 bug。**不许二选一糊过去** ——
            # 选谁都会让另一处悄悄变成假话（而假话正是"按线取不到"的来源）。
            raise ValueError(
                f"thread_id 冲突：顶层={memory['thread_id']!r}，"
                f"meta={meta_thread!r}；只能有一处真值"
            )
        if thread_id and not meta_thread:
            # 顶层给了、meta 里没有 → 补进 meta。理由：列是**派生**的，
            # 两处必须是同一个值；只写一边就会有人读到旧值（而且不会报错）。
            meta_value = (
                {**meta_value, "thread_id": thread_id}
                if isinstance(meta_value, dict) else {"thread_id": thread_id}
            )

        row: dict[str, Any] = {
            "id": memory.get("id") or str(uuid.uuid4()),
            "session_id": memory.get("session_id"),
            "thread_id": thread_id,
            "content": memory["content"],
            "importance": float(memory.get("importance", 0.5)),
            "timestamp": memory.get("timestamp") or _utcnow_iso(),
            "type": mem_type,
            "domain": memory.get("domain"),
            "source_ref": memory.get("source_ref"),
            "embedding": _encode_embedding(memory.get("embedding")),
            "intent_trust": memory.get("intent_trust") or "high",
            "consolidated": int(memory.get("consolidated", 0)),
            "archived": int(memory.get("archived", 0)),
            "meta": json.dumps(meta_value, ensure_ascii=False)
            if isinstance(meta_value, (dict, list))
            else meta_value,
        }

        placeholders = ", ".join("?" for _ in row)
        columns = ", ".join(row)
        with self._cursor() as conn:
            try:
                # ⚠️ 这里**不能**用 `INSERT OR REPLACE`（P1-9，外部审查提出，我复核成立）。
                #
                # `INSERT OR REPLACE` 的语义是「**删掉旧行再插新行**」，不是"更新"：
                #   ① 未在本次 INSERT 里出现的列会被**重置为默认值**（不是保留旧值）；
                #   ② 它会**静默成功** —— 调用方以为在"补写"，实际把老记录抹了。
                #
                # 对本表尤其危险：`meta` 列上游被明确设计成"**只增不改的预留位**"
                # （见 CODING_STANDARDS / 需求：新字段放 meta，不动前 N 列）。
                # 一次 REPLACE 就能把 meta 连同 consolidated / archived 一起抹掉。
                #
                # 而且日志层是**不可变日志**：同一条记忆不该被重写。
                # 所以改成普通 INSERT —— 主键冲突时**报错**，让调用方看见，
                # 而不是静默把历史抹掉（「不许静默失败」）。
                conn.execute(
                    f"INSERT INTO memories ({columns}) VALUES ({placeholders})",
                    tuple(row.values()),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(
                    f"记忆 id 已存在：{row['id']}（日志层是不可变日志，不允许覆盖）"
                ) from exc
        return row["id"]

    # ------------------------------------------------------------ 读取

    def get(self, mem_id: str) -> dict | None:
        """按 id 读取一条；不存在返回 None。"""
        with self._cursor() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (mem_id,)).fetchone()
        return self._to_dict(row) if row else None

    def get_many(self, ids: list[str]) -> dict[str, dict]:
        """批量按 id 取（**一次查询**）。

        为什么需要：压缩页按 `source_refs` 回查原文时，一页可能有十几条、
        整块几十页 —— 逐条 `get()` 实测要 349ms（每轮都跑，不能接受）。
        这里用一条 `IN (...)` 拿完，再在内存里按页组装。
        """
        wanted = [str(x) for x in (ids or []) if x]
        if not wanted:
            return {}
        out: dict[str, dict] = {}
        # SQLite 的占位符上限（999）留余量，分批查
        for start in range(0, len(wanted), 800):
            chunk = wanted[start:start + 800]
            placeholders = ", ".join("?" for _ in chunk)
            with self._cursor() as conn:
                rows = conn.execute(
                    f"SELECT * FROM memories WHERE id IN ({placeholders})",
                    tuple(chunk),
                ).fetchall()
            for row in rows:
                item = self._to_dict(row)
                out[str(item["id"])] = item
        return out

    def list_unconsolidated(self, limit: int = 100) -> list[dict]:
        """未巩固记录，供 M2 巩固使用。

        排除两类：已巩固的（consolidated=1）、protected 的（seed）。
        不排除已归档的——归档只表示「脱钩了、检索不参与」，它仍是巩固的历史材料。
        """
        placeholders = ", ".join("?" for _ in PROTECTED_TYPES)
        with self._cursor() as conn:
            rows = conn.execute(
                f"""SELECT * FROM memories
                    WHERE consolidated = 0 AND type NOT IN ({placeholders})
                    ORDER BY timestamp ASC LIMIT ?""",
                (*sorted(PROTECTED_TYPES), int(limit)),
            ).fetchall()
        return [self._to_dict(r) for r in rows]

    def query_recent(self, limit: int = 20) -> list[dict]:
        """按时间倒序取最近若干条，供近因加权与调试查看。"""
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT * FROM memories ORDER BY timestamp DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [self._to_dict(r) for r in rows]

    def query_by_session(self, session_id: str, limit: int = 100) -> list[dict]:
        """按会话过滤（P6 跨会话检索用）。走 idx_mem_session 索引。"""
        with self._cursor() as conn:
            rows = conn.execute(
                """SELECT * FROM memories WHERE session_id = ?
                   ORDER BY timestamp ASC LIMIT ?""",
                (session_id, int(limit)),
            ).fetchall()
        return [self._to_dict(r) for r in rows]

    def put_standing_rule(
        self,
        key: str,
        value: str,
        *,
        scope: str = "private",
        owner_id: str = "",
        source_refs: list[str] | None = None,
        priority: int = 50,
    ) -> dict:
        """新增/更新一条常驻规则；同一个 scope+owner+key **原地覆盖**。

        不保留版本号：个人偏好只关心“现在这条是什么”。旧值直接丢掉，
        只保留 `created_at` 和最新的 `updated_at` / `source_refs`。
        """
        key = str(key or "").strip()
        value = str(value or "").strip()
        if not key or not value:
            raise ValueError("常驻规则的 key/value 不能为空")
        scope = self._norm_scope(scope)
        if scope not in ("global", "user", "thread"):
            raise ValueError(f"未知 scope：{scope}（可用 global / user / thread）")
        owner_id = str(owner_id or "")
        if scope == "thread" and not owner_id:
            raise ValueError("thread 级常驻规则必须给 owner_id")
        now = datetime.now(timezone.utc).isoformat()
        refs = json.dumps(list(source_refs or []), ensure_ascii=False)
        with self._cursor() as conn:
            row = conn.execute(
                """SELECT rule_id FROM standing_rule
                   WHERE scope = ? AND owner_id = ? AND key = ?
                     AND status = 'active' LIMIT 1""",
                (scope, owner_id, key),
            ).fetchone()
            if row is not None:
                rule_id = str(row["rule_id"])
                conn.execute(
                    """UPDATE standing_rule
                       SET value = ?, priority = ?, source_refs = ?, updated_at = ?
                       WHERE rule_id = ?""",
                    (value, int(priority), refs, now, rule_id),
                )
                return {"rule_id": rule_id, "key": key, "value": value,
                        "scope": scope, "owner_id": owner_id,
                        "priority": int(priority), "updated": True}
            rule_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO standing_rule
                   (rule_id, key, value, scope, owner_id, status, priority,
                    source_refs, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)""",
                (rule_id, key, value, scope, owner_id, int(priority),
                 refs, now, now),
            )
        return {"rule_id": rule_id, "key": key, "value": value,
                "scope": scope, "owner_id": owner_id,
                "priority": int(priority), "updated": False}

    def list_standing_rules(
        self, scope: str = "user", owner_id: str = ""
    ) -> list[dict]:
        """按作用域取 active 常驻规则（不走向量检索）。

        `scope` 接受新名（global/user/thread）和旧名（shared/private）。
        """
        normalized = self._norm_scope(scope)
        with self._cursor() as conn:
            rows = conn.execute(
                """SELECT * FROM standing_rule
                   WHERE scope = ? AND owner_id = ? AND status = 'active'
                   ORDER BY priority DESC, updated_at DESC""",
                (normalized, str(owner_id or "")),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_all_standing_rules(self, *, include_inactive: bool = False,
                                owner_id: str | None = None) -> list[dict]:
        """**跨作用域**列出全部规则（页面用；`effective_standing_rules` 是给 prompt 用的）。"""
        sql = "SELECT * FROM standing_rule"
        where, params = [], []
        if not include_inactive:
            where.append("status = 'active'")
        if owner_id is not None:
            where.append("owner_id = ?")
            params.append(str(owner_id))
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY scope, priority DESC, updated_at DESC"
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def effective_standing_rules(self, thread_id: str = "") -> list[dict]:
        """按继承顺序解析：global 默认 < user 用户 < thread 覆盖。

        同 key 只保留最具体的一层；不同 key 继续继承。
        """
        layers: list[dict] = []
        layers.extend(self.list_standing_rules("global", ""))
        layers.extend(self.list_standing_rules("user", ""))
        if thread_id:
            layers.extend(self.list_standing_rules("thread", str(thread_id)))

        # 后面的层覆盖前面的同名 key；保留最终生效项。
        effective: dict[str, dict] = {}
        for rule in layers:
            effective[str(rule["key"])] = rule
        return sorted(
            effective.values(),
            key=lambda r: (-int(r.get("priority") or 0),
                           str(r.get("updated_at") or "")),
        )

    def deactivate_standing_rule(
        self, key: str, scope: str = "user", owner_id: str = ""
    ) -> bool:
        """按 key 停用规则；返回是否真的改动了。"""
        with self._cursor() as conn:
            cur = conn.execute(
                """UPDATE standing_rule SET status = 'inactive',
                   updated_at = ? WHERE scope = ? AND owner_id = ? AND key = ?
                     AND status = 'active'""",
                (datetime.now(timezone.utc).isoformat(),
                 self._norm_scope(scope), str(owner_id or ""), key),
            )
            return cur.rowcount > 0

    def query_by_thread(
        self,
        thread_id: str,
        limit: int = 1000,
        *,
        before: str | None = None,
        types: tuple[str, ...] | None = None,
    ) -> list[dict]:
        """按逻辑线取记录，**跨 session**，返回这条线**最近的** `limit` 条（按时间升序）。

        Session 是上下文 epoch，Thread 可以跨 epoch；如果先按 session 过滤，
        新 epoch 就看不到旧 epoch 的同一条线，交接设计会名不副实。

        ## ⚠️ 这条查询修过一个"不报错的错"

        旧写法是 `ORDER BY timestamp ASC LIMIT n`，调用方再取 `[-limit:]`。
        线上一旦超过 1000 条，取到的是**最早**的 1000 条，再从中切尾巴 ——
        于是回答 prompt 里进的是"很久以前",**而不是最近**，而且一切看起来正常。

        现在的写法是**先倒序取最近的 n 条、再翻回升序**：
        调用方拿到的就是"最近 n 条，从旧到新"。

        `before`：只看这个时刻（含）之前的 —— 给"再往前翻一页"用。
        边界上的同时间戳可能**重复出现**（不丢条），调用方按 `id` 去重即可。
        `types`：只取这些类型（如 `("user_msg","assistant_msg")`）。
        过滤放在 SQL 里，否则"最近 24 条对话"会被 `reflection` 之类的行挤掉。
        """
        if not thread_id:
            return []
        where = ["thread_id = ?"]
        params: list[Any] = [str(thread_id)]
        if before:
            where.append("timestamp <= ?")
            params.append(str(before))
        if types:
            marks = ", ".join("?" for _ in types)
            where.append(f"type IN ({marks})")
            params.extend(str(t) for t in types)
        params.append(max(1, int(limit)))
        sql = (
            "SELECT * FROM memories WHERE "
            + " AND ".join(where)
            + " ORDER BY timestamp DESC, rowid DESC LIMIT ?"
        )
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        # 倒序取"最近"，再翻回"从旧到新"：调用方（recent_history / prompt）
        # 一贯按时间升序理解，不能让它去猜方向。
        return [self._to_dict(r) for r in reversed(rows)]

    def query_by_domain(self, domain: str, limit: int = 100) -> list[dict]:
        """按领域标签取记录（领域门控 G.3 的排查用）。"""
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT * FROM memories WHERE domain = ? ORDER BY timestamp DESC LIMIT ?",
                (domain, int(limit)),
            ).fetchall()
        return [self._to_dict(r) for r in rows]

    def count(self, include_archived: bool = True) -> int:
        """总条数。"""
        sql = "SELECT COUNT(*) AS n FROM memories"
        if not include_archived:
            sql += " WHERE archived = 0"
        with self._cursor() as conn:
            return int(conn.execute(sql).fetchone()["n"])

    def stats(self) -> dict:
        """分层统计，给验证脚本和可视化用。"""
        with self._cursor() as conn:
            total = int(conn.execute("SELECT COUNT(*) AS n FROM memories").fetchone()["n"])
            cons = int(
                conn.execute("SELECT COUNT(*) AS n FROM memories WHERE consolidated = 1")
                .fetchone()["n"]
            )
            arch = int(
                conn.execute("SELECT COUNT(*) AS n FROM memories WHERE archived = 1")
                .fetchone()["n"]
            )
            sessions = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT session_id) AS n FROM memories WHERE session_id IS NOT NULL"
                ).fetchone()["n"]
            )
        return {
            "total": total, "consolidated": cons, "archived": arch,
            "unconsolidated": total - cons, "sessions": sessions,
        }

    # ------------------------------------------------------------ 状态标记

    def mark_consolidated(self, ids: list[str]) -> int:
        """标记「已被巩固」。返回真正被改动的条数。

        seed 记录被跳过——protected 语义（§5.3）。
        """
        targets = [i for i in ids if i]
        if not targets:
            return 0
        skipped = self._protected_ids(targets)
        targets = [i for i in targets if i not in skipped]
        if not targets:
            return 0
        placeholders = ", ".join("?" for _ in targets)
        with self._cursor() as conn:
            cur = conn.execute(
                f"UPDATE memories SET consolidated = 1 WHERE id IN ({placeholders})",
                tuple(targets),
            )
            return cur.rowcount

    def unarchive(self, ids: list[str]) -> int:
        """把归档的记录**恢复**到可检索状态。返回改了几条。

        ## 为什么必须有这个（对称性，也是"可撤销"原则）

        `mark_archived` 是**巩固后脱钩**和**选择性巩固**（T2.3）的工具。
        而那两个判断**都可能误判** —— 尤其 T2.3 是按 `importance` 阈值筛的，
        阈值本身是小样本估的（见 `config.CONSOLIDATE_MIN_IMPORTANCE` 的注释）。

        **误判必须有退路。** 没有反向操作 = "错了就永久错"，而且用户看不见。
        这与项目原则一致：**不许静默失败**，也不许**不可逆**的静默失败。

        T2.3 的 `consolidation_disposition` 也要一起清掉，否则
        `_pending()` 仍然会跳过它，取消归档等于没取消。
        """
        targets = [i for i in ids if i]
        if not targets:
            return 0
        placeholders = ", ".join("?" for _ in targets)
        with self._cursor() as conn:
            cur = conn.execute(
                f"""UPDATE memories
                    SET archived = 0,
                        meta = json_remove(COALESCE(meta, '{{}}'),
                                           '$.consolidation_disposition')
                    WHERE id IN ({placeholders})""",
                tuple(targets),
            )
            return cur.rowcount

    def mark_disposition(self, ids: list[str], disposition: str) -> int:
        """写一个**独立于 archived/consolidated** 的处置状态。

        审计 2026-10-20 指出：低价值段只标 `archived`，`_pending()` 仍会
        把它当"未巩固"重新扫；`archived` 同时承担"检索隐藏"和"已处置"
        两个语义，是混淆的。这里用 `meta.consolidation_disposition` 单独记，
        不动 `consolidated`（它只表示"成功提取过"）。
        """
        targets = [i for i in ids if i]
        if not targets:
            return 0
        placeholders = ", ".join("?" for _ in targets)
        with self._cursor() as conn:
            cur = conn.execute(
                f"""UPDATE memories
                    SET meta = json_set(COALESCE(meta, '{{}}'),
                                        '$.consolidation_disposition', ?)
                    WHERE id IN ({placeholders})""",
                (str(disposition), *targets),
            )
            return cur.rowcount

    def mark_archived(self, ids: list[str]) -> int:
        """巩固后脱钩：检索默认不再命中。返回真正被改动的条数。

        `type='seed'` 由这里的代码守卫永不归档（§3.1 / §5.3）。
        """
        targets = [i for i in ids if i]
        if not targets:
            return 0
        skipped = self._protected_ids(targets)
        targets = [i for i in targets if i not in skipped]
        if not targets:
            return 0
        placeholders = ", ".join("?" for _ in targets)
        with self._cursor() as conn:
            cur = conn.execute(
                f"UPDATE memories SET archived = 1 WHERE id IN ({placeholders})",
                tuple(targets),
            )
            return cur.rowcount

    def _protected_ids(self, ids: list[str]) -> set[str]:
        """挑出这批 id 里属于 protected 类型的那些。"""
        placeholders = ", ".join("?" for _ in ids)
        type_placeholders = ", ".join("?" for _ in PROTECTED_TYPES)
        with self._cursor() as conn:
            rows = conn.execute(
                f"""SELECT id FROM memories
                    WHERE id IN ({placeholders}) AND type IN ({type_placeholders})""",
                (*ids, *sorted(PROTECTED_TYPES)),
            ).fetchall()
        return {r["id"] for r in rows}

    # ------------------------------------------------------------ 转换

    @staticmethod
    def _to_dict(row: sqlite3.Row) -> dict:
        data = dict(row)
        data["embedding"] = _decode_embedding(data.get("embedding"))
        if data.get("meta"):
            try:
                data["meta"] = json.loads(data["meta"])
            except (TypeError, json.JSONDecodeError):
                # 不是 JSON 就原样返回，不要让一条脏数据炸掉整个检索
                pass
        return data


# ★ P1-10：迁移清单（**定义在类之后** —— 第一版放在 `_SCHEMA_SQL` 旁边，
#   那里 `LogStore` 还没定义，引用它的静态方法会 `NameError`）。
_MIGRATIONS: list = [
    (1, "add_meta_column", LogStore._m001_add_meta),
    (2, "standing_rule_owner", LogStore._m002_standing_owner),
    (3, "thread_id_column", LogStore._m003_thread_column),
]
