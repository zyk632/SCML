"""门禁自检（摘要卡 / 巩固）：证明「verify_consolidation.py」真的会红。

巩固是最容易**静默坏掉**的一环 —— 它跑在后台，坏了不会有人当场发现，
只会表现为"记忆好像没长出来"。这几类正是这种静默失败：

    ① **忘写标记就整批白跑** → 模型偶尔不写分隔标记，卡片全丢
    ② **失败时不产降级卡** → 材料被丢掉，而报告显示"成功"
    ③ **写入不查重** → 任务重跑（至少一次投递是真的）就堆出重复记忆
    ④ **不过滤已巩固** → 每次巩固都把全库重提一遍，白花钱且加速堆重复
    ⑤ **失败后误标已巩固**（P0-2）→ **材料永久丢失**，而且不报错
    ⑥ **写库失败照样标记** → 浓缩层里没产物、原文却被标掉，"两头空"
    ⑦ **dry-run 仍然写库**（P0-4）→ 调试动作留下真实副作用

用法：  python tools/gate_selfcheck_consolidation.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_marker_fallback", "忘写标记就整批白跑（模型偶尔不写标记）"),
    ("no_degrade", "失败时不产降级卡（材料被静默丢掉）"),
    ("no_dedup_on_write", "写入不查重（重跑就堆重复记忆）"),
    ("no_consolidated_filter", "不过滤已巩固（每次全库重提）"),
    ("mark_all_pending", "★ P0-2：失败后把全部 pending 标成已巩固（材料永久丢失）"),
    ("mark_on_write_failure", "★ P0-2：写库失败也标记（两头空）"),
    ("dryrun_still_writes", "★ P0-4：mark=False 却仍然写浓缩层（dry-run 有副作用）"),
    ("candidates_not_persisted", "★ P1-11：原理候选只渲染不落库（治理闭环不存在）"),
    # ★ T2.3 选择性巩固（M2 验收第 4 条）
    ("no_low_value_gate", "★★ 关掉选择性巩固门槛（低价值段照样调 LLM）"),
    ("archive_unscored", "★★★ 不检查是否打过分（没打分的数据被静默归档）"),
    ("no_unarchive", "★ unarchive 无效（误判后救不回来）"),
    # ★ T2.7 巩固后脱钩（+ 验收第 5 条）
    ("no_unhook", "★★ 脱钩开关不生效（摘要和原文双重占位）"),
    ("drilldown_excludes_archived", "★★★ 下钻不含归档（脱钩后翻不回原话）"),
    # ★ T2.2 跨会话聚类（聚类模块看起来在跑，但从不产出）
    ("no_cross_session_cluster", "★★ 跨会话筛选永远返回空（聚类形同虚设）"),
    # ★ 2026-10-20 审计：低价值只归档不标处置，定时巩固永久重扫
    ("low_value_rescan", "★★ 低价值只归档不标处置（定时巩固永久重扫）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("摘要卡与巩固", "verify_consolidation.py", CASES))
