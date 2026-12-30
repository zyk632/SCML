"""门禁自检（消息与轮次模型）：证明「verify_message_model.py」真的会红。

这一批防的是**六条反例的每一条**——它们都不会抛异常，只会让"消息模型"静默走样：

    ① 平台消息不去重   → 同一条消息被回答两次
    ② 生成中的轮次被追加 → 用户插话改变了已经交给模型的那一轮
    ③ 分片不幂等       → 重试重复发送，用户看到重复内容
    ④ 最大窗口被重置   → 用户一直说，永远收不到回答（饿死）
    ⑤ 原文被覆盖       → "合并 L0"把原始三条吃成一条（评审反例 2 的反面）
    ⑥ 一轮多条回答     → 分片发送变成多条记忆（评审反例 4 的反面）

⚠️ 最后三条（④⑤⑥）尤其值得注意：它们都是**"看起来在工作"**的走样 ——
不报错、不崩溃，只是行为悄悄偏离设计。

用法：  python tools/gate_selfcheck_message_model.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_dedup", "① 平台消息不去重（同一条消息被回答两次）"),
    ("append_to_generating", "② 生成中的轮次被追加（用户插话改变了已发起的轮次）"),
    ("chunk_not_idempotent", "③ 分片不幂等（重试重复发送）"),
    ("max_window_resets", "④ 最大窗口被重置（用户一直说就永远不回）"),
    ("composite_overwrites_raw", "⑤ 原文被覆盖（合并 L0 吃掉了原始消息）"),
    ("multi_answer_per_turn", "⑥ 一轮能写多条回答（分片发送变成多条记忆）"),
    ("no_thread_migration", "★ 老库没补 thread_id 列（迁移失效，老数据归不了线）"),
    ("entities_allow_dup", "★ 实体重复累积（实体表越长越脏）"),
    ("thread_id_dropped", "★ ingest 丢掉 thread_id（消息永远归不到线）"),
    ("assign_thread_noop", "★ 澄清后回填失效（判不出的消息永远悬空）"),
    ("append_state_always", "★ 状态链不去重（连说三句就堆三条）"),
    ("no_states_migration", "★ 老库不补 states 列（状态链永远存不进去）"),
    ("load_all_states", "★ list_threads 无条件加载 states（每轮白解析一遍）"),
    ("state_only_categories", "★★ 状态检测只用固定 7 类（召回率 0/10）"),
    ("compress_head_only", "★★ 压缩摘要只取开头（中段末段全丢）"),
    ("no_negation_check", "★★ 去掉否定检查（'不发了'被判成'已投递'）"),
    ("compress_drops_header", "★★ 压缩时把表头也压掉（线认不出来了）"),
    ("compress_nested", "★★ 摘要嵌套（反复压缩越来越长）"),
    ("compress_no_count", "★ 摘要只记本次条数（之前压掉的步数消失）"),
    ("expand_without_gate", "★★ 判不到线也硬展开（'数学好难'带出某公司）"),
    ("expand_mixes_threads", "★★ 定向后不过滤别的线（整条链混进别线）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("消息与轮次模型", "verify_message_model.py", CASES))
