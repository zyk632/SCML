"""配置中心。

配置写在哪（给第一次 clone 的人）：
    · 用户要填的值 → `.env`（照 `.env.example` 复制；优先级：环境变量 > .env > 本文件默认值）
    · 用户画像 / 常驻规则这类**运行时数据不在本文件**：写 ProfileStore / LogStore（管理 API：
      profile.set / rule.add；详见 docs/00_配置与数据写在哪.md）
    · 人格文件在 personas/<名字>.md，不是改这里的代码

规格来源（真值源，不重新设计）：
    sleep-memory-agent/内部/ARCHITECTURE.md §8 配置表 / §8.1 功能开关清单

两条硬性规矩：
    1. 优先级永远是「环境变量 > .env 文件 > 本文件默认值」，见 §8 末行。
    2. `FEATURE_*` 开关「建位不建实现」——这里写全 §8.1 的 12 个开关名与默认值，
       实现留空。新想法先有挂钩，加进来是填坑不是拆墙（M1_TASKS §3 P2）。
"""

from __future__ import annotations

import bootstrap  # noqa: F401  必须第一行：见 bootstrap.py 的说明（环境变量要早于重型库生效）
import os
from pathlib import Path

# ---------------------------------------------------------------- .env 加载

_ENV_FILE = Path(__file__).resolve().parent / ".env"
_ENV_FROM_FILE: dict[str, str] = {}

if _ENV_FILE.is_file():
    # 只用标准库手写解析，不引入 python-dotenv：少一个依赖，行为完全可控。
    for _line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if not _line or _line.startswith("#") or "=" not in _line:
            continue
        _key, _, _value = _line.partition("=")
        _value = _value.strip()
        # 允许 KEY="值" 这种写法，去掉成对引号
        if len(_value) >= 2 and _value[0] == _value[-1] and _value[0] in "\"'":
            _value = _value[1:-1]
        _ENV_FROM_FILE[_key.strip()] = _value


def _raw(name: str) -> str | None:
    """按 环境变量 > .env 文件 的顺序取值；都没有返回 None。"""
    if name in os.environ:
        return os.environ[name]
    return _ENV_FROM_FILE.get(name)


def _bool(name: str, default: bool) -> bool:
    text = _raw(name)
    if text is None:
        return default
    return text.strip().lower() in {"1", "true", "yes", "on", "y"}


def _float(name: str, default: float) -> float:
    text = _raw(name)
    if text is None:
        return default
    try:
        return float(text)
    except ValueError:
        # 配置写错时不要静默吞掉：返回默认值，但把原因说清楚
        print(f"[config] 环境变量 {name}='{text}' 不是数字，改用默认值 {default}")
        return default


def _int(name: str, default: int) -> int:
    text = _raw(name)
    if text is None:
        return default
    try:
        return int(text)
    except ValueError:
        print(f"[config] 环境变量 {name}='{text}' 不是整数，改用默认值 {default}")
        return default


def _str(name: str, default: str) -> str:
    text = _raw(name)
    return default if text is None else text


def _str_list(name: str, default: list[str]) -> list[str]:
    text = _raw(name)
    if text is None:
        return list(default)
    return [item.strip() for item in text.split(",") if item.strip()]


# ---------------------------------------------------------------- 基础路径

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(_str("DATA_DIR", str(BASE_DIR / "data")))
if not DATA_DIR.is_absolute():
    DATA_DIR = BASE_DIR / DATA_DIR

METRICS_DIR = DATA_DIR / "metrics"
LOG_DB_PATH = DATA_DIR / "store.db"

# ---------------------------------------------------------------- LLM / 嵌入

# ARCHITECTURE §8 原写 deepseek-chat，该模型 2026-07-24 已停用（调用会 404）。
# 这里按交接文档的更正用 deepseek-flash。改回去之前先确认模型还在。
LLM_BACKEND: str = _str("LLM_BACKEND", "deepseek")
LLM_MODEL: str = _str("LLM_MODEL", "deepseek-flash")
LLM_BASE_URL: str = _str("LLM_BASE_URL", "https://api.deepseek.com")
LLM_API_KEY: str = _str("LLM_API_KEY", "")
LLM_TEMPERATURE: float = _float("LLM_TEMPERATURE", 0.3)

# 聊天回复的温度**单独一档**（2026-10-19 真机首测后加）。
#
# 为什么不能直接用 `LLM_TEMPERATURE`：0.3 是给**结构化任务**（提取摘要卡、
# 原理候选、意图判定）用的，低温度才稳。但拿它当聊天温度，回答会又稳又平：
# 用户原话"太缺少幽默细胞了"。
#
# 聊天要的恰恰是"不完全可预测"（人格里那条"太有规律就是 AI 味"）。
# 0.8 是折中：比 0.3 活，但不至于胡言乱语。调低=更稳，调高=更放。
# 只影响 `agent/graph.py` 的回答生成，不影响提取/巩固。
LLM_CHAT_TEMPERATURE: float = _float("LLM_CHAT_TEMPERATURE", 0.8)
LLM_TIMEOUT_S: float = _float("LLM_TIMEOUT_S", 60.0)

# 一整轮回答的时间预算（含工具轮次）。超了就**不再重试**，直接认输，
# 让上层发一句"没接上"。为什么需要：工具轮次每轮都可能各超时一次，
# 实测三次 × 60 秒 = 180 秒沉默（2026-11-03）。用户等 3 分钟没有反应，
# 比"回一句没接上"糟得多。
ANSWER_DEADLINE_S: float = _float("ANSWER_DEADLINE_S", 90.0)
# ⚠️ 实测（2026-10-14）：deepseek-flash 会先输出 reasoning_content 再输出正文。
# max_tokens 给小了（试过 5），token 全被 reasoning 吃掉，正文直接是空字符串，
# finish_reason=length。所以这里给足预算，否则表现为"模型不回答"。
LLM_MAX_TOKENS: int = _int("LLM_MAX_TOKENS", 2048)

# 嵌入：⚠️ 2026-10-14 实测结论 —— DeepSeek **不提供嵌入接口**
#     POST https://api.deepseek.com/embeddings  →  HTTP 404
#     （同一次实测里 chat/completions + deepseek-flash 是 200，所以 key 和网络都没问题）
#     所以 "api" 这个后端在本项目里对应的是"第三方嵌入服务"，不要填 DeepSeek 的地址。
#     实测结论见 决策记录.md。
EMBED_BACKEND: str = _str("EMBED_BACKEND", "local")     # 用户选定：本地嵌入
EMBED_MODEL: str = _str("EMBED_MODEL", "BAAI/bge-small-zh-v1.5")
EMBED_BASE_URL: str = _str("EMBED_BASE_URL", "")   # 走第三方嵌入服务时才需要
EMBED_API_KEY: str = _str("EMBED_API_KEY", "")
EMBED_DIM: int = _int("EMBED_DIM", 0)               # 0 = 从模型自己问出来，不写死
EMBED_DEVICE: str = _str("EMBED_DEVICE", "cpu")     # 本机 CPU 足够；不为 GPU 做设计

# ⚠️ 模型下载源默认走镜像，设置动作在 `bootstrap.py` 里完成 ——
#     必须早于 transformers / huggingface_hub 被 import，
#     否则它们已经把环境变量读进模块级常量了，再设也不生效（踩过）。
HF_ENDPOINT: str = os.environ.get("HF_ENDPOINT", "")

# ---------------------------------------------------------------- 检索（§6）

RETRIEVAL_W1: float = _float("RETRIEVAL_W1", 0.5)          # 相关度
RETRIEVAL_W2: float = _float("RETRIEVAL_W2", 0.3)          # 近因
RETRIEVAL_W3: float = _float("RETRIEVAL_W3", 0.2)          # 重要性
RECENCY_HALFLIFE_H: float = _float("RECENCY_HALFLIFE_H", 24.0)
IMPORTANCE_GAMMA: float = _float("IMPORTANCE_GAMMA", 2.0)
RETRIEVAL_TOP_K: int = _int("RETRIEVAL_TOP_K", 5)
RETRIEVAL_INCLUDE_ARCHIVED: bool = _bool("RETRIEVAL_INCLUDE_ARCHIVED", False)

# ★ 关键词路（BM25）在 L0 检索里占的比重（2026-10-25 接线）。
#
# 为什么需要它（实测）：本地小模型（bge-small-zh）的中文余弦被压得很扁，
# "T710 那个报错"和"今天天气不错"的相似度能差不到 0.05 —— **字面精确匹配基本无能**。
# 而 BM25 恰好只回答"这个词出现了没有"，且零 LLM、零成本（原则 7 确定性优先）。
#
# 为什么默认 0.3 而不是 0.5：语义仍然是主路（用户问的是意思，不是字符串）。
# 这个权重是**关键词路**的占比，向量路拿 1 - 它。
# 设 0 = 关掉关键词路（回到纯向量，便于对比与回滚）。
RETRIEVAL_KEYWORD_WEIGHT: float = _float("RETRIEVAL_KEYWORD_WEIGHT", 0.3)

