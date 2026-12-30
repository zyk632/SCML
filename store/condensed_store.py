"""浓缩层存储（新皮层）。

规格来源：ARCHITECTURE §3.1 签名 / §5.2 metadata / §6.1 增强加权

## 物理形态：**不用 ChromaDB，用 SQLite**

规格 §5.2 写的是 ChromaDB，但 `决策记录.md` 第三节记了改动的理由：
本机向量总量是几百到几千条，**暴力余弦是微秒级**，向量库的索引收益为零；
少一个依赖就少一个 Windows 安装坑。检索行为完全一致（都是余弦排序）。
这正是 DEVELOPMENT_PLAN §7 给的降级方案。

## 关键区分：浓缩层记录**不携带 session_id**

规格 §5.2 明文：
> "浓缩层记录**不携带 session_id** —— 它是**跨会话沉淀**的产物，
>  L1-L3 共享于同一用户的所有会话，**会话边界只存在于 L0 日志层**。"

## 三态（用户 2026-10-14 要求，见 `经验学习速度与三态.md`）

    一次观察就能提 L2（不等统计），但必须**标出它是假设还是已确认**：

        provisional（暂定）→ 注入时带"（推测）"标记，低置信
        established（确立）→ 正常注入
        rejected（已否定）→ 不再影响回答，**但记录保留**（反例集）

    为什么"否定"是改状态而不是删行：那一次观察是真实发生过的，永远有效；
    被否定的是**从它推出的经验**，不是观察到的事实。删了观察，
    将来还会再犯同样的错（因为证据被销毁了）。

## 五个增强加权（§6.1，逐项实现）

    score × w_lesson(1.5)    type=lesson
    score × w_bridge(1.5)    type=bridge，**且不受领域门控压制**
    score × w_gate(0.6)      domain ≠ query_domain
    score × w_suspect(0.3)   suspect=1
    score × α_m              突触稳态降噪（**只能乘分数，不能乘向量**）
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
from embedding import cosine_similarity

# 浓缩产物类型（§5.2）
TYPE_SUMMARY = "summary"
TYPE_LESSON = "lesson"
TYPE_BRIDGE = "bridge"
CONDENSED_TYPES: tuple[str, ...] = (TYPE_SUMMARY, TYPE_LESSON, TYPE_BRIDGE)

# L1 现象层的 domain 标记（规格：type=summary + domain=l1_stat）
DOMAIN_L1_STAT = "l1_stat"

# 三态（见 经验学习速度与三态.md）
STATUS_PROVISIONAL = "provisional"
STATUS_ESTABLISHED = "established"
STATUS_REJECTED = "rejected"
ALL_STATUSES: tuple[str, ...] = (STATUS_PROVISIONAL, STATUS_ESTABLISHED, STATUS_REJECTED)

# 证据等级
EVIDENCE_HYPOTHESIS = "hypothesis"    # 假设：观察次数少，是猜的
EVIDENCE_CONFIRMED = "confirmed"      # 已确认

_SCHEMA = """
CREATE TABLE IF NOT EXISTS condensed (
    id             TEXT PRIMARY KEY,
    summary        TEXT NOT NULL,
    embedding      BLOB,
    source_refs    TEXT,               -- JSON 数组：来源原始记忆 id（向下链）
    type           TEXT NOT NULL,      -- summary / lesson / bridge
    domain         TEXT,
    importance     REAL DEFAULT 0.5,
    created_at     TEXT NOT NULL,
    last_validated TEXT,
    usage_count    INTEGER DEFAULT 0,
    suspect        INTEGER DEFAULT 0,
    alpha          REAL DEFAULT 1.0,   -- 时间衰减系数 α_time ∈ (0,1]
    alpha_governance REAL DEFAULT 1.0, -- 人工/治理降权 α_gov ∈ (0,1]，与时间衰减分开
    principle      TEXT,               -- L3 原理引用（向上链）
    status         TEXT DEFAULT 'established',
    evidence_level TEXT DEFAULT 'confirmed',
    observations   INTEGER DEFAULT 0,  -- 支撑它的观察条数（不设门槛，只作标记）
    rejected_reason TEXT,
    extraction_path TEXT,              -- 规格 C.8：如 "L0→L2" / "L1+L3→L2"
    meta           TEXT
);
CREATE INDEX IF NOT EXISTS idx_cond_type    ON condensed(type);
CREATE INDEX IF NOT EXISTS idx_cond_domain  ON condensed(domain);
CREATE INDEX IF NOT EXISTS idx_cond_status  ON condensed(status);
CREATE INDEX IF NOT EXISTS idx_cond_principle ON condensed(principle);
CREATE INDEX IF NOT EXISTS idx_cond_source  ON condensed(source_refs);
"""

# ★ P1-8：**反向向上链的规范化表**。
#
# ## 为什么需要它（外部审查 P1-8，我复核成立）
#
# 反查"哪些浓缩记录引用了这条原始记忆"原本写的是：
#
#     WHERE source_refs LIKE '%"<id>"%'
#
# `EXPLAIN QUERY PLAN` **实测是 `SCAN condensed`（全表扫描）** ——
# 前导通配符让 `idx_cond_source` **完全用不上**，索引形同虚设。
#
# ## 为什么不改成 `json_each`
#
# 看着更"正规"，但它**同样要全表扫描**（表值函数走不了 B-tree 索引），
# 只是把"字符串匹配"换成"JSON 解析"——**只修了一半**。
#
# ## 本表的形状
#
# 一行 = 一条"浓缩记录 → 原始记忆"的引用边。于是反查就是**一次索引查找**：
#
#     SELECT condensed_id FROM source_ref WHERE memory_id = ?
#
# 顺带解决一个**正确性**问题：`LIKE '%"m1"%'` 会**子串误匹配**
# （`"m11"`、`"m1x"` 都含 `"m1"`），而规范化表是精确相等。
#
# ## ⚠️ 维护方式与"回填"
#
# 写入路径（`add` / `merge_sources`）在**同一个事务里**同步这张表，两边不会不一致。
# 老库（建表之前的数据）由 `_backfill_source_ref()` 补一次。
_SCHEMA_SOURCE_REF = """
CREATE TABLE IF NOT EXISTS source_ref (
    condensed_id TEXT NOT NULL,
    memory_id    TEXT NOT NULL,
    PRIMARY KEY (condensed_id, memory_id)
);
CREATE INDEX IF NOT EXISTS idx_sr_memory ON source_ref(memory_id);
CREATE INDEX IF NOT EXISTS idx_sr_cond   ON source_ref(condensed_id);
"""

_ALLOWED_COLUMNS: frozenset[str] = frozenset({
    "id", "summary", "embedding", "source_refs", "type", "domain", "importance",
    "created_at", "last_validated", "usage_count", "suspect", "alpha",
    "alpha_governance", "principle", "status", "evidence_level", "observations",
    "rejected_reason", "extraction_path", "meta",
})


def _now_iso() -> str:
    """毫秒精度。秒级精度会让"短窗口"的判断变得含糊（`store/job_store.py` 里踩过）。"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


