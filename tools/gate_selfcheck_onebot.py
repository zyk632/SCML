"""门禁自检（QQ / OneBot 11）：证明「verify_onebot.py」真的会红。

QQ 这条路**没有官方接口**，写错了不会崩，而是**悄悄错**：

    group_as_private      群消息被当成私聊存进记忆（数据污染，且难发现）
    send_silent_failure   发送失败假装成功（用户觉得"它不理我"）
    llm_in_ws_loop        LLM 卡在 asyncio 循环里（真机上"回一句卡十秒"）

用法：  python tools/gate_selfcheck_onebot.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("group_as_private", "★★ 群聊 chat_id 编码成 private（和私聊撞车）"),
    ("send_silent_failure", "★★ 发送失败假装成功（用户觉得'它不理我'）"),
    ("llm_in_ws_loop", "★★★ 消息处理不在独立线程（LLM 慢就卡死整条连接）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("QQ 平台（OneBot 11）", "verify_onebot.py", CASES))