# ---------------------------------------------------------------- 人格漂移的两个降权（2026-10-27）
#
# 为什么要有：助手自己的话被检索回来时，模型会把它当"我一贯如此"的证据，
# 于是人格越聊越固化（用户观察到"最开始什么人格，后续就很难改"）。
# 实测（本人库）：L0 里助手原话 201 条（和用户一样多），85 条已进 L2，
# 76 张卡里 8 张是"助手如何应对/如何自嘲"的风格卡；检索"你是什么"能捞到
# 助手原话"我这条鱼脑子不牢靠"（0.410）再注入一遍 —— 自证闭环。
#
# 所以：
#   · 助手原话参与检索时**降权**（它仍然能提供"接梗/连续性"，但不再当人设证据）；
#   · 被判定为"助手风格卡"的 L2 同样降权。
RETRIEVAL_ASSISTANT_WEIGHT: float = _float("RETRIEVAL_ASSISTANT_WEIGHT", 0.5)
RETRIEVAL_STYLE_CARD_WEIGHT: float = _float("RETRIEVAL_STYLE_CARD_WEIGHT", 0.6)

# 级联检索的早停阈值：候选集小于这个数时，**跳过后续的硬约束级**。
#
# 为什么要早停：硬约束（标签 / 时间 / 领域）是"只缩不回溯"的（见 memory/index_tools.py
# 的级联设计），筛得太狠会走进死胡同。实测（检索索引实测.md）：标签过滤后候选集中位
# 376 条、加时间区间后只剩 47 条，而有些查询直接归零。
# 当候选已经只有几十条时，继续硬筛**只会增加死胡同风险** ——
# 不如留着交给 §6 的排序去挑，因为排序是软的、不会把东西彻底排除。
#
# 设 0 = 关闭早停（强制严格过滤，一级都不跳）。
RETRIEVAL_SKIP_FILTER_BELOW: int = _int("RETRIEVAL_SKIP_FILTER_BELOW", 50)

# ---------------------------------------------------------------- 任务队列与缓存

# 任务的租约时长（秒）。工作进程领了任务后必须在这个时间内完成或续租，
# 否则任务会被当成"进程死了"回收（见 store/job_store.py）。
#
# 怎么选：**要比单次任务的最长耗时大**，但**不能太大**（太大则崩溃后要等很久才回收）。
# 压缩/摘要这类任务单次约几秒到几十秒，300 秒留了足够余量。
JOB_LEASE_SECONDS: int = _int("JOB_LEASE_SECONDS", 300)

# LLM 调用结果缓存。**默认开** —— 它不是优化，是"崩溃重跑不重复计费"的保证。
# 实测（任务恢复调研.md）：节点内部的副作用没有检查点，所以"调到一半崩了"会重做。
# 关掉它只该用于"怀疑缓存污染"的排查。
LLM_CACHE_ON: bool = _bool("LLM_CACHE_ON", True)

# ---------------------------------------------------------------- 经验的三态

# 观察几次之后，经验从"假设（provisional）"升为"已确认（established）"。
#
# ⚠️ 这个数字**只影响标记，不影响"抽不抽"**（见 经验学习速度与三态.md）：
#    用户明确要求"统计数据不怎么够你也先提取，然后猜着用" ——
#    所以**抽 L2 不设样本量门槛**，一次观察也抽。
#    这个阈值只决定"什么时候不再叫它假设"。
CONFIRM_MIN_OBSERVATIONS: int = _int("CONFIRM_MIN_OBSERVATIONS", 2)

# ---------------------------------------------------------------- 分层检索（L2 优先）

# 命中 L2 后，横向展开同原理的"兄弟实例"最多带几条。
#
# 为什么要封顶：同一条原理下可能有几十个实例。全带上来会把上下文撑爆，
# 也会把跟当前问题无关的领域例子塞进去（"问微分方程却带出打仗的事"）。
# 设 0 = 不展开。
RETRIEVAL_BY_PRINCIPLE_LIMIT: int = _int("RETRIEVAL_BY_PRINCIPLE_LIMIT", 3)

# 兄弟实例的分数折扣。它不是"被查询命中"，只是"同族"，相关性弱于直接命中项。
# 折扣保证它**排在直接命中之后**，但又不至于低到被阈值切掉。
#
# 取 0.6 的依据：实测同原理跨域实例的判别力只有 +0.051（`哲学层用法.md`），
# 所以"同族"这条证据本身就弱 —— 给太高的权重会把无关领域的例子顶到前面。
RETRIEVAL_SIBLING_DISCOUNT: float = _float("RETRIEVAL_SIBLING_DISCOUNT", 0.6)
# 兄弟项自己的 query 相似度下限（审计 2026-10-20）：不能只靠“同原理”就进上下文。
# 0.20 是起点：过滤近乎正交的噪音，但保留跨域类比（真实嵌入跨域通常 0.3~0.4）。
RETRIEVAL_SIBLING_MIN_SIMILARITY: float = _float(
    "RETRIEVAL_SIBLING_MIN_SIMILARITY", 0.20
)

# 共享基类库的分数权重：默认继承，但私有记忆优先（Java 子类覆盖）。
SHARED_MEMORY_WEIGHT: float = _float("SHARED_MEMORY_WEIGHT", 0.90)

# ---------------------------------------------------------------- 共享访问的公平性

# 记忆系统是**共享资源**（对话进程要读、巩固/压缩进程要写）。
# 用户 2026-10-14 要求"读者优先"（他用的正是 408 读者-写者问题的说法）。
#
# ⚠️ 这一节**不是**在 SQLite 上加读写锁。
#    SQLite 的 WAL 模式本身就是读者优先（多读并发 + 单写独占，写不阻塞读）；
#    在它之上再手写一把锁只会更糟 —— 读者持锁会把写者推到 busy_timeout 超时。
#    所以公平性只做在**任务调度**这一层。
FAIRNESS_READER_FIRST: bool = _bool("FAIRNESS_READER_FIRST", True)

# 哪些任务算"写者"（不紧急、可以等，但不能永远等）。
# 对话要检索（读者，急），巩固/压缩是后台活（写者，可等）。
FAIRNESS_WRITER_KINDS: tuple[str, ...] = ("consolidate", "compress", "extract")

# 老化（aging）：写者每等这么久，优先级等效提前这么多。
# 这是防"写者饥饿"的标准修法 —— 纯读者优先下，对话一直有，巩固会永远排不上。
FAIRNESS_WRITER_AGING_SECONDS: int = _int("FAIRNESS_WRITER_AGING_SECONDS", 5)

# 写者等超过这么久就**直接插到读者前面**（老化把它顶上去）。
#
# 取 60 秒的依据：对话一轮是秒级，巩固任务晚一分钟无所谓；
# 但如果一个写者等了一分钟还没轮到，说明读者洪流已经把它饿住了 —— 那才是问题。
FAIRNESS_WRITER_PRIORITY_AGE: int = _int("FAIRNESS_WRITER_PRIORITY_AGE", 60)

# ---------------------------------------------------------------- 话题分段（附录 K.2）

# 落差阈值：相邻相似度比前一对**掉这么多**就算话题断点。
#
# ⚠️ 为什么用"落差"而不是"绝对相似度低于某值"：
#    本机实测本地小模型的余弦**被压得很扁**（任何两句中文都在 0.3–0.5，
#    阈值 0.6 一个都切不掉 —— 见 检索索引实测.md）。
#    所以"绝对阈值"在小模型上基本失效（所有相邻对的相似度都低）。
#    落差是**相对**的：分数整体偏低不影响"哪里掉得特别狠"的判断。
#
# ⚠️ 这个默认值是**起点，不是定论**。取值取决于真实语料，
#    必须用 `memory/segmenter.py` 的 `segmentation_calibration()` 标定后调整。
SEGMENT_BREAK_DELTA: float = _float("SEGMENT_BREAK_DELTA", 0.12)

# 单段最大条数：超过就强制切（防一个话题聊太久，摘要卡塞不下）。
SEGMENT_MAX_SIZE: int = _int("SEGMENT_MAX_SIZE", 12)

# 相邻两条隔这么久就断，**不管语义像不像**。
# 理由："什么时候说的"本身是信息 —— 隔了一夜的两句话即使是同一话题也该分开。
#
# ⚠️ 时间戳缺失时**不判、不断段**（保守放行）：
#    把"缺时间戳"当成"隔了很久"会把一段连续对话误切碎，而假切比不切更糟。
SEGMENT_IDLE_GAP_MINUTES: int = _int("SEGMENT_IDLE_GAP_MINUTES", 120)

# ---------------------------------------------------------------- 摘要卡提取（L2 生产端）

# 材料短于这个字数就**不调 LLM**（直接产降级卡）。
# 依据设计原则 7：LLM 只用在有价值的地方 —— 两三个字的寒暄提不出经验。
EXTRACT_MIN_CHARS: int = _int("EXTRACT_MIN_CHARS", 40)

