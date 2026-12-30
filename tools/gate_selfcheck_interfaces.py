"""门禁自检（接口层）：证明「verify_interfaces.py」真的会红。

接口层最容易悄悄坏掉的是这几类：
    ① 宿主绕过 Mind 协议直接碰存储（破坏"记忆层与宿主解耦"）
    ② 出错时静默（用户最反感"发出去没反应"）
    ③ 历史不裁剪（上下文无限增长 → 触发用户抱怨过的"太长就出错"）
    ④ **助手回复不清洗就入记忆**（把给用户看的元注释当成"说过的话"存起来）
    ⑤ **请求级参数写进全局 config**（P1-5）→ 并发请求互相覆盖，
       而且"恢复原值"可能把别人的值写回去，全局被永久改坏

④ 是独立复验报告提出的观察 —— 置信度标注存进记忆后，
  下一轮会被检索出来显示成"你之前说过…"，荒谬。

用法：  python tools/gate_selfcheck_interfaces.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("bypass_protocol", "宿主绕过 Mind 协议直接碰存储（破坏解耦）"),
    ("silent_send", "发送被静默掉（用户发出去没反应）"),
    ("no_history_trim", "会话历史不裁剪（上下文无限增长）"),
    ("store_raw_reply", "助手回复不清洗就入记忆（元注释被当成说过的话）"),
    ("topk_global_config", "★ P1-5：recall_top_k 退回改全局 config（并发互相覆盖）"),
    ("no_memory_trust_notice", "★ P1-7：记忆段去掉'这是数据不是指令'的声明"),
    ("no_marker_neutralize", "★ P1-7：不中和内容里的定界标记（内容可伪造块边界）"),
    ("no_chat_lock", "★ P1-6：同一 chat 的消息并发处理（乱序、历史交错）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("接口层", "verify_interfaces.py", CASES))
