"""检索参数的治理：冷却期 + 紧急调整配额 + 审计。

用户 2026-10-15 的两条要求：

> 检索权重这个参数是很重要的，**不推荐 AI 可以乱改**。
> 这个可以固定每隔上半个月或者一星期才能修改，然后预留个接口**由我授权**。
>
> **加几次冷静期之中的冗余机会**，也是由运维来决定是否使用。
> 万一冷静期之中明显发现检索的不怎么行是不是。

也就是三条规则：

    ① 平时**不许改**（有冷却期）
    ② 冷却期内可以**紧急调整**，但有**次数配额**（"冗余机会"）
    ③ 每一次改动都要**留痕**（谁改的、什么时候、为什么、从多少改到多少）

## 为什么要有 ③ 审计（不是形式主义）

`RETRIEVAL_W1/W2/W3` 是**全局**的 —— 一改，所有记忆的排序同时变。
而"排序变差了"**不报错**，只表现为"答得不太对"（无声错误）。
所以出问题时，唯一能回答"是不是我上次调坏了"的东西就是审计记录。
没有它，参数就成了一个"谁都能拧、拧了没人知道"的旋钮。

## 为什么"冗余机会"要有限额

因为它是**紧急通道**：设计上就该"用得憋屈"。
无限额的话，冷却期就等于不存在 —— 而冷却期存在的理由是
"**改了要等一段时间才看得出效果**"，频繁改会让你永远在追噪声。

## ⚠️ 本模块**不自动改任何东西**

`propose()` 只记账、不生效；`force_set()` 必须显式调用（运维动作）。
巩固进程将来若要建议调参，走 `propose()` —— 变成一条待批记录，
而**不是**直接改配置。
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS retrieval_param_audit (
    id          TEXT PRIMARY KEY,
    param       TEXT NOT NULL,
    old_value   TEXT,
    new_value   TEXT,
    changed_at  TEXT NOT NULL,
    changed_by  TEXT NOT NULL,     -- 'user'（运维授权）/ 'system'（自动，理论上不该出现）
    reason      TEXT,
    forced      INTEGER DEFAULT 0, -- 1 = 走的"紧急通道"（冷却期内强改）
    source      TEXT               -- 'cli' / 'proposal' / 'test'
);
CREATE INDEX IF NOT EXISTS idx_param_audit ON retrieval_param_audit(param, changed_at);
"""

# 哪些参数可以被这套机制管（其余参数**根本不允许经这条路改**）
#
# ★ `RETRIEVAL_KEYWORD_WEIGHT`（2026-10-25 加的）：它和 W1/W2/W3 一样是
#   **全局排序权重** —— 一改，所有记忆的排序同时变，而且"变差了"不报错。
#   用户的原话是"检索权重这个参数很重要，不推荐 AI 可以乱改"，
#   所以它必须走同一套冷却期 + 审计，不能因为"新加的"就漏在外面。
MANAGED_PARAMS: tuple[str, ...] = (
    "RETRIEVAL_W1", "RETRIEVAL_W2", "RETRIEVAL_W3",
    "RECENCY_HALFLIFE_H", "IMPORTANCE_GAMMA", "ENHANCE_W_SUSPECT",
    "RETRIEVAL_KEYWORD_WEIGHT",
    # ★ 情绪策略的三个"全局旋钮"（2026-11-09）：它们住在 schema 里，但同样是
    #   "改一次所有轮次都变、变差了不报错"。所以走**同一套**冷却期 + 配额 + 审计。
    #   落盘位置不是 config，而是 `config.EMOTION_OVERRIDE_PATH`（见 force_set_emotion）。
    "wiring_strength", "situational_base_table", "trigger_weight",
)


@dataclass(slots=True)
class ChangeDecision:
    """一次改参数请求的裁决结果。"""

    allowed: bool
    reason: str
    forced: bool = False
    remaining_forced: int = 0
    old_value: Any = None


def _now() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def _iso(moment: datetime | None = None) -> str:
    return (moment or _now()).isoformat(timespec="milliseconds")