# 材料少于这么多句就不调 LLM。与字数判据配合（两个都满足才调）。
EXTRACT_MIN_SENTENCES: int = _int("EXTRACT_MIN_SENTENCES", 2)

# 降级卡保留原话的字数上限。
#
# 为什么降级卡用"原话截断"而不是模板填空：
#   模板填空会生成"用户在 X 情况下采取了 Y"这种**看起来像结论**的句子，
#   但那些词是拼的、材料里没有 —— **比原话截断更糟，因为它伪装成了归纳**。
EXTRACT_DEGRADED_CHARS: int = _int("EXTRACT_DEGRADED_CHARS", 200)

# 一次巩固最多处理多少个话题段（防止一次跑几千条把 API 打爆）。
CONSOLIDATE_MAX_SEGMENTS: int = _int("CONSOLIDATE_MAX_SEGMENTS", 8)

# ---------------------------------------------------------------- L1 现象层（2026-10-23）
# 一个会话至少要有这么多条消息 / 这么多条用户消息，才值得算统计。
# 太少时统计没有意义（"1 条里 100% 是问句"不叫现象）。
L1_MIN_RECORDS: int = _int("L1_MIN_RECORDS", 6)
L1_MIN_USER_MESSAGES: int = _int("L1_MIN_USER_MESSAGES", 2)

# 独立回滚开关（审计 2026-10-24 P1-5）。
L1_ENABLED: bool = _bool("L1_ENABLED", True)
COMPRESSION_ENABLED: bool = _bool("COMPRESSION_ENABLED", True)
TIMELINE_ENABLED: bool = _bool("TIMELINE_ENABLED", True)
SHARED_MEMORY_ENABLED: bool = _bool("SHARED_MEMORY_ENABLED", True)

# 同轮图片/附件归到同一条话题线的时间窗（秒）。
ATTACHMENT_GROUP_GAP_S: float = _float("ATTACHMENT_GROUP_GAP_S", 60.0)

# QQ 引用回复：尝试给每条用户消息的**第一条**被动回复加 message_reference。
# 群/单聊官方接口是否支持取决于当前客户端/接口版本；不支持时平台会自动
# 去掉该字段重发（只多一次失败请求，之后本次进程不再尝试）。
QQ_QUOTE_ENABLED: bool = _bool("QQ_QUOTE_ENABLED", True)
# 只有隔了这么久（秒）才值得引用；附近的消息不引用。
QQ_QUOTE_GAP_S: float = _float("QQ_QUOTE_GAP_S", 1800.0)

# 分享缓冲：连续图片/聊天记录先短句接住，静默一段时间后合并回答一次。
# 只对“分享型”消息（附件/图片转述）生效；普通聊天仍即时回答。
# 分享/普通消息的 CSMA 式缓冲：
# 每来一条重置随机退避；队列还有消息就继续等；但最多等 MAX 秒，
# 避免用户一直打字导致机器人永远不开口。
SHARE_BUFFER_ENABLED: bool = _bool("SHARE_BUFFER_ENABLED", True)
SHARE_LISTEN_S: float = _float("SHARE_LISTEN_S", 3.0)
MESSAGE_IDLE_S: float = _float("MESSAGE_IDLE_S", 5.0)
MESSAGE_JITTER_S: float = _float("MESSAGE_JITTER_S", 2.0)
MESSAGE_MAX_WAIT_S: float = _float("MESSAGE_MAX_WAIT_S", 60.0)
SHARE_TEXT_IDLE_S: float = _float("SHARE_TEXT_IDLE_S", 1.5)

# 回答时最多带多少条最近原文（不是会话记忆上限，只是 prompt 窗口）。
# 2026-10-24 实测：用户 6 分钟前提的“标点”被 history[-6:] 截掉，
# 明明在 L0 里却答“没说过”。24 条覆盖普通一轮长对话，又不至于爆上下文。
HISTORY_PROMPT_MESSAGES: int = _int("HISTORY_PROMPT_MESSAGES", 24)
# 宿主内存里保留多少条；要比 prompt 窗口大，才有多余可裁。
SESSION_HISTORY_MAX_MESSAGES: int = _int("SESSION_HISTORY_MAX_MESSAGES", 48)

# ---------------------------------------------------------------- 对话内压缩（2026-10-23）
# 最近多少条消息仍用原文；更早的才允许压成上下文页。
COMPRESS_KEEP_RECENT: int = _int("COMPRESS_KEEP_RECENT", 6)

# 压缩页：**单页字数** 与 **整块总字数**。
# 为什么要卡：2026-11-03 实测一轮 prompt 里压了 5,031 字的「场景→行动→结果」经验卡
# （约 44 张），比真实对话长 4 倍 —— 模型于是照着"案例分析"的语体回答，
# 对用户的话下判断（"我不觉得有什么可羞的"），人味全没了。
COMPRESS_PAGE_CHARS: int = _int("COMPRESS_PAGE_CHARS", 160)
COMPRESS_PAGE_TOTAL_CHARS: int = _int("COMPRESS_PAGE_TOTAL_CHARS", 1200)
# dialogue = 用原文渲染成对话（默认）；cards = 老行为（用卡片摘要，可回滚）
COMPRESS_PAGE_STYLE: str = _str("COMPRESS_PAGE_STYLE", "dialogue")# 分段器不可用时的固定小段大小（条数）。
COMPRESS_CHUNK_SIZE: int = _int("COMPRESS_CHUNK_SIZE", 8)

# ---------------------------------------------------------------- 选择性巩固（T2.3）
#
# ★ 这是 M2 验收清单第 4 条："**低重要性簇被丢弃**（模拟选择性巩固）"。
#   也是本项目"选择性巩固"这个卖点的落点 —— 在它之前，
#   巩固的判据只有"段够长"（`EXTRACT_MIN_CHARS`），**没有价值判断**。
#
# 用户 2026-10-18：**"会话内压缩只会由长期记忆兜底"** ——
# 所以"丢弃"不是删数据，只是**不参与检索**（`archived`），原文一直在。
#
# 为什么用"内容分"而不是"总分"（这是实测逼出来的关键修正）：
#
#   `RuleImportanceScorer` 的**长度项权重 0.30**，`min(1.0, len/60)` 意味着
#   **40 字就白拿 0.20**。于是"长但空"的寒暄也能到 0.195~0.30 ——
#   用总分判断"低价值"**会被长度骗过去**（实测：门槛 0.15 一个都挡不住）。
#
#   所以把长度项**摘掉**，只看剩余的内容信号。实测区分度非常好：
#
#       纯寒暄（40/60/72 字）   内容分 **0.000**
#       中价值（准备考试）        0.200
#       高价值决策              0.500
#       高价值纠错              0.450
#
#   0.10 落在"纯寒暄"和"中价值"之间，留了安全余量。
#   ⚠️ 仍是小样本估的，真实语料上要重新标定。
CONSOLIDATE_MIN_CONTENT_SCORE: float = _float("CONSOLIDATE_MIN_CONTENT_SCORE", 0.10)

# ---------------------------------------------------------------- 巩固后脱钩（T2.7）
#
# 规格 T2.7：**巩固完成后，原始记录自动脱钩**（不再参与常规检索）。
#
# 为什么要有：巩固已经把材料压成了 L2 摘要。原文如果还参与检索，
# 就会出现"摘要和原文一起占 top-k"——**同一件事被算两次**。
#
# ⚠️ **默认关**（保守发布）：
#   1. L2 是"一次观察 = 假设"（`status=provisional`），可能不准；
#   2. 一开就意味着"检索只看到摘要"，而摘要的质量还没在真实语料上验过；
#   3. 脱钩是**可逆**的（`LogStore.unarchive`），但用户得先知道它存在。
#
# ★ 与 T2.6「下钻溯源」的关系（这是个必须说清的耦合）：
#   脱钩之后，**常规检索**看不到原文（省），但 **`retrieve_layered` 下钻时
#   强制 `include_archived=True`**（准）。否则一脱钩，"翻回原话"就断了 ——
#   而"能翻回原话"正是脱钩敢做的唯一理由。
CONSOLIDATE_UNHOOK_ENABLED: bool = _int("CONSOLIDATE_UNHOOK_ENABLED", 0) == 1

# ⚠️ **保护条款**：如果一段材料里**所有记录的 importance 都是 0**，
#    说明它们**根本没被打过分**（不是"分很低"）—— 这时**不许判低价值**。
#
#    为什么必须有这一条：不加就会把"没打分的数据"静默归档，比不筛更糟。
#    这个保护写在 `consolidator._run()` 里，见那里的注释。

# ---------------------------------------------------------------- 原理清单（跨域桥接的分组键）

