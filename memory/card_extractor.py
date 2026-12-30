"""摘要卡提取：L0/L1 材料 → L2 经验卡（`principle` 引用的**生产者**）。

规格来源：
    §5.3  L2 经验级 = "模式/策略/教训（**场景→行动→结果卡片**）"
    §C.8  跳层产物必须标注 `extraction_path`

## 为什么卡片必须是"场景→行动→结果"

**实测结论，不是形式要求**（`哲学层用法.md`）：把表述改写成这个形状之后，
跨域相似度从 **0.499 → 0.703（+0.204）**。

也就是说：**只有这种形状才带得动通用性** —— 而通用性正是 L2 存在的意义
（它是"以一部分通用性为代价换来的可检索性"，那被换掉的通用性得靠结构补回来）。

## 设计原则 7 的落点：**LLM 用于疑点，且必须有确定性回落**

LLM 会出错（格式跑偏、编造、超时）。所以这个模块的每个失败路径都必须有**确定性行为**：

| 情况 | 行为 |
|---|---|
| LLM 输出解析不出 | 重试一次；再失败 → **降级卡**（用原话截断，**绝不编造**） |
| 材料全是碎片 | **不调 LLM**（省成本），直接产降级卡 |
| LLM 抛异常 | 捕获 → 降级卡 + 记 `extraction_path` 标明降级原因 |

**降级卡为什么用"原话截断"而不是模板填空**：
模板填空会生成**看起来像结论**的句子（"用户在 X 情况下采取了 Y"），
但那些词是我拼的，不是材料里有的 —— 那比"原话截断"更糟，
因为它**伪装成了归纳**。原话截断虽然丑，但每个字都真。

## 调用成本（一次调用同时要四样东西）

场景 / 行动 / 结果 / 原理 —— **一次 LLM 调用全要**，不分成两次。
一次调用比两次便宜一半，而且四样东西本来就该从同一段材料里一起读出来。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import config

# ---------------------------------------------------------------- 确定的分隔标记
#
# ⚠️ 用**定制标记**而不是 JSON。
#    理由：JSON 在中文长文本里容易被模型写坏（多一个逗号、少一个引号就全废），
#    而标记法**部分失败也能恢复** —— 某一段缺失只是那一项空着。
#    这符合"部分可用优于整体失败"。
MARK_START = "<<<卡片开始>>>"
MARK_END = "<<<卡片结束>>>"
MARK_FIELDS: dict[str, str] = {
    "scenario": "场景",
    "action": "行动",
    "result": "结果",
    "principle": "原理",
}

# 片段总数上限（防止一个超长片段炸上下文）
MAX_MATERIAL_CHARS = 6000
MAX_CARDS_PER_SEGMENT = 3

SYSTEM_PROMPT = """你在做"经验提炼"：把一段对话材料压缩成可复用的经验卡。

## 输出格式（必须严格遵守）

每张卡按下面的格式输出，不要输出任何别的内容、解释或客套：

<<<卡片开始>>>
场景：<什么情况下发生的事，一两句，写清情境>
行动：<采取了什么做法>
结果：<结果如何>
原理：<这条经验背后的通用道理，4-8 个字，比如"扬长避短""分而治之">
<<<卡片结束>>>

## 硬性要求

1. **场景→行动→结果必须都在材料里有依据**，不要编造。
2. "原理"要**通用**，不要写成具体领域的名词。比如写"扬长避短"而不是"解微分方程"。
   同一个道理在不同领域的说法应该映射到**同一个原理名**。