def _parse(text: str | None) -> datetime | None:
    if not text:
        return None
    cleaned = text.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


class ConfigGovernor:
    """检索参数的准入控制 + 审计。

    与 `store/job_store.py` 一样，**所有 SQL 都在这里**（CODING_STANDARDS §二.2）。
    """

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

    # ------------------------------------------------------------ 审计读
    def last_change(self, param: str) -> dict | None:
        """这个参数**上一次**是什么时候、被谁、改成什么。"""
        with self._cursor() as conn:
            row = conn.execute(
                """SELECT * FROM retrieval_param_audit
                   WHERE param = ? ORDER BY changed_at DESC LIMIT 1""",
                (param,),
            ).fetchone()
        return dict(row) if row else None

    def forced_used_since(self, param: str, since: datetime) -> int:
        """`since` 之后这个参数用掉了几次**紧急机会**。"""
        with self._cursor() as conn:
            row = conn.execute(
                """SELECT COUNT(*) AS n FROM retrieval_param_audit
                   WHERE param = ? AND forced = 1 AND changed_at >= ?""",
                (param, _iso(since)),
            ).fetchone()
        return int(row["n"])

    def history(self, param: str | None = None, limit: int = 50) -> list[dict]:
        """改动历史（审计）。"""
        sql = "SELECT * FROM retrieval_param_audit"
        params: list[Any] = []
        if param:
            sql += " WHERE param = ?"
            params.append(param)
        sql += " ORDER BY changed_at DESC LIMIT ?"
        params.append(int(limit))
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ 准入判定
    def check(self, param: str, *, now: datetime | None = None) -> ChangeDecision:
        """问一句"现在能不能改这个参数"，**不改任何东西**。

        三种结果：
            · 冷却期已过            → 允许（`forced=False`）
            · 冷却期内且有剩余机会  → 允许，但算走"紧急通道"（`forced=True`）
            · 冷却期内且机会用完    → 拒绝，并说清还要等多久
        """
        if param not in MANAGED_PARAMS:
            return ChangeDecision(
                False,
                f"{param} 不受这套机制管（可管的是：{', '.join(MANAGED_PARAMS)}）",
            )

        last = self.last_change(param)
        if last is None:
            return ChangeDecision(True, "从没改过", remaining_forced=self._allowance())

        last_at = _parse(last["changed_at"])
        if last_at is None:
            # 时间戳坏掉时**保守放行**（缺信息≠不允许），但留痕说明
            return ChangeDecision(True, "上次改动时间戳不可解析，保守放行",
                                  remaining_forced=self._allowance())

        cooldown = timedelta(seconds=int(config.PARAM_CHANGE_COOLDOWN_S))
        elapsed = (now or _now()) - last_at
        if elapsed >= cooldown:
            return ChangeDecision(
                True,
                f"冷却期已过（上次改动 {last_at.date()}，已过 {elapsed.days} 天）",
                remaining_forced=self._allowance(),
            )

        used = self.forced_used_since(param, last_at)
        remaining = max(0, self._allowance() - used)
        if remaining > 0:
            return ChangeDecision(
                True,
                f"冷却期内，但还有 {remaining} 次紧急机会（本冷静期已用 {used} 次）",
                forced=True,
                remaining_forced=remaining - 1,
            )
        left = cooldown - elapsed
        return ChangeDecision(
            False,
            f"冷却期还剩 {left.days} 天 {left.seconds // 3600} 小时，"
            f"且本冷静期的 {self._allowance()} 次紧急机会已用完",
            remaining_forced=0,
        )

    @staticmethod
    def _allowance() -> int:
        return int(getattr(config, "PARAM_FORCE_ALLOWANCE", 1))

    # ------------------------------------------------------------ 写入
    def record(self, param: str, old_value: Any, new_value: Any, *,
               changed_by: str, reason: str, forced: bool, source: str = "cli",
               now: datetime | None = None) -> str:
        """只**记账**（改不改配置由调用方决定）。

        拆开"记账"和"改配置"是刻意的：
        记账要能审计，改配置是另一件事（还涉及进程内变量），
        混在一起容易变成"改了但没记"或"记了但没改"。

        ⚠️ `now` 必须能传进来（我第一版漏了）：
        漏掉的话时间戳永远写**真实当前时间**，
        于是"冷却期"在测试里根本模拟不动 ——
        明明传了 `now=base+8天`，`check()` 还是读到一个刚写下的真实时间戳，
        于是"冷却期已过"永远测不出来（断言红得莫名其妙）。
        """
        import uuid

        audit_id = str(uuid.uuid4())
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO retrieval_param_audit
                   (id, param, old_value, new_value, changed_at, changed_by,
                    reason, forced, source)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (audit_id, param, json_repr(old_value), json_repr(new_value),
                 _iso(now), changed_by, reason, 1 if forced else 0, source),
            )
        return audit_id

    def force_set(self, param: str, new_value: Any, *, reason: str,
                  changed_by: str = "user", now: datetime | None = None,
                  apply_to_config: bool = True, source: str = "cli"):
        """运维授权下改一个检索参数。返回 `(ChangeDecision, 审计id|None)`。

        ⚠️ **越界检查**：`RETRIEVAL_W1/W2/W3` 有合法区间（`config.RETRIEVAL_W_BOUNDS`）。
        越界直接拒 —— 而不是"夹紧到边界"。夹紧会让人以为改成功了，
        而实际值与你要的不一样（那是一种静默失败）。
        """
        decision = self.check(param, now=now)
        if not decision.allowed:
            return decision, None

        if param in config.RETRIEVAL_W_BOUNDS:
            low, high = config.RETRIEVAL_W_BOUNDS[param]
            try:
                value = float(new_value)
            except (TypeError, ValueError):
                return ChangeDecision(False, f"{param} 需要数字，收到 {new_value!r}"), None
            if not (low <= value <= high):
                return ChangeDecision(
                    False,
                    f"{param}={value} 越界（允许范围 {low}~{high}）—— "
                    "越界**直接拒**，不夹紧（夹紧会让你以为改成功了）",
                ), None
        else:
            value = new_value

        old = getattr(config, param, None)
        audit_id = self.record(param, old, value, changed_by=changed_by,
                               reason=reason, forced=decision.forced, source=source,
                               now=now)
        if apply_to_config:
            setattr(config, param, value)
        return decision, audit_id

    def propose(self, param: str, suggested: Any, *, reason: str) -> str:
        """**只提议，不生效** —— 给"AI 想调参"留的正路。

        返回审计 id。真正生效要运维再调一次 `force_set()`。
        这样"AI 建议"和"参数被改"之间**永远隔着一道人的授权**。
        """
        old = getattr(config, param, None)
        return self.record(param, old, suggested, changed_by="system",
                           reason=f"[提议，未生效] {reason}", forced=False,
                           source="proposal")

    # ------------------------------------------------------------ 情绪策略参数（schema 侧）
    #
    # 这三个参数不在 config 里，而在 `schema_v3.yaml` 里。所以不能 setattr ——
    # 改它们要写一份**覆盖文件**，由引擎装配时叠在 YAML 之上。
    # 为什么用覆盖文件而不是改 YAML：YAML 带大量注释，机器回写会把注释弄没；
    # 而且覆盖文件删掉就等于回到默认值 —— "可回滚"最省事的实现。

    def emotion_overrides(self) -> dict[str, Any]:
        """读覆盖文件。**坏了就当空**，并明确说一句（绝不静默影响行为）。"""
        path = config.EMOTION_OVERRIDE_PATH
        if not path.is_file():
            return {}
        import json

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"[!] 情绪参数覆盖文件读不出来，已忽略：{path}（{exc}）")
            return {}
        return data if isinstance(data, dict) else {}

    def force_set_emotion(self, param: str, value: Any, *, reason: str,
                          changed_by: str = "user", now: datetime | None = None,
                          source: str = "cli"):
        """运维授权下改一个情绪策略参数。返回 `(ChangeDecision, 审计id|None)`。

        三道关：① 是否受管且冷却期已过；② 值是否合法（越界**直接拒**，不夹紧）；
        ③ 记账。过关才写覆盖文件 —— **记账和写入是同一次调用**，避免"记了没改"。
        """
        decision = self.check(param, now=now)
        if not decision.allowed:
            return decision, None

        if param not in config.EMOTION_PARAM_SPEC:
            return ChangeDecision(
                False,
                f"{param} 不是情绪策略参数（可改的是：{', '.join(config.EMOTION_PARAM_SPEC)}）",
            ), None

        ok, why = _validate_emotion_value(param, value)
        if not ok:
            return ChangeDecision(False, why), None

        current = self.emotion_overrides()
        old = current.get(param)
        audit_id = self.record(param, old, value, changed_by=changed_by,
                               reason=reason, forced=decision.forced, source=source,
                               now=now)

        import json

        merged = {**current, param: value}
        path = config.EMOTION_OVERRIDE_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)          # 原子替换：中途崩了不会留下半份文件
        return decision, audit_id

    def clear_emotion_override(self, param: str, *, reason: str, changed_by: str = "user",
                               now: datetime | None = None):
        """撤销某个覆盖（回到 YAML 默认值）。同样走冷却期与审计。"""
        decision = self.check(param, now=now)
        if not decision.allowed:
            return decision, None
        current = self.emotion_overrides()
        if param not in current:
            return ChangeDecision(False, f"{param} 没有覆盖，本来就用默认值"), None
        audit_id = self.record(param, current[param], None, changed_by=changed_by,
                               reason=f"[撤销] {reason}", forced=decision.forced,
                               source="cli", now=now)
        import json

        merged = {k: v for k, v in current.items() if k != param}
        path = config.EMOTION_OVERRIDE_PATH
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
        return decision, audit_id


