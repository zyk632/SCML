"""Schema 迁移的统一框架。

规格来源：外部审查 P1-10（我复核成立）

## 审查原文

> schema **没有迁移版本**、没有 CHECK 约束（type/status/alpha 都靠 Python 查）

## 修之前的实际状况（我核实过）

迁移逻辑**是散的**，每个 store 各写一套、靠"幂等判据"猜自己该不该补：

| store | 修之前怎么判断"要不要迁移" |
|---|---|
| `log_store` | `PRAGMA table_info` 看有没有 `meta` 列 |
| `job_store` | `PRAGMA table_info` 看有没有 `dedup_key` 列 |
| `condensed_store` | 比较"有来源的记录数"与"已建边的 id 数"（P1-8 加的） |

三套判据**都能工作**，但问题在于：
1. **没有版本号** —— 看不出"这个库是什么时候建的、缺哪几次迁移"；
2. **判据各写各的** —— 新加一次迁移就要再发明一个判据，越加越容易写错；
3. **顺序无从保证** —— 迁移之间有依赖时（先加列再加索引）只能靠代码里的先后位置。

## 本模块的做法

`store/migrations.py` 提供一个**共享**的 `apply_migrations()`：

- 表 `schema_migrations(version, name, applied_at)` 记录**已经跑过哪些**；
- 版本号由**各 store 自己**定义（`_SCHEMA_VERSION` + `MIGRATIONS` 列表），
  因为每个 store 加列的时间点不同，共用一个全局号没意义；
- `apply_migrations` 把版本 < 目标值的迁移**按序**跑完，每个迁移只跑一次。

## ⚠️ 关于 CHECK 约束：**老库加不上，这是 SQLite 的限制，不是遗漏**

`ALTER TABLE ... ADD CONSTRAINT` 在 SQLite 里**不存在** ——
CHECK 约束只能写在 `CREATE TABLE` 里。所以：

    · **新建的库** → 直接建出带 CHECK 的表（`_SCHEMA` 里已经写了约束）
    · **已经存在的老库** → **永远拿不到那些 CHECK**

想给老库加 CHECK 只有一条路：**重建表**（建新表 → 拷数据 → 删旧表 → 改名）。
那条路对生产库有**真实的破坏风险**（拷到一半崩了、外键、触发器、索引全要重建），
而收益只是"多加一层数据库级校验"——
**当前 Python 侧已经在查了**（`add()` 里 type / status / alpha 都有校验并有断言覆盖）。

所以这里的决定是：**新库有 CHECK，老库保留现状，并在本文档写明**。
如果将来确实需要给老库补约束，那应该是一次**显式的、有备份的**迁移，
而不是在 `_init()` 里顺手做（那会在每次启动时都冒一次重建表的险）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone

# 一个迁移 = (版本号, 名字, 接收连接的函数)
Migration = tuple[int, str, Callable[[sqlite3.Connection], None]]

_MIGRATIONS_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version       INTEGER NOT NULL,
    name          TEXT NOT NULL,
    applied_at    TEXT NOT NULL,
    run_count     INTEGER NOT NULL DEFAULT 1,
    skipped_times INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (version, name)
);
"""

# ⚠️ 上面两个计数列是**这个框架能自证的关键**，别删。
#
# 为什么需要它们（这是我第一版漏掉的）：
#   最初只有 `version` + `INSERT OR REPLACE` —— 于是"迁移被重复执行"
#   在表里**看不出来**（主键相同 → 行数永远是 1）。
#   而"迁移只跑一次"恰恰是这个框架存在的理由（P1-10）：
#   把 `apply_migrations` 换成"每次都跑"，测试**照样全绿**（我实测过），
#   也就是说**没有任何断言能证明版本记录真的在起作用**。
#
#   · `run_count`     —— 迁移函数被**执行**了几次（>1 = 重复执行了）
#   · `skipped_times` —— 它被**跳过**了几次（每次打开库 +1，属正常）
#
#   这两个数分开，才能一句话测出"重复执行"（见 verify_batch1.py 的对应断言）。


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