# 原理清单文档的路径（人工维护）。
#
# ⚠️ 它装的是"**做法级通用原理**"（扬长避短、分而治之），
#    **不是** `哲学原则.md` 里的"项目设计原则"（记忆层与宿主解耦、大道至简）。
#    两者用途和粒度都不同，别混用 —— 我差点搞错。
#
# 从文档解析而不是硬编码在代码里：人工维护只要改文档，不用改代码。
# ⚠️ 2026-10-27：文档统一挪进了 docs/，这个路径跟着改。
#    基准清单是**运行时数据**（`memory/principles.py` 会读它），不是纯文档 ——
#    挪的时候必须同步改这里，否则原理名归一化会静默退化成空清单。
PRINCIPLE_CATALOG_PATH: str = str(
    Path(__file__).resolve().parent / "docs" / "参考" / "原理清单.md"
)

# ---------------------------------------------------------------- 原理举例注入（教学）

# 开场时最多教学几条原理。
#
# 为什么要有上限：这是**教学**不是检索，塞太多会挤掉真正有用的上下文。
# 而且用户明确说"会额外占用上下文"，所以宁少勿多。
TEACHING_MAX_PRINCIPLES: int = _int("TEACHING_MAX_PRINCIPLES", 3)

# 每条原理配几个例子。
#
# 取 2 的理由：带 1 个体现不出"跨域"（看不出这条原理的通用性）；
# 带 2 个刚好能对比出"同一道理在两个领域长得很不一样" —— 而这正是要教的东西。
# 带 3 个以上就开始挤上下文了。
TEACHING_EXAMPLES_PER_PRINCIPLE: int = _int("TEACHING_EXAMPLES_PER_PRINCIPLE", 2)

# 单个例子的字数上限（超出截断）。摘要卡本身很短，这个上限是防意外的长记录。
TEACHING_EXAMPLE_MAX_CHARS: int = _int("TEACHING_EXAMPLE_MAX_CHARS", 160)

# 开场教学持续几轮（之后不再注入）。
#
# 用户原话："这个哲学语句举例注入应该是**对话前期的提示词，后续则不再加入**，
#          因为会额外占用上下文。"
#
# 取 3 的理由：够模型看到几个例子、形成印象；再往后就该靠**正常检索**按需带回了。
# 一直注入会让模型依赖提示词里的例子，而不是自己从检索里找 ——
# 那就退化成"每次都得重新教"，违背设计原则 5（厚积薄发）。
TEACHING_TURNS: int = _int("TEACHING_TURNS", 3)

# 合并来源时，同一簇被重复观察，`observations` 每次加一。
# 是否需要额外的权重衰减（观察越久越轻）—— 现在不做，等有真实数据再定。

# ---------------------------------------------------------------- 重要性双通道（PRD §4.2）

IMPORTANCE_RULE_W: float = _float("IMPORTANCE_RULE_W", 0.6)
IMPORTANCE_LLM_W: float = _float("IMPORTANCE_LLM_W", 0.4)

# ---------------------------------------------------------------- 意图可信度（附录 J）

INTENT_TRUST_LLM_ON: bool = _bool("INTENT_TRUST_LLM_ON", True)
INTENT_TRUST_LLM_TIMEOUT_S: float = _float("INTENT_TRUST_LLM_TIMEOUT_S", 3.0)
INTENT_TRUST_LOW_IMPORTANCE_CAP: float = _float("INTENT_TRUST_LOW_IMPORTANCE_CAP", 0.2)

# ---------------------------------------------------------------- 巩固与下钻（M2 用，M1 只建位）

CONSOLIDATE_MIN_CLUSTER_IMPORTANCE: float = _float("CONSOLIDATE_MIN_CLUSTER_IMPORTANCE", 0.6)
DRILLDOWN_SCORE_THRESHOLD: float = _float("DRILLDOWN_SCORE_THRESHOLD", 0.35)
# L2 的分数是"余弦 × 一堆增强倍率"，和 L0 的加权分不是同一个尺度。
# 所以 L2 的置信/下钻只看**纯余弦**，并用自己的阈值（审计 2026-10-20）。
L2_CONFIDENCE_HIGH_BASE: float = _float("L2_CONFIDENCE_HIGH_BASE", 0.55)
L2_DRILLDOWN_BASE_SIMILARITY: float = _float("L2_DRILLDOWN_BASE_SIMILARITY", 0.35)
CONFIDENCE_HIGH_MIN: float = _float("CONFIDENCE_HIGH_MIN", 0.7)

# 置信度标注**是否显示给用户**（默认关，2026-10-19 真机首测后改）。
#
# 用户看到的第一条回复是：
#     （我在这件事上记得不清楚，下面是推测）
#     在
#     蹭饭的来了，有饭吗
# 他的原话是"回答的气泡上怎么是一段括号开头"。
#
# 这个标注本来是为了**诚实**（低置信就承认），但它一进聊天窗口就：
#   ① 出戏（像系统提示，不像人说话）；
#   ② 和人格冲突（胖鱼不会先念免责声明）；
#   ③ 一条回复里占掉一整行，气泡看起来更"机械"。
#
# 所以默认**不显示**；置信度仍然照常算、照常进指标（`metrics.confidence`），
# 只是不再塞进用户看到的那句话。真要排查时把开关打开即可。
CONFIDENCE_NOTE_VISIBLE: bool = _bool("CONFIDENCE_NOTE_VISIBLE", False)
PHILOSOPHY_FILTER_ON: bool = _bool("PHILOSOPHY_FILTER_ON", True)

# ---------------------------------------------------------------- 增强加权（§6.1）

ENHANCE_W_LESSON: float = _float("ENHANCE_W_LESSON", 1.5)
ENHANCE_W_BRIDGE: float = _float("ENHANCE_W_BRIDGE", 1.5)
ENHANCE_W_SUSPECT: float = _float("ENHANCE_W_SUSPECT", 0.3)
DENOISE_ALPHA_FLOOR: float = _float("DENOISE_ALPHA_FLOOR", 0.25)
# 多久没被验证，α 衰减到一半（天）。30 天：一个月没用 → 打五折。
DENOISE_ALPHA_HALFLIFE_DAYS: float = _float("DENOISE_ALPHA_HALFLIFE_DAYS", 30.0)
DENOISE_ALPHA_ENABLED: bool = _bool("DENOISE_ALPHA_ENABLED", True)
DOMAIN_GATE_DEFAULT: float = _float("DOMAIN_GATE_DEFAULT", 0.6)
DEDUP_SIMILARITY_THRESHOLD: float = _float("DEDUP_SIMILARITY_THRESHOLD", 0.95)

# ---------------------------------------------------------------- 峰谷时段（附录 I.4）

# 示例值；按实际 API 定价可配，不硬编码。实测与 DeepSeek 峰谷重合（工作日峰时价翻倍）。
TIDE_PEAK_WINDOWS: list[str] = _str_list("TIDE_PEAK_WINDOWS", ["09:00-12:00", "14:00-18:00"])

# ---------------------------------------------------------------- 领域门控（§6.1）

# ⚠️ 领域词表是**数据**，不是**机制**，所以放在配置里而不是硬编码进代码。
#    理由：规格没有给 domain 的取值清单（只举例 math/programming/novel/personal...），
#    而且不同用户、不同阶段要能换。词表为空时领域判定退化成"全部 other"，
#    那时门控系数恒为 1.0，等于关闭门控 —— 不会出错，只是没有降噪。
#
#    下面这份是按本机真实语料（WorkBuddy 4.5 个月）总结的初始值，见 检索降噪实测.md。
#    用户想加自己的领域，直接改这里或设环境变量 SCML_DOMAIN_VOCAB（JSON）即可。
DOMAIN_SEED_VOCAB: dict[str, list[str]] = {
    "study": ["考试", "408", "某科目", "马原", "政治", "某老师", "武忠祥", "张宇",
              "汤家凤", "李永乐", "核心考案", "真题", "考点", "错题", "复习",
              "概率", "线代", "微积分", "高数", "单词", "初试", "模拟题", "背诵"],
    "novel": ["凡尘问道", "小说", "章节", "续写", "大纲", "修仙", "陆衍", "韩子期",
              "筑基", "炼气", "灵根", "功法", "天阙门", "苍梧", "主角", "剧情"],
    "lab":   ["实验报告", "光纤", "消光比", "光功率", "损耗", "实验一", "实验二",
              "实验三", "实验四", "实验五"],
}

# 可选：用环境变量整个覆盖词表（JSON 字符串）。给不想改代码的场合用。
_domain_vocab_override = _raw("SCML_DOMAIN_VOCAB")
if _domain_vocab_override:
    try:
        import json as _json

        DOMAIN_SEED_VOCAB = _json.loads(_domain_vocab_override)
    except ValueError:
        print("[config] SCML_DOMAIN_VOCAB 不是合法 JSON，改用内置词表")

# 判不出来时是否升级到 LLM（设计原则 7：确定性优先，LLM 只处理疑点）。
# 关掉它就完全走规则：判不出的一律归 other，零成本。
DOMAIN_LLM_ON: bool = _bool("DOMAIN_LLM_ON", True)

