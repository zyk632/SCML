"""门禁自检（宿主接线）：证明「verify_im_adapter.py」真的会红。

`MindAdapter` 是**主路径入口**，接线最怕两件事：

    开关关着还在跑新代码  → 默认行为被改变（老用户莫名多出数据）
    **旁路出错拖垮主路**  → 消息模型崩了 → 用户收不到回复   ❌ 最严重

所以这里的注入有一半是"让旁路崩"。

用法：  python tools/gate_selfcheck_im_adapter.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("track_raises", "★★ 旁路整体抛异常（主路必须活着，用户必须收到回复）"),
    ("no_active_thread", "★ 建线后不设主线（新话题不切主线）"),
    ("title_overlap_disabled", "★ 关掉标题重合（第一条消息建的线永远归不回去）"),
    ("thread_ignored", "★ ingest 丢掉 thread_id（消息归不到线）"),
    ("enabled_by_default", "★★ 开关默认变成开（默认行为被悄悄改变）"),
    ("smalltalk_makes_thread", "★★ 寒暄也建线（“你好”单独成一条逻辑线）"),
    ("material_not_detected",
     "★★ 材料型分享判不出来（审稿意见被当成聊天记录 → 一条气泡回 222 字分析）"),
    ("naturalize_off", "★★ 符号不换（回复里出现 % / ASCII 标点 / markdown 星号）"),
    ("no_comma_split", "★★ 不按逗号拆（一句话整块塞进一个气泡）"),
    ("hard_cut_inside_quotes", "★★ 按字数硬切（引号被切开，一个在上一个在下）"),
    ("no_probe_throttle", "★★ 关掉追问节流（连续 6 轮「是 A 还是 B」像审讯）"),
    ("tech_no_cap", "★★ 技术类不设上限（又出现 273 字一大段）"),
    ("fixed_idle_window", "★★ 静默窗口固定（打字慢的人永远被打断）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("宿主接线", "verify_im_adapter.py", CASES))