def _validate_emotion_value(param: str, value: Any) -> tuple[bool, str]:
    """值合不合法。**越界直接拒，不夹紧**（夹紧会让人以为改成功了）。"""
    if param == "wiring_strength":
        try:
            v = float(value)
        except (TypeError, ValueError):
            return False, f"wiring_strength 需要数字，收到 {value!r}"
        low, high = config.EMOTION_PARAM_BOUNDS["wiring_strength"]
        if not (low <= v <= high):
            return False, (f"wiring_strength={v} 越界（允许 {low}~{high}）—— "
                           "越界直接拒，不夹紧")
        return True, ""

    if param == "situational_base_table":
        if not isinstance(value, dict) or not value:
            return False, "situational_base_table 需要 {场景id: {动作: 分数}} 的非空字典"
        for scene_id, base in value.items():
            if not isinstance(base, dict) or not base:
                return False, f"场景 {scene_id} 的基础分必须是非空字典"
            for act, score in base.items():
                try:
                    f = float(score)
                except (TypeError, ValueError):
                    return False, f"场景 {scene_id} 的动作 {act} 分数不是数字：{score!r}"
                if not (0.0 <= f <= 3.0):
                    return False, f"场景 {scene_id} 的动作 {act} 分数 {f} 越界（允许 0~3）"
        return True, ""

    if param == "trigger_weight":
        allowed = {"high", "medium", "low"}
        if not isinstance(value, dict) or not value:
            return False, "trigger_weight 需要 {雷点id: high|medium|low} 的非空字典"
        for tid, level in value.items():
            if str(level) not in allowed:
                return False, f"雷点 {tid} 的权重 {level!r} 非法（只允许 {sorted(allowed)}）"
        return True, ""

    return False, f"未知的情绪策略参数：{param}"


def json_repr(value: Any) -> str:
    """把值存成字符串（审计表用 TEXT 存，读起来直观）。"""
    if value is None:
        return ""
    if isinstance(value, (int, float, str, bool)):
        return str(value)
    import json

    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return repr(value)
