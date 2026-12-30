"""门禁自检（QQ 官方平台 API v2）：证明 `verify_qqbot.py` 真的会红。

    group_as_c2c          群消息被当成单聊（数据污染，且难发现）
    no_token_refresh      token 过期不刷新（跑两小时后所有发送静默失败）
    silent_send_failure   发送失败假装成功（用户觉得"它不理我"）
    no_msg_id             被动回复丢了 msg_id（不是回复，还受主动消息频控）
    no_dedupe             平台重复推送就重复回答
    wrong_intents         intents 少了 1<<25（收不到单聊/群@）

用法：  python tools/gate_selfcheck_qqbot.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("group_as_c2c", "★★ 群聊 chat_id 编码成单聊（和单聊撞车）"),
    ("no_token_refresh", "★★ token 过期不刷新（发送静默失败）"),
    ("silent_send_failure", "★★ 发送失败假装成功"),
    ("no_msg_id", "★★ 被动回复丢 msg_id（不是回复）"),
    ("no_dedupe", "★★ 重复推送就重复回答"),
    ("wrong_intents", "★★ intents 少了 1<<25（收不到消息）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("QQ 官方平台（API v2）", "verify_qqbot.py", CASES))