# "抽象/类比意图"的信号词。规格 §6.1 原文举例：「类比/本质/换个角度」。
# 命中时门控放宽到 1.0 —— 因为这时候**跨领域正是用户要的**。
ABSTRACT_INTENT_WORDS: list[str] = _str_list(
    "ABSTRACT_INTENT_WORDS",
    ["类比", "本质", "换个角度", "相通", "共通", "类似的", "跳出来", "抽象", "迁移"],
)

# ---------------------------------------------------------------- 存储与并发

# SQLite journal 模式。**默认 WAL（write-ahead logging）**，理由是并发：
#   默认的 delete 模式下一次写会锁住整个库，多进程同时读写会直接退化成串行，
#   并出现偶发的 "database is locked" —— 那种问题只在高并发下偶发、极难复现。
#   WAL 允许多读 + 一写并行，是 SQLite 官方推荐的多进程用法。
# 见 巩固与并发架构.md 第五节。
SQLITE_WAL: bool = _bool("SQLITE_WAL", True)
# 写锁等待时间（秒）。并发写遇到锁时等这么久再报错。
SQLITE_TIMEOUT_S: float = _float("SQLITE_TIMEOUT_S", 15.0)

# ---------------------------------------------------------------- 可复现性（CODING_STANDARDS §四）

SEED: int = _int("SEED", 42)

# ---------------------------------------------------------------- FEATURE_* 开关（§8.1）

# 「建位不建实现」：上面这张表是 §8.1 的全部 12 个开关。
# 类型分两种（§8.1 表头）：
#   强开关 = binary，关了直接用不了  → bool
#   弱开关 = 连续权重，0~1 可调      → float
# 默认值是规格锁定值，不要随手改；开关只决定「参不参与」，切换不破坏数据（CODING_STANDARDS §二.3）。
#
# 实现在 M1 只用到 FEATURE_CONFIDENCE 相关的一处占位；其余按批次推进逐步填坑。

FEATURE_CONFIDENCE: bool = _bool("FEATURE_CONFIDENCE", True)
FEATURE_LESSON: bool = _bool("FEATURE_LESSON", True)
FEATURE_DOMAIN_GATE: float = _float("FEATURE_DOMAIN_GATE", DOMAIN_GATE_DEFAULT)
FEATURE_BRIDGE: bool = _bool("FEATURE_BRIDGE", True)
FEATURE_FORGET: float = _float("FEATURE_FORGET", 0.5)
FEATURE_SEED: bool = _bool("FEATURE_SEED", True)
FEATURE_METHOD: bool = _bool("FEATURE_METHOD", False)
FEATURE_DECISION: float = _float("FEATURE_DECISION", 0.0)
FEATURE_TRANSFER: bool = _bool("FEATURE_TRANSFER", False)
FEATURE_MULTI_LAYER: float = _float("FEATURE_MULTI_LAYER", 0.0)
FEATURE_TIDE: float = _float("FEATURE_TIDE", 1.0)
FEATURE_INFO_WEIGHT: float = _float("FEATURE_INFO_WEIGHT", 0.0)

# ---------------------------------------------------------------- §8.2 决定权

# 授权梯度，供 M2 的「AI 自适应调节」判断哪些开关 AI 能自动动。
#   用户独占 = 安全/隐私红线，AI 不可触碰
#   自适应   = AI 可调，用户可覆盖
#   建议     = AI 只能提议，用户点头才动
#   手动     = 仅用户配置
FEATURE_OWNERSHIP: dict[str, str] = {
    "FEATURE_CONFIDENCE": "用户独占",
    "FEATURE_TRANSFER": "用户独占",
    "FEATURE_DOMAIN_GATE": "AI自适应",
    "FEATURE_BRIDGE": "AI自适应",
    "FEATURE_FORGET": "AI自适应",
    "FEATURE_TIDE": "AI自适应",
    "FEATURE_METHOD": "AI建议",
    "FEATURE_DECISION": "AI建议",
    "FEATURE_MULTI_LAYER": "AI建议",
    "FEATURE_INFO_WEIGHT": "AI建议",
    "FEATURE_LESSON": "用户可调",
    "FEATURE_SEED": "用户手动",
}

# AI 不可擅自变更的开关（§8.2 铁律）
AI_FORBIDDEN_FEATURES: frozenset[str] = frozenset(
    name for name, owner in FEATURE_OWNERSHIP.items() if owner == "用户独占"
)

# ---------------------------------------------------------------- 巩固（M2 生产端）
#
# 会话结束时要不要真的跑一次巩固（把这段对话提炼成经验卡 + 记原理候选）。
#
# ⚠️ **这会花钱**：一次巩固最多 `CONSOLIDATE_MAX_SEGMENTS` 次 LLM 调用
#    （当前 8 次），而且只对"够长的话题段"触发，短寒暄不调。
#    同一段材料重复跑会命中 `llm_cache`，不重复计费。
#
# 为什么默认**开**：巩固是这个系统的**核心能力**（"睡眠巩固记忆层"），
#    关着的话用户看到的就只是个普通聊天机器人 —— 经验层永远不会长出来。
# 想省钱/只想跑管线就设 `CONSOLIDATE_ON_SESSION_END=0`（或改 .env）。
CONSOLIDATE_ON_SESSION_END: bool = _bool("CONSOLIDATE_ON_SESSION_END", True)

# ---------------------------------------------------------------- 跨会话聚类（T2.2）
#
# 窗口内提取只看一个会话；它发现不了"用户在不同会话反复遇到同一类问题"。
# 跨会话聚类把**未巩固**的记录按 embedding 聚成簇，再按簇提取。
#
# ⚠️ 阈值是**起点**，不是标定结果：本地小模型余弦分数偏扁，真实嵌入要重新标。
#    距离 = 1 - 余弦相似度；0.28 ≈ 相似度 0.72。
CONSOLIDATE_CLUSTER_ENABLED: bool = _bool("CONSOLIDATE_CLUSTER_ENABLED", True)
CONSOLIDATE_CLUSTER_DISTANCE: float = _float("CONSOLIDATE_CLUSTER_DISTANCE", 0.28)
CONSOLIDATE_CLUSTER_MIN_RECORDS: int = _int("CONSOLIDATE_CLUSTER_MIN_RECORDS", 2)
CONSOLIDATE_CLUSTER_MIN_SESSIONS: int = _int("CONSOLIDATE_CLUSTER_MIN_SESSIONS", 2)
# 一个簇最多多少条；超了切成多个簇（避免一个簇把整库吞了）
CONSOLIDATE_CLUSTER_MAX_RECORDS: int = _int("CONSOLIDATE_CLUSTER_MAX_RECORDS", 12)

# ---------------------------------------------------------------- 定时巩固（T2.8，2026-10-20）
#
# 问题：`on_session_end` 只在**停服务**时跑。服务长期挂着（测试人员就是这么用的），
# 会话永远不"结束" → 未巩固材料一直堆在 L0，**L2 永远长不出来**。
#
# 解决：后台每隔一段时间扫一遍，把**空闲超过阈值**的会话就地巩固。
# 不打断正在说话的人（拿 per-chat 锁），也不阻塞回复（独立线程）。
CONSOLIDATE_IDLE_ENABLED: bool = _bool("CONSOLIDATE_IDLE_ENABLED", True)
# 一个会话安静多久算"这一段说完了"，可以巩固（分钟）
CONSOLIDATE_IDLE_MINUTES: int = _int("CONSOLIDATE_IDLE_MINUTES", 30)
# 后台扫描间隔（秒）。太密会白扫，太疏会让 L2 长得慢
CONSOLIDATE_SCAN_INTERVAL_S: int = _int("CONSOLIDATE_SCAN_INTERVAL_S", 60)

# ---------------------------------------------------------------- 消息聚合（"一句话分几条发"）
#
# 用户 2026-10-16 的背景：
#   > 用户不可能说像我们现在这样一次性全给你说完，大概率是**一句一句分开发的**。
#   > AI 也不可能一次性回复大量文字，也应当**一句一句的发**。
#
# 修法来自外部评审建议的**四实体模型**（`分句交互设计.md` 第八章）：
#   `raw_message`（平台原始消息）/ `turn_envelope`（逻辑轮次）
#   / `answer`（完整回答）/ `delivery_chunk`（发送分片）
#
# ⚠️ 用户要求这些数字**可配**（以后按真实聊天习惯校准）。

# 静默窗口：用户停手多久算"说完了"。
#
# 用户自己给的类比很准（CSMA/CA 的载波监听 + 退避）：
#   "先退避一段时间，如果时间间隔内没有检测到输入，那么就打包成一个问题发送过去"
#
# 为什么 2.5 秒：正常人打一句话的停顿一般不超过它；
# 太短（1 秒）会把"想词"的停顿误判成说完了，把一句话切成两轮。
MESSAGE_SILENT_WINDOW_S: float = _float("MESSAGE_SILENT_WINDOW_S", 2.5)

