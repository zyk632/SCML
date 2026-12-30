"""门禁自检（浓缩层）：证明「verify_condensed.py」真的会红。

浓缩层最容易悄悄坏掉的是这几类（都**不抛异常**）：
    ① α 乘到向量上 —— 余弦对正数缩放不变，**零效果空操作**（规格明令禁止的"禁忌"）
    ② 否定实现成 DELETE —— 用户明确要求"只保留在现象层"
    ③ 写入不查重 —— 任务重跑就写出重复记忆
    ④ 桥记忆被领域门控压制 —— 规格明文说它不受压制
    ⑤ **observations 无条件加一**（P0-3）—— 传相同来源重放就伪造出"独立证据"，
       把一次观察的假设升成"已确认"
    ⑥ **计数对但判据错**：只要合并过就升格，不看独立来源条数

① 最难发现：它不报错、不改变任何分数，看起来"实现了降噪"，实际什么都没做。
⑤ 同样难发现：它让**文档里写的"幂等"不成立**，而且全程不报错。

用法：  python tools/gate_selfcheck_condensed.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("alpha_on_vector", "α 乘到向量上（余弦不变，零效果空操作）"),
    ("reject_deletes", "否定实现成删除（用户要求只保留在现象层）"),
    ("no_dedup", "写入不查重（任务重跑写出重复记忆）"),
    ("gate_bridge", "桥记忆被领域门控压制（规格说它豁免）"),
    ("observations_plus_one", "★ P0-3：observations 无条件加一（相同来源重放也升格）"),
    ("confirm_on_any_merge", "★ P0-3：只要合并过就升格（不看独立来源条数）"),
    ("condensed_id_or_replace", "★ P1-9：改回 INSERT OR REPLACE（重复 id 静默抹掉 alpha/status/meta）"),
    ("reverse_like_scan", "★ P1-8：反查退回 LIKE（索引失效 + m1 会捞到 m11）"),
    ("no_source_ref_sync", "★ P1-8：写入不同步规范化表（新来源永远反查不到）"),
    # ★ T2.5：α 自动衰减回路（没有它，旧卡永远不降权）
    ("no_alpha_decay", "★★ α 衰减永远不跑（突触稳态只有字段没有回路）"),
    ("alpha_gov_ignored", "★★ 人工降权写不进去（治理动作被静默忽略）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("浓缩层", "verify_condensed.py", CASES))