3. **优先从下面给出的已知原理里选**；实在没有合适的，才自己起一个 4-8 字的新名字。
4. 材料只够 1 张卡就输出 1 张，不要凑数；材料是零散闲话就**输出 0 张**（什么都不输出）。
5. 不要把材料原话照抄进"场景"，要压缩成情境描述。
6. 语言用中文，不要罗列思考过程。
7. **只提炼"关于人"的经验**：场景/行动/结果写的是**用户**（或材料里的当事人）
   遇到什么、做了什么、结果如何。
   **不要提炼助手自己的说话风格、口头禅、自嘲方式、语气、人设**，
   也不要写"助手如何回答"。
   如果材料里唯一能提炼的是"这样的回应有效"，也要写成用户侧：
   "用户对 X 类回应反应好"，而不是"助手应该 X"。"""

# 已知原理清单插在这里（见 `_build_system_prompt`）
#
# ⚠️ **必须把"别名"也给模型看** —— 这是修一个真缺陷（见下）。
#
# 旧版本只塞 `catalog.canonical`（**主名**），于是模型看到的清单是：
#
#     已知原理：
#     - 扬长避短
#     - 分而治之
#     - 先验证再投入
#
# 而 `PrincipleCatalog` 里其实还有一整张**别名表**：
#
#     化整为零 / 拆解 / 各个击破 → 分而治之
#     避实击虚 / 避其锋芒 / 以长击短 → 扬长避短
#
# **模型看不到别名**，于是它遇到"换元化标准形"这种说法时**不知道**那属于
# "分而治之"，就自己发明一个新名字。事后 `resolve()` 拿完整别名表去归一化也救不了
# —— 因为"换元化标准形"本来就不在表里。
#
# 后果正是用户 2026-10-15 指出的「**有的经验貌似是没有哲学上层的**」：
# 同一条道理散成十几个名字，`by_principle` 的等价类全断（**不报错**，只表现为桥接变差）。
#
# 把别名一并给出之后，模型**在起名这一步就能复用**（这是纯自动的，
# 不需要用户看任何东西、也不需要多花一分钱 —— 只是把已有的信息给全）。
#
# 顺带把"拒判"写明确：单域适用的经验**本来就不该有原理**，
# 不写清楚模型会倾向于硬套一条（硬套 = 假归纳，比空着更糟）。
KNOWN_PRINCIPLES_TEMPLATE = """

## 已知原理（**优先从中选** —— 用同样的名字才能和别的领域连起来）

{items}

注意：上面每一项里，`-` 后面是**主名**，括注里是**同一个道理的其它说法**。
材料里的道理只要**意思**能对上某个主名（哪怕用词完全不同），就**直接用那个主名**，
不要因为它字面不一样就另起名字。