# 一条回复最多拆成几个气泡（默认 3）。
#
# 2026-10-19 真机首测：用户看到一条气泡里塞了三段话，问
# "为什么一个气泡连发三句话"。他要的是"一句话一个气泡"。
#
# 为什么**不能无限拆**：QQ 官方接口的被动回复有次数上限
# （单聊 4 次 / 群 5 次）。留一个余量给表情包，所以最多 3 个文字气泡。
MESSAGE_MAX_BUBBLES: int = _int("MESSAGE_MAX_BUBBLES", 3)

# 单个气泡的**字数上限**（超过就在逗号处断开再拆一个气泡）。
#
# 用户 2026-10-26：
#   > 不一定非得把一句话说完了然后塞一个气泡里，有时候按逗号划分也是可以的
#   > 你就直接一句简短的话来说明一下你的看法 不超过 10 个字左右
#
# 0 = 关闭（只按句号/换行拆，老行为）。
MESSAGE_BUBBLE_MAX_CHARS: int = _int("MESSAGE_BUBBLE_MAX_CHARS", 26)

# 回复里的符号是否"自然化"（2026-10-26）。
#
# 用户解释了原因：
#   > 活人聊天更喜欢方便快捷 很少会有人专门去找符号的
#   > 为什么逗号和句号常用 因为这两个符号和中文拼音 26 键在一个界面 不用来回切换
#
# 开：闲聊回复里 % → 百分之、ASCII 标点 → 中文标点、去掉 markdown 标记；
# 关：原样发出（技术回答本来就该保留符号）。
CHAT_NATURALIZE_ENABLED: bool = _bool("CHAT_NATURALIZE_ENABLED", True)

# 技术/解释类回复的长度上限（2026-10-27）。
#
# `trim_casual_reply` 只对**闲聊**生效，所以讨论"上下文/记忆系统/token"时
# 完全没有上限 —— 实测出现过 273 字、拆成 3 个 90 字气泡（用户："一大段"）。
# 这里给个更宽的上限（比闲聊宽松，但绝不是一句 273 字）。
# 代码块 / 链接 / 报错栈不截。
TECH_REPLY_MAX_CHARS: int = _int("TECH_REPLY_MAX_CHARS", 180)

# ---------------------------------------------------------------- 逐轮追踪（2026-10-27）
#
# 管理页面的诊断功能要有"当时真正发生了什么"的记录。开关关掉时零开销
# （不建表、不写库），出问题也能立刻回滚。
TURN_TRACE_ENABLED: bool = _bool("TURN_TRACE_ENABLED", True)
# trace 的保留天数：过期先删大块（prompt/检索），汇总再留 3 倍时间。
# L0 原话不受影响 —— trace 删了不影响记忆。
TURN_TRACE_KEEP_DAYS: int = _int("TURN_TRACE_KEEP_DAYS", 7)

# ---------------------------------------------------------------- 写操作预检（2026-10-28）
#
# 危险操作必须"先 dry-run 看预览，再确认执行"。预检结果超过这个时间就失效，
# 必须重新预检 —— 否则可能出现"看的是 A、执行的是 B"（参数或目标状态已经变了）。
OPS_PREVIEW_TTL_S: int = _int("OPS_PREVIEW_TTL_S", 300)

# ---------------------------------------------------------------- 工具调用（2026-10-28）
#
# 模型可以调"联网搜索/读网页"（DeepSeek 官方 /v1/tools/search、/fetch）。
# 三条上限都是为了"别让一次闲聊偷偷花掉几毛钱"：
TOOL_CALLING_ENABLED: bool = _bool("TOOL_CALLING_ENABLED", True)
# 最多几轮"模型→工具→模型"（每轮 = 一次额外的 LLM 调用，也是钱）
TOOL_MAX_ROUNDS: int = _int("TOOL_MAX_ROUNDS", 2)
# 一轮里最多几次工具调用（搜索/抓取都是按次计费）
TOOL_MAX_CALLS_PER_TURN: int = _int("TOOL_MAX_CALLS_PER_TURN", 3)
# 单次工具调用超时（秒）
TOOL_TIMEOUT_S: float = _float("TOOL_TIMEOUT_S", 15.0)
# 工具结果塞回模型的字符上限（超出截断，防止一次抓取吃掉半个上下文）
TOOL_MAX_OUTPUT_CHARS: int = _int("TOOL_MAX_OUTPUT_CHARS", 3000)
# 搜索/抓取接口的 base（默认就是 DeepSeek 开放平台）
SEARCH_API_BASE: str = _str("SEARCH_API_BASE", "https://api.deepseek.com")

# 气泡之间的间隔（秒）。人是"打完一句、停一下、再打下一句"，
# 连发 0 延迟会像复制粘贴。2026-10-23 测试反馈"回复太快"，默认调到 1.2 秒，
# 实际发送时还会在 0.7~1.3 倍之间抖动（见 im_adapter._send_reply）。
MESSAGE_BUBBLE_GAP_S: float = _float("MESSAGE_BUBBLE_GAP_S", 1.2)

# 第一条正文发出前的"人在打字"延迟（秒）。
# 模型 2 秒就吐完 100 字，用户会觉得"秒回一大段"；
# 只对闲聊生效，技术问题不拖。测试替身没有 supports_human_delay，不受影响。
MESSAGE_FIRST_REPLY_DELAY_S: float = _float("MESSAGE_FIRST_REPLY_DELAY_S", 1.0)

# 气泡数量是否随内容变化（1~3 个），避免"每条都三个"的新规律。
# 只在支持该能力的平台（QQ）生效；测试替身不受影响。
MESSAGE_BUBBLE_VARIATION: bool = _bool("MESSAGE_BUBBLE_VARIATION", True)

# 最大窗口：**从第一条消息起算，绝不重置**。
#
# 这是 CSMA/CA 里"最大退避 / 放弃等待"的角色 —— 防"用户一直说，永远不回"。
#
# ⚠️ 用户提过要不要照搬 CSMA/CD 的**二进制指数退避**（说得越多等越久）。
#    **我没有采纳**，理由见 `分句交互设计.md` 第八章：
#    网络里的"冲突"是坏事（要拉开距离），而"用户还在说"是好事（要继续等）——
#    信号相反，指数增长会变成"越想说清楚、回得越慢"，而且会被这个上限吃掉。
MESSAGE_MAX_WINDOW_S: float = _float("MESSAGE_MAX_WINDOW_S", 9.0)

# ---------------------------------------------------------------- 人格（2026-10-19）
#
# 用户："测试也是要人格的。默认用**蓝色大肥鱼**的人格。人格支持**一键切换**。"
#
# 人格和记忆是**两件事**（见 `personas/__init__.py` 的说明）：
#   · 记忆 = "这个人说过什么"（存库）
#   · 人格 = "**回答的人**怎么说话"（是文件 `personas/<名字>.md`）
#
# 一键切换：`python launch_qq.py --persona neutral`
# 或者改 `.env` 里的 `SCML_PERSONA=...`
#
# ⚠️ 人格**绝不能进记忆** —— 否则会被当成"用户的信念"存下来。
SCML_PERSONA: str = _str("SCML_PERSONA", "blue_fish")

# ---------------------------------------------------------------- 内心戏 / 碎碎念（2026-10-19）
#
# 用户："内心戏和碎碎念可以加 感觉会很有意思"。
#
# ⚠️ QQ 被动回复单聊最多 4 次、群 5 次；所以**每轮最多加一条**：
#   要么开场一句"内心戏"（在调 LLM 之前发，缓解等待感），
#   要么结尾一句"碎碎念"（模型自己写，作为另一条气泡）。
#   不会两条都加，也不会每轮都有（那就成新规律了）。
PERSONA_SIDE_CHAT_ENABLED: bool = _bool("PERSONA_SIDE_CHAT_ENABLED", True)
# 触发概率（闲聊时）。两个都触发时随机二选一，所以"有加料"的总概率约 1-(1-a)(1-b)。
PERSONA_TEASER_PROB: float = _float("PERSONA_TEASER_PROB", 0.25)
PERSONA_MURMUR_PROB: float = _float("PERSONA_MURMUR_PROB", 0.25)

# 开场"内心戏"的短句库（**不调 LLM**，所以能立刻发出去）。
# 要能看出是"在想"，不是"在卖萌"；每条都要短。
PERSONA_TEASER_LINES: tuple[str, ...] = (
    "唔……",
    "等下，我想想",
    "这题有点意思",
    "别催别催",
    "让我盘一下",
    "嗯…有点绕",
    "我先捋捋",
    "啊这",
    "行，我看看",
)

