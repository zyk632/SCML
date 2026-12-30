"""数据目录的**唯一**路径定义（2026-10-27）。

## 为什么要有这个文件

路径散落在各处时，一次"以为的根目录"就能让工具读到错的库——
**而且不会报错，只会显示"0 条"**（踩过：`tools/flag_style_cards.py` 读
`data/default/store.db`，真实库在 `data/users/default/store.db`，输出"共 0 张卡"，
看起来像"库里真的没有"）。

```
data/
├─ users/<租户名>/store.db     ← 每个会话一个库（TenantRouter 分配）
├─ users/<租户名>/service/     ← status.json / 日志
├─ shared/store.db             ← 共享经验库（只读继承）
├─ admin.db                    ← 用户登记 + 用户画像（全局）
├─ ops.db / ops.lock           ← 写操作台账与串行锁
└─ service_mute.json           ← 单会话停服名单
```

所有新代码请从这里取路径，别再自己拼。
"""

from __future__ import annotations

from pathlib import Path

import config


def data_root() -> Path:
    """**唯一的数据根**（`.../data`）。

    为什么不能直接用 `config.DATA_DIR`：服务进程里它是**按用户**的
    `data/users/<名字>`，而 CLI/测试里是 `data`。直接拿来当根，就会派生出
    `data/users/default/admin.db`、`data/users/admin.db` 这种"同一个登记表
    有好几份"的分裂（2026-10-31 实测出了三份，控制台因此看不到用户）。

    规则：从 DATA_DIR 往上找第一个叫 `data` 的目录；找不到就用 `<项目>/data`。
    """
    candidate = Path(getattr(config, "DATA_DIR", Path("data")))
    for parent in (candidate, *candidate.parents):
        if parent.name == "data":
            return parent
    # 没有 `data` 祖先时，如果显式设了环境变量（测试/CLI 覆盖），就尊重它；
    # 否则用项目自带的 data/。**不尊重显式覆盖会让测试写进真实库**（踩过）。
    import os

    override = os.environ.get("DATA_DIR")
    if override:
        return Path(override)
    base = getattr(config, "BASE_DIR", None)
    return Path(base) / "data" if base else Path("data")


def users_root() -> Path:
    """`data/users/`（租户库都在这下面）。"""
    return data_root() / "users"


def tenant_db(tenant: str = "default") -> Path:
    """某个租户的记忆库：`data/users/<tenant>/store.db`。"""
    return users_root() / str(tenant or "default") / "store.db"


def shared_db() -> Path:
    return data_root() / "shared" / "store.db"


def admin_db() -> Path:
    """全局运维库：用户登记表 + 用户画像。"""
    return data_root() / "admin.db"


def ops_db() -> Path:
    return data_root() / "ops.db"


def ops_lock() -> Path:
    return data_root() / "ops.lock"


def mute_file() -> Path:
    return data_root() / "service_mute.json"