如果材料里的道理确实不在上面（比如只是某个领域的具体做法，谈不上通用道理），
**就自己起一个 4-8 字的新名字**；但**不要硬套**上面某一条 —— 套错的代价比新起名字大得多。"""


def _build_system_prompt(catalog=None) -> str:
    """组装系统提示词，把**已知原理清单（含别名）**塞进去。

    为什么要把清单给模型：`by_principle` 靠字符串相等分组。
    模型若每次都自由命名，同一条道理会散成十几个名字 —— **跨域等价类全断**。

    ⚠️ **别名必须一起给**（修的就是这个）：
    只给主名的话，模型看不到"化整为零/拆解/各个击破 都等于 分而治之"，
    于是遇到"换元化标准形"这种说法它会**新起一个名字**，
    而不是归到"分而治之" —— 这正是"有经验无原理"的来源。
    给出别名是**零成本、零交互**的（只是把已有信息给全），
    比"事后让用户逐条确认"好得多（用户不该看见这种东西）。
    """
    if catalog is None:
        try:
            from memory.principles import PrincipleCatalog

            catalog = PrincipleCatalog.load()
        except Exception:      # noqa: BLE001 —— 清单坏了不能让提取整个失败
            catalog = None
    known = list(getattr(catalog, "canonical", []) or [])
    if not known:
        return SYSTEM_PROMPT

    # 把每个主名的别名归到一起（别名表是"别名 → 主名"，这里反过来）
    aliases_by_canonical: dict[str, list[str]] = {name: [] for name in known}
    for alias, canonical in (getattr(catalog, "aliases", {}) or {}).items():
        if alias == canonical:
            continue                      # 主名自己不算别名
        aliases_by_canonical.setdefault(canonical, []).append(alias)

    lines: list[str] = []
    for name in known:
        extra = sorted(aliases_by_canonical.get(name) or [])
        if extra:
            lines.append(f"- {name}（也常说：{'、'.join(extra)}）")
        else:
            lines.append(f"- {name}")

    return SYSTEM_PROMPT + KNOWN_PRINCIPLES_TEMPLATE.format(
        items="\n".join(lines)
    )


@dataclass(slots=True)
class Card:
    """一张经验卡。"""

    scenario: str = ""
    action: str = ""
    result: str = ""
    principle: str = ""
    # 提取路径（规格 C.8 要求）
    extraction_path: str = ""
    # 是否降级产物（LLM 解析失败 → 用原话截断）
    degraded: bool = False
    # 降级原因（排查"为什么这张卡是降级的"）
    degrade_reason: str = ""
    # 来源记录 id
    source_refs: list[str] = field(default_factory=list)
    # L1 现象 id（如果这张卡用了 L1 统计）
    l1_refs: list[str] = field(default_factory=list)
    # 原始 LLM 输出（只在出错时保留，供排查）
    raw: str = ""

    @property
    def is_empty(self) -> bool:
        return not (self.scenario or self.action or self.result)

    def as_summary(self) -> str:
        """拼成**存进浓缩层**的正文。

        为什么用这种三段式而不是一句自然语言：
        `CondensedStore` 存的是纯文本，而检索要给"场景→行动→结果"的**结构**留痕 ——
        这种写法既人能读，也能被后续的降噪/脱钩按段处理。
        """
        parts = []
        if self.scenario:
            parts.append(f"场景：{self.scenario}")
        if self.action:
            parts.append(f"行动：{self.action}")
        if self.result:
            parts.append(f"结果：{self.result}")
        return "｜".join(parts)

    def full_text(self) -> str:
        """加上原理（用于**造向量** —— 原理是跨域连接的关键词，该参与相似度）。"""
        text = self.as_summary()
        if self.principle:
            text = f"{text}｜原理：{self.principle}"
        return text

    def to_meta(self) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        if self.principle:
            meta["principle"] = self.principle
        if self.extraction_path:
            meta["extraction_path"] = self.extraction_path
        if self.degraded:
            meta["degraded"] = True
            meta["degrade_reason"] = self.degrade_reason
        if self.raw:
            meta["raw_llm"] = self.raw[:1500]
        if self.l1_refs:
            meta["l1_refs"] = list(self.l1_refs)
        return meta


# ---------------------------------------------------------------- 解析

_FIELD_PATTERN = re.compile(
    r"^\s*(?P<label>场景|行动|结果|原理)\s*[:：]\s*(?P<value>.*)$"
)


def parse_cards(text: str) -> list[Card]:
    """从 LLM 输出里解析出卡片。**解析不出来的部分被忽略，不抛异常。**

    两种容错：
        · 有分隔标记 → 按标记切块
        · **没有标记** → 退化成"按字段攒"（模型偶尔会忘写标记，
          但字段名一般还是对的）。这样"少了标记"不会导致整批白跑。
    """
    cards: list[Card] = []
    if not text:
        return cards

    # 先按标记切块；没有标记就把全文当一块
    if MARK_START in text:
        blocks = []
        for chunk in text.split(MARK_START)[1:]:
            blocks.append(chunk.split(MARK_END)[0])
    else:
        blocks = [text]

    for block in blocks:
        card = Card(raw=block.strip())
        for line in block.splitlines():
            match = _FIELD_PATTERN.match(line)
            if not match:
                continue
            label = match.group("label")
            value = match.group("value").strip()
            if not value:
                continue
            if label == "场景":
                card.scenario = value
            elif label == "行动":
                card.action = value
            elif label == "结果":
                card.result = value
            elif label == "原理":
                card.principle = value
        if not card.is_empty:
            cards.append(card)
    return cards


# ---------------------------------------------------------------- 提取

def should_call_llm(material_text: str) -> bool:
    """值不值得为这段材料调 LLM。

    判据很粗糙但保守：**太短或太碎的就不调**（省成本、省时间）。
    这么做的依据是设计原则 7 —— LLM 只用在疑点/有价值的地方。
    """
    text = (material_text or "").strip()
    if len(text) < config.EXTRACT_MIN_CHARS:
        return False
    # 只有一两句且极短 → 大概率是寒暄，提不出经验
    sentences = [s for s in re.split(r"[。！？\n]", text) if s.strip()]
    return len(sentences) >= config.EXTRACT_MIN_SENTENCES


def _degraded_card(material: list[dict], reason: str, path: str) -> Card:
    """降级卡：**用原话截断，绝不编造**。

    为什么不用模板填空：模板会生成"用户在 X 情况下采取了 Y"这种**看起来像结论**的句子，
    但那些词是我拼的、材料里没有 —— **比原话截断更糟，因为它伪装成了归纳**。
    """
    text = " ".join(
        str(r.get("content") or "").strip() for r in material if r.get("content")
    ).strip()
    truncated = text[: config.EXTRACT_DEGRADED_CHARS]
    if len(text) > config.EXTRACT_DEGRADED_CHARS:
        truncated += "…"
    return Card(
        scenario=truncated,
        extraction_path=path,
        degraded=True,
        degrade_reason=reason,
        source_refs=[str(r.get("id")) for r in material if r.get("id")],
    )


def extraction_path_for(records: list[dict], *, from_level: str = "L0") -> str:
    """按材料来源算出提取路径（规格 C.8）。

    规则：
        · 只用了日志层记录 → `L0→L2`（**跳层**，没有 L1 统计垫底）
        · 材料里有 L1 现象（`type='phenomenon'`）→ `L0→L1→L2`（逐级，有统计垫底）
        · 材料里有原理文本 → 再加 `+L3`

    **为什么必须如实标**：跳层产物**没有统计垫底，可核对性更差**。
    如果下游（置信度分级、下钻决策）误以为它有 L1 支撑，就会判断错。
    """
    kinds = {str(r.get("type") or "") for r in records}
    parts = [from_level]
    if "phenomenon" in kinds:
        parts.append("L1")
    path = "→".join([*parts, "L2"])
    if "principle" in kinds or any(r.get("principle") for r in records):
        path = path.replace("→L2", "+L3→L2")
    return path


def extract_cards(
    material: list[dict],
    llm_client,
    *,
    from_level: str = "L0",
    cache=None,
    max_cards: int = MAX_CARDS_PER_SEGMENT,
    catalog=None,
    l1_block: str | None = None,
    l1_ids: list[str] | None = None,
) -> tuple[list[Card], dict[str, Any]]:
    """把一段材料提取成经验卡。返回 `(卡片列表, 统计)`。

    ## 永不静默失败

    这个函数**不抛异常**（除非参数错了）。任何失败都转成降级卡 + `degrade_reason`。
    理由：巩固是后台任务，静默失败会让"记忆没长出来"变成一个**查不出的现象**。

    ## 统计里有什么（observability，§7）

        `called_llm`    有没有真调 LLM（false 说明被"太碎"判据拦下了）
        `cache_hit`     有没有命中缓存（省了钱）
        `parsed`        解析出几张卡
        `degraded`      是否降级
        `reason`        降级原因
        `new_principles` 本次新造的原理名（**没命中主清单**，该进待确认）
    """
    if llm_client is None:
        raise ValueError("必须给一个 LLM 客户端（或者显式用降级路径）")

    text = " ".join(
        str(r.get("content") or "").strip() for r in material if r.get("content")
    ).strip()
    path = extraction_path_for(material, from_level=from_level)
    l1_refs = list(l1_ids or [])
    stats: dict[str, Any] = {
        "called_llm": False, "cache_hit": False,
        "parsed": 0, "degraded": False, "reason": "",
        "normalized": [], "new_principles": [],
        "l1_used": bool(l1_block),
    }

    if not material or not text:
        stats["degraded"] = True
        stats["reason"] = "材料为空"
        card = _degraded_card(material, "材料为空", path)
        card.l1_refs = l1_refs
        return [card], stats

    # ① 太碎就不调 LLM（省成本）—— 确定性判据，不靠模型
    if not should_call_llm(text):
        stats["degraded"] = True
        stats["reason"] = f"材料太碎（{len(text)} 字）"
        card = _degraded_card(material, stats["reason"], path)
        card.l1_refs = l1_refs
        return [card], stats

    # ② 原理清单（提示词里给模型看，事后用于归一化）
    if catalog is None:
        try:
            from memory.principles import PrincipleCatalog

            catalog = PrincipleCatalog.load()
        except Exception:      # noqa: BLE001
            catalog = None
    system_prompt = _build_system_prompt(catalog)

    prompt = _build_prompt(material, l1_block=l1_block)
    stats["called_llm"] = True

    output = ""
    last_error = ""
    for attempt in (1, 2):     # 失败重试一次（疑点才重试，不是无限重试）
        try:
            if cache is not None:
                output, hit = cache.cached_call(
                    "extract_card", prompt,
                    lambda: llm_client.complete(prompt, system=system_prompt),
                    model=str(getattr(llm_client, "model", "") or ""),
                    attempt=attempt if attempt == 1 else 0,   # 重试绕开缓存
                )
                stats["cache_hit"] = stats["cache_hit"] or hit
            else:
                output = llm_client.complete(prompt, system=system_prompt)
        except Exception as exc:      # noqa: BLE001 —— LLM 任何异常都转降级
            last_error = f"{type(exc).__name__}: {exc}"
            output = ""
        cards = parse_cards(output or "")
        if cards:
            break
    else:
        cards = []

    if not cards:
        stats["degraded"] = True
        stats["reason"] = last_error or "LLM 输出解析不出卡片"
        card = _degraded_card(material, stats["reason"], path)
        card.l1_refs = l1_refs
        return [card], stats

    # ③ 原理名归一化（**这一步是跨域桥接的正确性所在**）
    for card in cards:
        if not card.principle:
            continue
        if catalog is None:
            continue
        resolved, hit = catalog.resolve(card.principle)
        if not hit:
            stats["new_principles"].append(resolved)
        card.principle = resolved
        stats["normalized"].append(resolved)

    # 补齐元信息 + 截断到上限
    out: list[Card] = []
    for card in cards[: max(1, int(max_cards))]:
        card.extraction_path = path
        card.source_refs = [str(r.get("id")) for r in material if r.get("id")]
        card.l1_refs = l1_refs
        out.append(card)
    stats["parsed"] = len(out)
    return out, stats


def _build_prompt(material: list[dict], l1_block: str | None = None) -> str:
    """把材料拼成提示词。**带上时间**（近因是这套检索的核心信号）。"""
    lines = ["以下是一段按时间排列的对话材料，请提炼经验卡：", ""]
    if l1_block:
        lines += [
            "【L1 现象（确定性统计，不是 LLM 归纳）】",
            l1_block,
            "提炼时优先参考这些统计；不要把单次偶发当成规律。",
            "",
        ]
    used = 0
    for record in material:
        content = str(record.get("content") or "").strip()
        if not content:
            continue
        role = record.get("type") or "记录"
        stamp = str(record.get("timestamp") or "")
        line = f"[{role}] {content}"
        if stamp:
            line = f"[{role} @ {stamp[:16]}] {content}"
        if used + len(line) > MAX_MATERIAL_CHARS:
            lines.append("……（材料过长，后面略去）")
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)