# ---------------------------------------------------------------- QQ 官方机器人（API v2，2026-10-19）
#
# ⚠️ 换掉了旧方案（NapCat / Lagrange + OneBot 11）。理由不是"官方更时髦"，
#    是旧方案实测走不通 / 风险不可控：
#      · NapCat 要求 QQ 9.9.22，用户是 9.9.32 —— 注入后 QQ 立刻退出（实测）；
#      · Lagrange 是第三方协议，腾讯风控**可能封号**；
#      · 协议端一升级，我们的对接就可能整体失效。
#
# 官方开放平台（https://q.qq.com）给的是：AppID + AppSecret → access_token
# → OpenAPI（发消息）+ WebSocket 网关（收消息）。**不需要在本机跑 QQ 客户端**。
#
# 配置怎么来：QQ 开放平台 → 机器人管理端 → 开发设置，能看到 AppID / AppSecret。
# ⚠️ AppSecret 是密钥，只放 `.env`，**不要提交、不要打印**。
QQ_BOT_APPID: str = _str("QQ_BOT_APPID", "")
QQ_BOT_SECRET: str = _str("QQ_BOT_SECRET", "")
QQ_BOT_BASE_URL: str = _str("QQ_BOT_BASE_URL", "https://api.bot.qq.com")
#
# intents 是一张位图。`1 << 25` = GROUP_AND_C2C_EVENT，
# 它同时覆盖：单聊消息（C2C_MESSAGE_CREATE）、群里@机器人（GROUP_AT_MESSAGE_CREATE）、
# 加好友/被拉群等事件。只要单聊 + 群@，就不要多开位 ——
# 开了没权限的位，网关会直接报 4014 并关闭连接（官方文档「事件订阅 Intents」）。
QQ_BOT_INTENTS: int = _int("QQ_BOT_INTENTS", 1 << 25)
#
# 官方接口超时与断线重连间隔（秒）。
QQ_BOT_HTTP_TIMEOUT_S: float = _float("QQ_BOT_HTTP_TIMEOUT_S", 20.0)
QQ_BOT_RECONNECT_S: float = _float("QQ_BOT_RECONNECT_S", 3.0)

# ---------------------------------------------------------------- 媒体理解（2026-10-19）
#
# 用户分享链接/图片时，机器人原来**完全看不到附件**，却会嘴硬说"图片我能看"
# （真机首测抓到）。这里统一成"媒体理解层"：
#   · 图片 → DeepSeek 视觉（同一个 key）→ OCR/描述
#   · 链接 → 抓标题/描述/封面（抖音用 Googlebot UA 能拿到 SSR 元数据）
#   · 视频 → **暂不支持**，明确说"看不了视频"，不装懂
#
# 为什么不接豆包 C 端：C 端没有公开 API，只能 UI 自动化/ADB，
# 违反 ToS、账号有风险、服务端不可靠（详见 决策记录.md §63）。
MEDIA_UNDERSTANDING_ENABLED: bool = _bool("MEDIA_UNDERSTANDING_ENABLED", True)
MEDIA_LINK_METADATA_ENABLED: bool = _bool("MEDIA_LINK_METADATA_ENABLED", True)
# 一条消息最多处理几张图（多了慢且贵；QQ 本来就很少一次发很多）
MEDIA_MAX_IMAGES: int = _int("MEDIA_MAX_IMAGES", 2)
# 单张图上限（字节）。超过就跳过并如实说，不要拖垮整轮。
MEDIA_MAX_IMAGE_BYTES: int = _int("MEDIA_MAX_IMAGE_BYTES", 8 * 1024 * 1024)
MEDIA_HTTP_TIMEOUT_S: float = _float("MEDIA_HTTP_TIMEOUT_S", 20.0)
# 媒体结果缓存多久（秒）。同一链接/图片反复发不该反复花钱。
MEDIA_CACHE_TTL_S: int = _int("MEDIA_CACHE_TTL_S", 7 * 24 * 3600)
# 视觉输出预算。2026-10-23 实测：600 会被 reasoning 全部吃掉，正文为空，
# 用户看到“图没打开/看不见”。deepseek-flash 的思考长度不可控，给足 3000；
# 仍为空时 `describe_image` 会自动翻倍重试一次。
MEDIA_VISION_MAX_TOKENS: int = _int("MEDIA_VISION_MAX_TOKENS", 3000)

# 发给用户时，单个分片的最大字符数（平台限制的兜底）。
# 评审建议：**先按空行分段，再按这个上限硬切**。
MESSAGE_CHUNK_MAX_CHARS: int = _int("MESSAGE_CHUNK_MAX_CHARS", 1200)

# ★ 消息模型 + 话题线**是否接到宿主路径上**（默认**关**）。
#
# 关着的时候，`MindAdapter` 的行为**和以前完全一样** —— 不建 MessageStore、
# 不抽实体、不判归属、不写任何新表。这是刻意的：
#
#   1. 这条链路（`MessageStore` 五张表 + `thread_router` + `entity_extractor`）
#      目前**只在测试里跑过**，没有真实流量验证；
#   2. 它是**旁路**：即使它出错，也不能影响正常回复（`_track_message` 里吞异常）；
#   3. 但它一旦能跑，就该有开关能在不删代码的情况下关掉。
#
# 打开方式：`MESSAGE_MODEL_ENABLED=1`。
# ⚠️ 打开后数据会写进 `data/` 下的库 —— 先用一个**非生产**的 DATA_DIR 试。
MESSAGE_MODEL_ENABLED: bool = _int("MESSAGE_MODEL_ENABLED", 0) == 1

# ---------------------------------------------------------------- 话题线的"工作集"
#
# ★ 用户 2026-10-18（原话）：
#   > 我们可以借助 **LRU 页内置换算法**的思想，每一条逻辑线都视为一个主题。
#   > **会话圆内应该限定主题的数量**，同时加以改进 —— 数量可以**临时多 1 到 2 个的冗余**，
#   > 用于额外加入主题，相当于是会话的堆了。
#   > 平时正常新建会话的时候加入主题是不考虑冗余的。
#   > 有种把逻辑线做成**带 PCB 的进程**的感觉了。
#
# 为什么必须有这个上限：
#   `expand_by_graph` 的 `d=1` 是"**每条支线的最新点**"。
#   如果用户有 50 条线，半径 1 就有 49 个候选 —— **半径直接爆掉**，
#   而且这些线里大部分是"很久没提过的"。
#
# 所以：**图展开只展开工作集内的线**（最近的几条）。
#
# ⚠️ 但**判断归属（`thread_router`）必须看全部线** ——
#    如果只看工作集，用户提到第 10 条线的旧话题时会被误判成"新话题"。
#    **"展开"要省，"判断"不能漏。** 这是两件事。
#
# 换入/换出不需要额外字段：`thread.updated_at` 就是 LRU 的"最近使用时间"，
# 用户一提到某条线（`ingest` 更新它）它就自然回到工作集前面。
#
# 取 8 的依据（用户 2026-10-18："建议从 8 开始试"）：
#   · 人同时"在聊"的话题一般不超过 5~7 个；
#   · 加 2 条余量 → 8。
#
# ⚠️ 工作集**只影响"顺带展开"**，不影响"明确提及"：
#    用户提起第 15 条旧线（不在工作集里）时，`thread_router` 仍然判得到
#    （判断看全量），判到后 `ingest` 更新 `updated_at` → **自动回到工作集前面**。
#    所以"漏"只发生在"用户没明说、只想顺带看到"的情况 —— 那可接受。
THREAD_WORKING_SET: int = _int("THREAD_WORKING_SET", 8)

# 冗余：允许临时多几条（用户说的"临时多 1 到 2 个"）。
#
# 为什么要有冗余：新话题刚建线时，它和旧的活跃线会短暂并存。
# 没有冗余的话，新建一条就会立刻挤掉一条老线，可能把正在聊的挤走。
THREAD_WORKING_SET_SLACK: int = _int("THREAD_WORKING_SET_SLACK", 2)

# ---------------------------------------------------------------- 图展开（按步长，不按时间）
#
# ⚠️ 这里**刻意没有"按小时的半衰期"**：那个被 GPT 否决过（决策记录 37.2）——
#    会话内容的相关性由**话题状态**决定，不由墙钟时间决定。
#    用户说的"半衰期"指**逻辑顺序**（谁在谁后面说的），所以衰减单位是**步**：
#      d=0 锚点线最新点；d=1 其他线最新点；d=n+1 任意线往前第 n 条。
#
# 半径 2 = "主线最新 + 其他各线最新 + 主线往前两条"。再大就会把很久以前的
# 事件拉进来；用户的规则本来就是"以最新事件点为圆心"。
THREAD_GRAPH_RADIUS: int = _int("THREAD_GRAPH_RADIUS", 2)
# 一次最多带几个事件点进 prompt（防止工作集全都在圈内时撑爆上下文）。
THREAD_GRAPH_LIMIT: int = _int("THREAD_GRAPH_LIMIT", 12)

# ---------------------------------------------------------------- 工作集的 CLOCK（2026-10-26）
#
# 用户的原话："借用页面置换算法 clock 的思想 …… 被换进工作集也要降一级吧，
# 不然都是满的，你后面怎么知道换哪个"。
# 总开关关掉时，行为退回"按最近使用取前 N 条"（老逻辑，便于对比与回滚）。
THREAD_CLOCK_ENABLED: bool = _bool("THREAD_CLOCK_ENABLED", True)
# 堆：证据不足的新话题最多占几个临时位（用户 2026-10-18 说的"临时多 1 到 2 个"）。
THREAD_HEAP_SIZE: int = _int("THREAD_HEAP_SIZE", 2)
# 候补区：刚从主集被挤出的线先在这里等一会儿，被提到就复活；
# 这里也满了才"真正遣送"（status=dormant）。取 3：要能盖住"切走又切回来"的跨度，
# 但超过 3 就成第二个主集了，8 这个数就失去意义。
THREAD_VICTIM_SIZE: int = _int("THREAD_VICTIM_SIZE", 3)

