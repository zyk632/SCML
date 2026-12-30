"""环境引导：必须在任何重型库（torch / transformers / huggingface_hub）**之前**执行。

为什么单独一个模块（踩过的坑）：
    这几个环境变量过去写在 `config.py` 里，但那只在 config 第一次被导入时生效。
    而 `huggingface_hub` 一旦 import 就会把 `HF_HUB_DISABLE_SYMLINKS_WARNING`
    和 `HF_ENDPOINT` 读进自己的模块级常量，之后再改环境变量**已经晚了** ——
    表现为"设了却没效果、警告照旧刷屏"。

    所以把这些设置提到一个不依赖任何东西的最底层模块，
    由 `config.py` 第一行 import，保证它早于所有其它 import。

注意：这里只设环境变量，不做别的事，也不 import 任何东西。
"""

from __future__ import annotations

import os

# 模型下载源：huggingface.co 在国内直连不通（2026-10-14 实测 TCP 超时，
# hf-mirror.com 通且能取到目标模型）。默认为空 = 用直连。
_MIRROR = os.environ.get("SCML_HF_ENDPOINT", "https://hf-mirror.com")
if _MIRROR:
    os.environ.setdefault("HF_ENDPOINT", _MIRROR)

# 关掉下载进度条：Windows 控制台上会把输出搅乱，批处理里根本看不见
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

# Windows 默认不支持符号链接，huggingface_hub 会为此打一大段警告。
# 不影响功能（只是缓存多占点空间），但会把正常输出淹掉。
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

# 让 transformers 别去追遥测/更新检查（离线跑时不必要，还会拖慢首次加载）
os.environ.setdefault("TRANSFORMERS_NO_ADVISORY_WARNINGS", "1")