def current_version(conn: sqlite3.Connection, *, store: str) -> int:
    """读到这个 store 已经应用到哪个版本（没有记录 = 0）。

    `store` 是命名空间：多个 store 用**同一个库文件**（本项目就是这样），
    所以版本号必须按 store 分开记 —— 否则 A store 的迁移 3 会被当成
    B store 的迁移 3 已经跑过。

    ⚠️ 这一条是这个框架里最容易写错的地方：共库多 store 时，
    "全局版本号"看起来简单，实际上会让第二个 store 的迁移被**静默跳过**。
    """
    conn.executescript(_MIGRATIONS_TABLE)
    row = conn.execute(
        "SELECT MAX(version) AS v FROM schema_migrations WHERE name LIKE ?",
        (f"{store}:%",),
    ).fetchone()
    version = row["v"] if row is not None and row["v"] is not None else 0
    return int(version)


def apply_migrations(
    conn: sqlite3.Connection,
    *,
    store: str,
    migrations: list[Migration],
) -> list[str]:
    """按序跑完还没跑的迁移，返回**本次真正执行了哪些**（给日志/测试用）。

    幂等：同一个迁移跑过之后不会再跑（`schema_migrations` 里有记录）。
    崩在中间是安全的 —— 已完成的迁移有记录，重跑从下一个开始。
    （每个迁移自己要保证"跑一半崩了也能重跑"，本项目现有迁移都是
     `CREATE ... IF NOT EXISTS` / `ALTER TABLE ADD COLUMN` 这类幂等操作。）
    """
    conn.executescript(_MIGRATIONS_TABLE)

    # 先读出已经跑过的（**在执行任何迁移函数之前**）。
    #
    # ⚠️ 为什么要在这里把 `run_count` 加一：
    #    `run_count` 的含义是"**迁移函数被执行了几次**"。
    #    我第一版把递增写在"跳过"分支里，于是它变成"我见过这个迁移几次"
    #    （每次打开库都 +1）—— 那个数字没法用来断言"没有重复执行"。
    #    现在：跳过分支让"被跳过的次数"增加，执行分支让 `run_count` 变成"执行次数"。
    conn.execute(
        """UPDATE schema_migrations
           SET skipped_times = skipped_times + 1
           WHERE name LIKE ?""",
        (f"{store}:%",),
    )
    done = set()
    for row in conn.execute(
        "SELECT version FROM schema_migrations WHERE name LIKE ?", (f"{store}:%",)
    ).fetchall():
        done.add(int(row["version"]))

    applied: list[str] = []
    for version, name, fn in sorted(migrations, key=lambda m: m[0]):
        if version in done:
            continue
        fn(conn)
        # ⚠️ 必须用**真 UPSERT**（`ON CONFLICT DO UPDATE`）而不是 `INSERT OR REPLACE`。
        #
        #    两者在这个场景下行为**不一样**：`INSERT OR REPLACE` 是"**先删后插**"，
        #    于是 `run_count = run_count + 1` 里读到的旧值是**默认值 1**（不是上一次的 1+1）
        #    → 计数永远是 1 → **"被重复执行"这件事根本观测不到**。
        #    （实测：注入"每次都跑"之后，`run_count` 仍然是 1，那条断言照样是绿的。）
        #
        #    `ON CONFLICT DO UPDATE` 是真正的更新，旧值读得到，
        #    `run_count` 才会在重复执行时变成 2、3…… —— 断言才有意义。
        conn.execute(
            """INSERT INTO schema_migrations
                   (version, name, applied_at, run_count, skipped_times)
               VALUES (?, ?, ?, 1, 0)
               ON CONFLICT(version, name) DO UPDATE SET
                   run_count = run_count + 1,
                   applied_at = excluded.applied_at""",
            (version, f"{store}:{name}", _now_iso()),
        )
        applied.append(f"{version}:{name}")
    return applied


def applied_migrations(conn: sqlite3.Connection, *, store: str) -> list[tuple[int, str]]:
    """列出这个 store 已应用的迁移（排查"这个库到底升到哪了"用）。"""
    conn.executescript(_MIGRATIONS_TABLE)
    rows = conn.execute(
        "SELECT version, name FROM schema_migrations WHERE name LIKE ? ORDER BY version",
        (f"{store}:%",),
    ).fetchall()
    return [(int(r["version"]), str(r["name"]).split(":", 1)[-1]) for r in rows]