# ---------------------------------------------------------------- 检索参数的授权与冷却
#
# 用户 2026-10-15 明确要求：
#   > 检索权重这个参数是很重要的，**不推荐 AI 可以乱改**。
#   > 这个可以固定**每隔上半个月或者一星期**才能修改，
#   > 然后预留个接口**由我授权**。反正这个项目的运维也是我。
#
# 这个要求为什么必要（不是保守）：检索权重 w1/w2/w3 是**全局**的 ——
# 一改，**所有**记忆的排序同时变。而"排序变差了"**不报错**，
# 只表现为"答得不太对"，属于**无声错误**（本项目最怕这类）。
# 所以它不能进"AI自适应"那一档。
#
# 三档归属（与上面的 FEATURE_OWNERSHIP 同一套口径）：
RETRIEVAL_PARAM_OWNERSHIP: dict[str, str] = {
    # ★ 全局权重：**AI 只能提议**。改了要用户授权，且有冷却期。
    "RETRIEVAL_W1": "AI建议",
    "RETRIEVAL_W2": "AI建议",
    "RETRIEVAL_W3": "AI建议",
    "RECENCY_HALFLIFE_H": "AI建议",
    "IMPORTANCE_GAMMA": "AI建议",
    # 每条记忆自己的降权系数 α_m：**允许自动调**。
    #   与全局权重的关键区别：影响面只有这一条，调错了一眼看得出、也容易回退。
    #   规格把它设计成"突触稳态降噪"，本来就该自动（见 经验学习速度与三态.md）。
    "CONDENSED_ALPHA": "AI自适应",
    # 检索噪声上限
    "ENHANCE_W_SUSPECT": "AI建议",
}

# 权重类参数的**冷却期**（秒）。默认 7 天 —— 用户说"一星期或半个月"，
# 取较短的那个，理由：太长的冷却会让"发现问题→修"之间隔太久，
# 而权重问题正是"要早点发现"的那类。
PARAM_CHANGE_COOLDOWN_S: int = _int("PARAM_CHANGE_COOLDOWN_S", 7 * 24 * 3600)

# ★ 冷却期内的**紧急调整配额**（用户说的"冗余机会"）。
#
# 用户原话：
#   > **加几次冷静期之中的冗余机会**，也是由运维来决定是否使用。
#   > 万一冷静期之中明显发现检索的不怎么行是不是。
#
# 默认 1 次。为什么**不给多**：配额是"紧急通道"，设计上就该用得憋屈 ——
# 无限额的话冷却期等于不存在，而冷却期存在的理由是
# "**改了要等一段时间才看得出效果**"，频繁改会让你永远在追噪声。
# 设 1 意味着：真发现明显问题时能立刻救一次，但救完必须等下一个冷静期。
PARAM_FORCE_ALLOWANCE: int = _int("PARAM_FORCE_ALLOWANCE", 1)

# 全局权重的合法区间。提案越界的直接拒（而不是夹紧 —— 夹紧要让人看见）。
#
# 为什么 w1（相关度）下限不能太低：它是检索的主信号，
# 压太低会让"近因"和"重要性"主导排序 —— 那等于退化成"按时间排序"。
# ---------------------------------------------------------------- 情绪策略的受管参数（2026-11-09）
#
# 为什么它们必须受管：这三个一改，**所有轮次**的行为同时变，而"变差了"不报错
# —— 只表现为"她性格怪怪的"（无声错误）。所以它们属于 `AI建议` 档：
# AI 只能提议，改动要人工授权 + 冷却期 + 审计。
#
# 三者**都住在 `schema_v3.yaml` 里**（不是本文件的常量）。所以改动不是 setattr，
# 而是写进 `EMOTION_OVERRIDE_PATH` 这份覆盖文件，由引擎在装配时叠在 YAML 之上。
# 覆盖文件可以删 —— 删掉就回到 YAML 的默认值（这是"可回滚"最省事的实现）。
EMOTION_OVERRIDE_PATH: Path = DATA_DIR / "emotion" / "policy_overrides.json"

EMOTION_PARAM_SPEC: dict[str, str] = {
    # 参数名 → 它在 schema 里管什么
    "wiring_strength": "wiring.default_strength（接头层的 k：人格影响力度）",
    "situational_base_table": "scenes.cells[].base（情境基础分表）",
    "trigger_weight": "triggers.values[].weight（雷点权重）",
}

# 合法区间。越界**直接拒**，不夹紧（夹紧会让人以为改成功了）。
EMOTION_PARAM_BOUNDS: dict[str, tuple[float, float]] = {
    "wiring_strength": (0.10, 0.80),   # 0.4 是默认；再大就会"状态主导"
}

# ---------------------------------------------------------------- 检索权重的合法区间
RETRIEVAL_W_BOUNDS: dict[str, tuple[float, float]] = {
    "RETRIEVAL_W1": (0.30, 0.70),
    "RETRIEVAL_W2": (0.10, 0.40),
    "RETRIEVAL_W3": (0.05, 0.30),
}

# AI **绝对不许**自动改的检索参数（授权梯度里的"用户独占"）
RETRIEVAL_AI_FORBIDDEN: frozenset[str] = frozenset(
    name for name, owner in RETRIEVAL_PARAM_OWNERSHIP.items() if owner in {"用户独占", "用户手动"}
)

FEATURE_NAMES: tuple[str, ...] = tuple(FEATURE_OWNERSHIP.keys())


def feature_value(name: str) -> bool | float:
    """按名字取开关当前值（供检索/巩固侧统一读取，避免到处写 globals()）。"""
    if name not in FEATURE_OWNERSHIP:
        raise KeyError(f"未知开关：{name}（合法的见 config.FEATURE_OWNERSHIP）")
    return globals()[name]


def is_weak_feature(name: str) -> bool:
    """弱开关 = 连续权重；强开关 = 布尔。用于校验调用方有没有把 0.6 当 True 用。"""
    value = globals()[name]
    return isinstance(value, float) and not isinstance(value, bool)


# ---------------------------------------------------------------- 自检用快照

def _retrieval_top_k_effective() -> int:
    """按「环境变量 > .env > 默认值」现算一次 RETRIEVAL_TOP_K。

    这个函数只给自检用：验证脚本要在**同一个进程里**检查优先级，
    而 importlib.reload 会造出第二个模块实例（import 到旧引用的代码看不出变化），
    所以这里不 reload，改为直接复算一遍。
    """
    return _int("RETRIEVAL_TOP_K", RETRIEVAL_TOP_K)


def snapshot() -> dict[str, object]:
    """把当前生效的配置整体导出。

    CODING_STANDARDS §四要求「每次跑批把当时的完整配置一起落盘，否则结果无法复现」，
    这个函数就是那份存档的来源。
    """
    keys = [
        "LLM_BACKEND", "LLM_MODEL", "EMBED_BACKEND", "EMBED_MODEL",
        "RETRIEVAL_W1", "RETRIEVAL_W2", "RETRIEVAL_W3",
        "RECENCY_HALFLIFE_H", "IMPORTANCE_GAMMA", "RETRIEVAL_TOP_K",
        "RETRIEVAL_KEYWORD_WEIGHT",
        # 图展开/工作集（2026-10-25）：这些都直接影响"哪些记忆进上下文"，
        # 不进快照的话，同一份输入换个半径跑出来的结果就复现不了。
        "THREAD_WORKING_SET", "THREAD_WORKING_SET_SLACK",
        "THREAD_GRAPH_RADIUS", "THREAD_GRAPH_LIMIT",
        "IMPORTANCE_RULE_W", "IMPORTANCE_LLM_W",
        "CONSOLIDATE_MIN_CLUSTER_IMPORTANCE", "DRILLDOWN_SCORE_THRESHOLD", "CONFIDENCE_HIGH_MIN",
        "ENHANCE_W_LESSON", "ENHANCE_W_BRIDGE", "ENHANCE_W_SUSPECT",
        "DENOISE_ALPHA_FLOOR", "DOMAIN_GATE_DEFAULT",
        "TIDE_PEAK_WINDOWS", "SEED", "DATA_DIR",
    ]
    snap: dict[str, object] = {key: globals()[key] for key in keys}
    snap["DATA_DIR"] = str(DATA_DIR)
    snap["features"] = {name: feature_value(name) for name in FEATURE_NAMES}
    return snap


def ensure_dirs() -> None:
    """建好数据目录。空目录不进 git，这里保证运行时一定存在。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    METRICS_DIR.mkdir(parents=True, exist_ok=True)