def _encode(vector: Any) -> bytes | None:
    if vector is None:
        return None
    import numpy as np

    return np.asarray(vector, dtype=np.float32).ravel().tobytes()


def _decode(blob: bytes | None) -> list[float]:
    if not blob:
        return []
    import numpy as np

    return np.frombuffer(blob, dtype=np.float32).tolist()


class CondensedStore:
    """浓缩层。承载 summary / lesson / bridge 三类产物。"""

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
        """显式 close —— `with sqlite3.connect(...)` 不关连接，Windows 会锁库。"""
        conn = self._connect()
        try:
            if config.SQLITE_WAL:
                conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(f"PRAGMA busy_timeout={int(config.SQLITE_TIMEOUT_S * 1000)}")
            conn.execute("PRAGMA synchronous=NORMAL")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init(self) -> None:
        with self._cursor() as conn:
            conn.executescript(_SCHEMA)
            # 老库补列：alpha 原本同时承担"时间衰减"和"人工降权"，
            # 拆成 alpha_time（原 alpha） + alpha_governance。
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(condensed)")}
            if "alpha_governance" not in cols:
                conn.execute(
                    "ALTER TABLE condensed ADD COLUMN alpha_governance REAL DEFAULT 1.0"
                )
            # ★ P1-8：规范化表 + 老库回填
            conn.executescript(_SCHEMA_SOURCE_REF)
            self._backfill_source_ref(conn)

    def _backfill_source_ref(self, conn: sqlite3.Connection) -> int:
        """把老库里已有的 `source_refs` 补进规范化表（只做一次）。

        判定条件：`condensed` 里**有来源**的记录数 > `source_ref` 里**不同的浓缩 id** 数。
        相等就说明已经补过了 —— 这样重复调用是幂等的，不需要额外的迁移版本号。

        （P1-10 会给 schema 加正式的迁移版本号；在那之前用这个判据。）
        """
        need = conn.execute(
            "SELECT COUNT(*) AS n FROM condensed "
            "WHERE source_refs IS NOT NULL AND source_refs != '[]'"
        ).fetchone()["n"]
        have = conn.execute(
            "SELECT COUNT(DISTINCT condensed_id) AS n FROM source_ref"
        ).fetchone()["n"]
        if int(have) >= int(need):
            return 0

        rows = conn.execute(
            "SELECT id, source_refs FROM condensed "
            "WHERE source_refs IS NOT NULL AND source_refs != '[]'"
        ).fetchall()
        added = 0
        for row in rows:
            try:
                refs = json.loads(row["source_refs"] or "[]")
            except json.JSONDecodeError:
                continue      # 脏数据跳过（不让一行坏数据阻断整个迁移）
            for mem_id in refs:
                if not mem_id:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO source_ref (condensed_id, memory_id) "
                    "VALUES (?, ?)",
                    (str(row["id"]), str(mem_id)),
                )
                added += 1
        return added

    @staticmethod
    def _sync_source_ref(conn: sqlite3.Connection, condensed_id: str,
                         source_refs: list[str]) -> None:
        """把一条浓缩记录的来源**全量**同步进规范化表（同一事务内调用）。

        用"先删后插"而不是"只插新增"：来源列表在 `merge_sources` 里会合并，
        全量重建保证两边**永远一致**（少一个"只插不删"的漂移点）。
        """
        conn.execute("DELETE FROM source_ref WHERE condensed_id = ?", (condensed_id,))
        for mem_id in source_refs:
            if not mem_id:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO source_ref (condensed_id, memory_id) VALUES (?, ?)",
                (condensed_id, str(mem_id)),
            )

    # ------------------------------------------------------------ 写入
    def add(
        self,
        summary: str,
        embedding: list[float] | None = None,
        source_refs: list[str] | None = None,
        *,
        type: str = TYPE_SUMMARY,
        domain: str | None = None,
        importance: float = 0.5,
        last_validated: str | None = None,
        principle: str | None = None,
        status: str = STATUS_ESTABLISHED,
        evidence_level: str = EVIDENCE_CONFIRMED,
        observations: int = 0,
        extraction_path: str | None = None,
        alpha: float = 1.0,
        alpha_governance: float = 1.0,
        meta: dict | None = None,
        condensed_id: str | None = None,
    ) -> str:
        """写入一条浓缩记录，返回 id。签名对齐 §3.1。"""
        if not (summary or "").strip():
            raise ValueError("浓缩内容不能为空")
        if type not in CONDENSED_TYPES:
            raise ValueError(
                f"type='{type}' 不是合法浓缩类型，只能是 {', '.join(CONDENSED_TYPES)}"
            )
        if status not in ALL_STATUSES:
            raise ValueError(f"status='{status}' 非法，只能是 {', '.join(ALL_STATUSES)}")
        # α_m ∈ (0,1] —— 超出范围会让"降权"变成"放大"，那是另一个机制了
        alpha = float(alpha)
        if not (0.0 < alpha <= 1.0):
            raise ValueError(f"alpha 必须在 (0,1]，收到 {alpha}")
        alpha_governance = float(alpha_governance)
        if not (0.0 < alpha_governance <= 1.0):
            raise ValueError(
                f"alpha_governance 必须在 (0,1]，收到 {alpha_governance}"
            )

        row: dict[str, Any] = {
            "id": condensed_id or str(uuid.uuid4()),
            "summary": summary,
            "embedding": _encode(embedding),
            "source_refs": json.dumps(list(source_refs or []), ensure_ascii=False),
            "type": type,
            "domain": domain,
            "importance": min(1.0, max(0.0, float(importance))),
            "created_at": _now_iso(),
            "last_validated": last_validated,
            "usage_count": 0,
            "suspect": 0,
            "alpha": alpha,
            "alpha_governance": alpha_governance,
            "principle": principle,
            "status": status,
            "evidence_level": evidence_level,
            "observations": int(observations),
            "rejected_reason": None,
            "extraction_path": extraction_path,
            "meta": json.dumps(meta, ensure_ascii=False) if meta else None,
        }
        columns = ", ".join(row)
        placeholders = ", ".join("?" for _ in row)
        with self._cursor() as conn:
            try:
                # ⚠️ 这里**不能**用 `INSERT OR REPLACE`（P1-9，外部审查提出，我复核成立）。
                #
                # `INSERT OR REPLACE` = **先 DELETE 再 INSERT**。所以传一个已存在的
                # `condensed_id` 时，`add()` 里**没显式给值的列会被重置成默认值**：
                #
                #     alpha 1.0 ← 突触稳态降权被抹回"不降权"
                #     suspect 0 ← 纠错回路的可疑标记被抹掉
                #     usage_count 0 / last_validated NULL ← 使用统计清零
                #     status 'established' / evidence_level 'confirmed'
                #              ← **三态与证据等级被静默重置**（这是最严重的一条）
                #
                # 实测（反例测试）：先 `add(..., alpha=0.5)` 再用同一 id `add(...)`
                # → 该记录的 alpha 回到 1.0、status 回到默认值。
                #
                # 而且它**静默成功**，调用方看不出发生了什么。
                # 改成普通 INSERT：主键冲突就报错（「不许静默失败」）。
                conn.execute(
                    f"INSERT INTO condensed ({columns}) VALUES ({placeholders})",
                    tuple(row.values()),
                )
                # ★ P1-8：同一个事务里同步反向链的规范化表
                self._sync_source_ref(conn, row["id"], list(source_refs or []))
            except sqlite3.IntegrityError as exc:
                raise ValueError(
                    f"浓缩记录 id 已存在：{row['id']}"
                    "（要合并来源请用 merge_sources / add_or_merge，不要用 add 覆盖）"
                ) from exc
        return row["id"]

    # ------------------------------------------------------------ 读取
    def get(self, condensed_id: str) -> dict | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM condensed WHERE id = ?", (condensed_id,)
            ).fetchone()
        return self._to_dict(row) if row else None

    def list_all(self, *, include_rejected: bool = True) -> list[dict]:
        """取全部浓缩记录（检索与统计用）。

        `include_rejected=False` 用于**注入路径**：已否定的经验不该影响回答。
        但默认 True —— 因为"为什么没有 XX 这条经验"这类追问要能看到它。
        """
        sql = "SELECT * FROM condensed"
        if not include_rejected:
            sql += " WHERE status != ?"
            with self._cursor() as conn:
                rows = conn.execute(sql, (STATUS_REJECTED,)).fetchall()
        else:
            with self._cursor() as conn:
                rows = conn.execute(sql).fetchall()
        return [self._to_dict(r) for r in rows]

    def list_by_principle(self, principle: str, *, include_rejected: bool = False) -> list[dict]:
        """**向上/横向展开**：取同一原理下的全部记录（跨域等价类）。

        这是用户 2026-10-14 说的那条链：
        "命中 L2 → 向上翻到哲学原理 → 再翻到对应的例子"。
        """
        sql = "SELECT * FROM condensed WHERE principle = ?"
        params: list[Any] = [principle]
        if not include_rejected:
            sql += " AND status != ?"
            params.append(STATUS_REJECTED)
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [self._to_dict(r) for r in rows]

    def list_l1(self, session_id: str | None = None, limit: int = 10) -> list[dict]:
        """显式取 L1 统计（不参与常规检索，但**可查、可溯源**）。"""
        rows = self.list_all(include_rejected=True)
        out = [r for r in rows if r.get("domain") == DOMAIN_L1_STAT]
        if session_id:
            out = [
                r for r in out
                if str((r.get("meta") or {}).get("session_id") or "") == str(session_id)
            ]
        out.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        return out[: max(0, int(limit))]


    def find_by_source(self, memory_id: str, limit: int = 50) -> list[dict]:
        """**反向向上链**：哪些浓缩记录引用了这条原始记忆。

        为什么要它（`现象层与层间链评估.md` 第三节）：
        原始记录巩固后会被 `archived`（默认不参与检索），
        那时"从原始记录往上找"就是**唯一的发现路径** —— 它是**归档机制的配套**。

        ## ⚠️ 这里修的是 P1-8（外部审查提出，我复核成立）

        旧实现：

            WHERE source_refs LIKE '%"<id>"%'

        `EXPLAIN QUERY PLAN` **实测是 `SCAN condensed`（全表扫描）** ——
        前导通配符让 `idx_cond_source` 完全用不上。

        而且还有个**正确性**问题：`LIKE '%"m1"%'` 会**子串误匹配** ——
        `"m11"`、`"m1x"` 都含 `"m1"`，于是反查会返回**不相干的记录**。
        （这正是"用字符串存结构化数据"的典型代价。）

        现在走 `source_ref` 规范化表：**一次索引查找**（`idx_sr_memory`），
        且是精确相等。两件事一起解决。
        """
        with self._cursor() as conn:
            rows = conn.execute(
                """SELECT c.* FROM condensed AS c
                   JOIN source_ref AS s ON s.condensed_id = c.id
                   WHERE s.memory_id = ?
                   ORDER BY c.created_at DESC LIMIT ?""",
                (str(memory_id), int(limit)),
            ).fetchall()
        return [self._to_dict(r) for r in rows]

    def count(self, *, include_rejected: bool = True) -> int:
        sql = "SELECT COUNT(*) AS n FROM condensed"
        if not include_rejected:
            sql += " WHERE status != ?"
            with self._cursor() as conn:
                row = conn.execute(
                    sql, (STATUS_REJECTED,) if not include_rejected else ()
                ).fetchone()
        else:
            with self._cursor() as conn:
                row = conn.execute(sql).fetchone()
        return int(row["n"])

    def stats(self) -> dict[str, int]:
        """按类型 × 状态统计（排查"巩固到底产出了什么"第一眼要看这个）。"""
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT type, status, COUNT(*) AS n FROM condensed GROUP BY type, status"
            ).fetchall()
        out: dict[str, int] = {}
        for row in rows:
            out[f"{row['type']}/{row['status']}"] = int(row["n"])
        return out

    # ------------------------------------------------------------ 标签治理（用户手动）
    #
    # ★ 这一组是用户明确要求的能力（2026-10-15）：
    #   > 那肯定是要用户能改的
    #
    # 为什么必须有它：`principle` 是**分组键**，而巩固进程给它打的标签**可能错**。
    # 错标签**不报错**，只表现为"以后跨域连接变差"（无声错误）。
    # 所以"能改回来"是这个机制能被信任的前提 —— 没有撤销入口，
    # 一次错标就永久留在库里，而且没人看得见。
    #
    # ⚠️ 这一组全是**显式的人工动作**：没有任何地方会自动调用它们。
    # "能改"不等于"要你审" —— 默认什么都不发生。

    def list_principles(self) -> list[dict]:
        """列出用过的所有原理标签 + 各有多少条（治理第一眼要看的东西）。

        **包含 `principle` 为空的那些**（单独一档）——
        因为"有多少条没标签"这件事本身就是重要信息
        （它反映"AI 有多少经验没找到归属"）。
        """
        with self._cursor() as conn:
            rows = conn.execute(
                """SELECT COALESCE(principle, '') AS p, COUNT(*) AS n
                   FROM condensed GROUP BY p ORDER BY n DESC, p"""
            ).fetchall()
        return [{"principle": str(r["p"]), "count": int(r["n"])} for r in rows]

    def list_by_principle_exact(self, principle: str | None,
                                limit: int = 100) -> list[dict]:
        """按标签**精确**取记录（`None` 表示取"没有标签"的那些）。

        ⚠️ 与 `list_by_principle` 的区别：
            `list_by_principle(name)`  —— 取**某一个**标签的记录（横向展开用）
            本方法额外支持 `principle=None` —— 取"**没打标签**"的记录
        治理时最常要看的就是"有哪些没标签"，所以要专门给个入口。
        """
        with self._cursor() as conn:
            if principle is None:
                rows = conn.execute(
                    """SELECT * FROM condensed
                       WHERE principle IS NULL OR principle = ''
                       ORDER BY created_at DESC LIMIT ?""",
                    (int(limit),),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT * FROM condensed WHERE principle = ?
                       ORDER BY created_at DESC LIMIT ?""",
                    (principle, int(limit)),
                ).fetchall()
        return [self._to_dict(r) for r in rows]

    def set_principle(self, condensed_id: str, principle: str | None) -> bool:
        """改**一条**记录的标签（`None` = 撤掉标签）。

        这是"用户发现标错了，改回来"的最小动作。
        """
        with self._cursor() as conn:
            cur = conn.execute(
                "UPDATE condensed SET principle = ? WHERE id = ?",
                (principle or None, condensed_id),
            )
            return cur.rowcount > 0

    def rename_principle(self, old: str, new: str | None) -> int:
        """把**所有**用旧标签的记录改成新标签（`None` = 全部撤掉）。返回改了几条。

        这是用户实际最需要的那个动作：把"换元化标准形"合并进"分而治之"。

        ⚠️ **不动历史**：只改 `principle` 这一列，`summary` / `source_refs` /
        `created_at` 全部原样。也就是"给旧卡片换个归档抽屉"，不是改写它写了什么。
        这样即使改错了也能再改回来（可逆）。
        """
        with self._cursor() as conn:
            cur = conn.execute(
                "UPDATE condensed SET principle = ? WHERE principle = ?",
                (new or None, old),
            )
            return cur.rowcount

    # ------------------------------------------------------------ 检索（§3.1 / §6.1）
    def search(
        self,
        query_emb: list[float],
        top_k: int = 5,
        *,
        type_filter: list[str] | None = None,
        domain: str | None = None,
        include_rejected: bool = False,
        include_l1: bool = False,
        apply_enhance: bool = True,
    ) -> list[dict]:
        """查浓缩层。**增强加权（§6.1）在这里应用**，返回含 `score` / `source_refs`。

        五个加权的实现位置与理由：

            lesson ×1.5        —— "错误中提炼的经验应优先命中"（附录 G.1）
            bridge ×1.5        —— 且**不受领域门控压制**（G.3：跨域抽象即记忆精华）
            domain_gate ×0.6   —— 领域不匹配降权
            suspect ×0.3       —— 纠错回路标记过的降权（E.3-③）
            α_m                —— 突触稳态降噪

        ⚠️ **硬约束（规格把它标为"禁忌"）**：
        α_m 与所有倍率**必须乘在「分数」上，不得乘在「向量」上**。
        原因：余弦相似度对正数缩放不变 —— `cos(q, αv) = cos(q, v)`，
        **缩向量是零效果的空操作**。这条曾是真 bug（2026-09-12 修复，改 8 处 7 份文档）。
        """
        rows = self.list_all(include_rejected=include_rejected)

        scored: list[dict] = []
        for record in rows:
            if type_filter and record.get("type") not in type_filter:
                continue
            # L1 统计默认不参与常规检索：它是"垫底证据"，不是"经验卡"。
            # 要显式查（domain=l1_stat 或 include_l1=True）才返回。
            if (
                record.get("domain") == DOMAIN_L1_STAT
                and not include_l1
                and domain != DOMAIN_L1_STAT
            ):
                continue
            base = cosine_similarity(query_emb, record.get("embedding") or [])

            if not apply_enhance:
                scored.append({**record, "score": base, "base_score": base, "enhance": {}})
                continue

            # ★ 下面所有乘法都作用在 **base 分数** 上，绝不动向量
            enhance: dict[str, float] = {}

            lesson_w = 1.0
            if record.get("type") == TYPE_LESSON and float(config.FEATURE_LESSON):
                lesson_w = float(config.ENHANCE_W_LESSON)
            enhance["lesson"] = lesson_w

            bridge_w = 1.0
            if record.get("type") == TYPE_BRIDGE and float(config.FEATURE_BRIDGE):
                bridge_w = float(config.ENHANCE_W_BRIDGE)
            enhance["bridge"] = bridge_w

            # 领域门控：**桥记忆不受它压制**（规格 §6.1 明文）
            gate_w = 1.0
            gate_strength = float(config.FEATURE_DOMAIN_GATE)
            if (
                gate_strength < 1.0
                and domain
                and record.get("domain")
                and record.get("domain") != domain
                and record.get("type") != TYPE_BRIDGE   # ← bridge 豁免
            ):
                gate_w = gate_strength
            enhance["domain_gate"] = gate_w

            suspect_w = (
                float(config.ENHANCE_W_SUSPECT) if int(record.get("suspect") or 0) else 1.0
            )
            enhance["suspect"] = suspect_w

            alpha = float(record.get("alpha") or 1.0)
            alpha_gov = float(record.get("alpha_governance") or 1.0)
            enhance["alpha"] = alpha
            enhance["alpha_governance"] = alpha_gov

            # α 只乘分数，不乘向量（硬约束）；时间衰减与人工治理分开乘，
            # 这样 touch_usage() 重置 alpha 时不会抹掉人工降权。
            score = base * lesson_w * bridge_w * gate_w * suspect_w * alpha * alpha_gov
            scored.append({**record, "score": score, "base_score": base, "enhance": enhance})

        scored.sort(key=lambda m: (m["score"], m.get("created_at") or ""), reverse=True)
        return scored[: max(0, int(top_k))]

    # ------------------------------------------------------------ 去重（突触稳态降噪的写入侧）
    def dedup_check(self, embedding: list[float], threshold: float | None = None,
                    exclude_id: str | None = None) -> str | None:
        """查重：返回**已存在的**最相似记录的 id，没有就返回 None。

        ## 它同时干两件事（这是它必须早实现的原因）

        1. **规格 §6.1 的机制**：突触稳态降噪的**写入侧**，与检索侧的 `score × α_m` 配对
        2. **鲁棒性的幂等保证**：租约回收是"至少一次投递"，同一个任务可能被跑两遍
           → 不做查重就会**写出两条重复的浓缩记忆**（见 `鲁棒性设计.md` 第三节）

        所以它不是可选的优化，是**正确性要求**。
        """
        limit = config.DEDUP_SIMILARITY_THRESHOLD if threshold is None else float(threshold)
        best_id: str | None = None
        best = -1.0
        for record in self.list_all(include_rejected=True):
            if exclude_id and record.get("id") == exclude_id:
                continue
            sim = cosine_similarity(embedding, record.get("embedding") or [])
            if sim > best:
                best, best_id = sim, str(record.get("id"))
        if best_id is not None and best >= limit:
            return best_id
        return None

    def add_or_merge(
        self,
        summary: str,
        embedding: list[float] | None = None,
        source_refs: list[str] | None = None,
        **kwargs: Any,
    ) -> tuple[str, bool]:
        """**幂等写入**：先查重，重复就合并来源、不新建。

        返回 `(id, 是否新建)`。

        为什么需要它：任务被跑两遍时，第二遍必须**不产生新记录**。
        合并 `source_refs` 而不是覆盖 —— 两遍的来源可能不完全一样
        （比如第一遍用了 5 条原始记录、第二遍用了 6 条）。

        `observations` 在合并时按**独立来源条数**重算（不是"加一"）——
        这正好对上"三态"的需求：**来源变多才说明证据变强**，
        而"同一批来源被投递两遍"不该让证据变强（见 `merge_sources` 的 P0-3 说明）。
        """
        existing_id: str | None = None
        if embedding:
            existing_id = self.dedup_check(embedding)

        if existing_id:
            return self.merge_sources(existing_id, source_refs or []), False

        new_id = self.add(summary, embedding, source_refs, **kwargs)
        return new_id, True

    def merge_sources(self, condensed_id: str, source_refs: list[str]) -> str:
        """把新的来源合并进已有记录，并**按独立来源条数**重算 `observations`。

        ## ⚠️ 这里修的是 P0-3（外部审查抓出，我复核成立）

        旧代码是 `observations = 旧值 + 1` —— **无条件加一**。后果：

            传**完全相同的** `source_ref` 重放一次
            → observations 1→2 → `provisional` **升成** `established`

        而巩固是"**至少一次投递**"的后台任务，重放是**会发生**的
        （`verify_multiprocess.py` 里 `attempts>1` 实测出现过）。
        于是"重放一次"就把**一次观察**的假设变成了"已确认" ——
        **"记录数幂等" ≠ "认识状态幂等"**，而且全程不报错。

        ## 正确语义：`observations` = **独立来源的条数**

        不独立的东西数两遍，不会让证据变强。所以

            observations = len(去重后的 source_refs)

        这个定义带来两个**免费**的好处：
            · **重放天然幂等** —— 来源没变，条数就没变（不需要额外记账）
            · **计数与证据永远一致** —— `observations` 不可能和 `source_refs` 脱节
              （旧代码实测出现过 `observations=4` 而只有 3 条来源）

        ⚠️ 推导依据仍是 `CONFIRM_MIN_OBSERVATIONS`，所以**只加了新来源**才会升格，
        与"升级要靠独立证据"的意图一致。
        """
        record = self.get(condensed_id)
        if record is None:
            raise KeyError(f"没有 id={condensed_id} 的浓缩记录")
        merged = list(dict.fromkeys([*(record.get("source_refs") or []), *source_refs]))
        observations = len(merged)          # ← ★ 独立来源条数，不是"加一"
        status = record.get("status")
        evidence = record.get("evidence_level")
        # 观察次数增长 → 从"假设"升为"已确认"
        if status == STATUS_PROVISIONAL and observations >= config.CONFIRM_MIN_OBSERVATIONS:
            status = STATUS_ESTABLISHED
            evidence = EVIDENCE_CONFIRMED
        with self._cursor() as conn:
            conn.execute(
                """UPDATE condensed SET source_refs = ?, observations = ?,
                                        status = ?, evidence_level = ?
                   WHERE id = ?""",
                (json.dumps(merged, ensure_ascii=False), observations, status, evidence,
                 condensed_id),
            )
            # ★ P1-8：来源变了，同一事务里把规范化表也重建（全量，保证两边一致）
            self._sync_source_ref(conn, condensed_id, merged)
        return condensed_id

    # ------------------------------------------------------------ 状态与标记
    def set_status(self, condensed_id: str, status: str, reason: str | None = None) -> bool:
        """改状态。**"否定"走这里，不删行。**

        用户原话："等我明确说不准这样了……把这个经验从经验层剔除了，**只保留在现象层**"。
        实现上是 `status='rejected'` —— 不再影响回答，但记录保留，理由存档。
        """
        if status not in ALL_STATUSES:
            raise ValueError(f"status='{status}' 非法，只能是 {', '.join(ALL_STATUSES)}")
        with self._cursor() as conn:
            cur = conn.execute(
                "UPDATE condensed SET status = ?, rejected_reason = ? WHERE id = ?",
                (status, reason, condensed_id),
            )
            return cur.rowcount > 0

    def reject(self, condensed_id: str, reason: str = "") -> bool:
        """用户否定这条经验（立即生效，不等巩固批次）。"""
        return self.set_status(condensed_id, STATUS_REJECTED, reason or "用户明确否定")

    def flag_suspect(self, condensed_id: str, reason: str = "") -> bool:
        """纠错回路（附录 E.3-③）：标记可疑 → 检索降权 → 多次质疑触发重巩固。

        ⚠️ 与"否定"的区别：
            `flag_suspect` → **内容可能不准**（降权，还能被检索到）
            `reject`       → **结论不成立**（不再影响回答）
        两者不是一件事，别混用。
        """
        with self._cursor() as conn:
            cur = conn.execute(
                "UPDATE condensed SET suspect = 1 WHERE id = ?", (condensed_id,)
            )
            if cur.rowcount and reason:
                conn.execute(
                    """UPDATE condensed SET meta = json_set(
                           COALESCE(meta, '{}'), '$.suspect_reason', ?)
                       WHERE id = ?""",
                    (reason, condensed_id),
                )
            return cur.rowcount > 0

    def clear_suspect(self, condensed_id: str) -> bool:
        """重巩固后清除可疑标记（附录 E.3-③：多次质疑触发重巩固后清除）。"""
        with self._cursor() as conn:
            cur = conn.execute(
                "UPDATE condensed SET suspect = 0 WHERE id = ?", (condensed_id,)
            )
            return cur.rowcount > 0

    def set_meta_flag(self, condensed_id: str, key: str, value: bool = True) -> bool:
        """在 meta 里打一个布尔标记（例如 `assistant_style`）。

        为什么单独开一个方法：跨进程直接用 SQL 改 meta（`json_set`）会绕开
        store 的边界，而且 json 里字段名要拼字符串 —— 容易注入、也容易写坏。
        """
        import json as _json

        record = self.get(condensed_id)
        if not record:
            return False
        meta = dict(record.get("meta") or {})
        if value:
            meta[key] = True
        else:
            meta.pop(key, None)
        with self._cursor() as conn:
            conn.execute(
                "UPDATE condensed SET meta = ? WHERE id = ?",
                (_json.dumps(meta, ensure_ascii=False), str(condensed_id)),
            )
        return True

    def apply_alpha_decay(
        self, *, now: datetime | None = None, limit: int | None = None
    ) -> int:
        """按"多久没被验证"衰减 α（T2.5 突触稳态降噪）。

        规则：

            age_days = 现在 - (last_validated 或 created_at)
            target   = max(DENOISE_ALPHA_FLOOR, 0.5 ** (age_days / 半衰期天数))
            alpha    = min(当前 alpha, target)

        - 只降不升：`min` 保证不会把手工调低的 alpha 又抬回去；
        - 被使用/验证时 `touch_usage()` 会把 `last_validated` 刷新、alpha 重置为 1；
        - `last_validated` 为空时用 `created_at`，所以从没验证过的旧卡也会慢慢降权；
        - 解析不了时间就跳过（不猜）。

        `limit=None` = 处理全部。**不要默认 LIMIT 2000**：
        无排序的 LIMIT 会让尾部记录永远轮不到（2026-10-20 审计指出）。
        个人库的 L2 通常远小于 10 万条，全量扫描比"漏一半"更安全。
        """
        moment = now or datetime.now(timezone.utc)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        halflife = max(0.1, float(config.DENOISE_ALPHA_HALFLIFE_DAYS))
        floor = min(1.0, max(0.0, float(config.DENOISE_ALPHA_FLOOR)))
        changed = 0
        sql = "SELECT id, alpha, last_validated, created_at FROM condensed"
        params: tuple = ()
        if limit is not None and limit > 0:
            sql += " LIMIT ?"
            params = (int(limit),)
        with self._cursor() as conn:
            rows = conn.execute(sql, params).fetchall()
            for row in rows:
                basis = row["last_validated"] or row["created_at"]
                try:
                    stamp = datetime.fromisoformat(str(basis))
                except (TypeError, ValueError):
                    continue
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                age_days = max(0.0, (moment - stamp).total_seconds() / 86400.0)
                target = max(floor, 0.5 ** (age_days / halflife))
                current = float(row["alpha"] if row["alpha"] is not None else 1.0)
                new_alpha = min(current, target)
                if new_alpha < current - 1e-9:
                    conn.execute(
                        "UPDATE condensed SET alpha = ? WHERE id = ?",
                        (new_alpha, row["id"]),
                    )
                    changed += 1
        return changed

    def set_governance_alpha(self, condensed_id: str, value: float) -> bool:
        """人工/治理降权（α_gov），与时间衰减的 alpha 分开。

        为什么分开：`touch_usage()` 会把时间 α 重置为 1；如果它同时重置
        人工降权，治理动作就被抹掉了（2026-10-20 审计 P1）。
        """
        value = float(value)
        if not (0.0 < value <= 1.0):
            raise ValueError(f"alpha_governance 必须在 (0,1]，收到 {value}")
        with self._cursor() as conn:
            cur = conn.execute(
                "UPDATE condensed SET alpha_governance = ? WHERE id = ?",
                (value, condensed_id),
            )
            return cur.rowcount > 0

    def touch_usage(self, condensed_id: str) -> bool:
        """记一次"被成功使用"（`usage_count` 供巩固后脱钩判定用，P4）。

        T2.5：被使用/验证 = 这条记忆"还活着"，把 `last_validated` 刷新，
        α 重置回 1.0（不再降权）。否则它会被 `apply_alpha_decay()` 慢慢压下去。
        """
        with self._cursor() as conn:
            cur = conn.execute(
                """UPDATE condensed SET usage_count = usage_count + 1,
                                        last_validated = ?,
                                        alpha = 1.0
                   WHERE id = ?""",
                (_now_iso(), condensed_id),
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------ 转换
    @staticmethod
    def _to_dict(row: sqlite3.Row | None) -> dict:
        if row is None:
            return {}
        data = dict(row)
        data["embedding"] = _decode(data.get("embedding"))
        try:
            data["source_refs"] = json.loads(data.get("source_refs") or "[]")
        except json.JSONDecodeError:
            data["source_refs"] = []
        if data.get("meta"):
            try:
                data["meta"] = json.loads(data["meta"])
            except json.JSONDecodeError:
                pass
        return data
