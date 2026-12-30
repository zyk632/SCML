"""领域判定（domain）。

规格依据：ARCHITECTURE §6.1 增强加权 —— 领域门控 `FEATURE_DOMAIN_GATE`：
    "`domain ≠ query_domain` 的记录 × w_gate（默认 = 开关强度 0.6）；
     检测到抽象/类比意图 → 门控放宽至 1.0"

它解决什么问题（本机实测，见 `检索降噪实测.md` 第四、五节）：
    无效检索的主因是"库里装着跨领域的东西"。实测 study 查询的 top5 里
    有 9% 是跨域记录；加上门控（w_gate ≤ 0.8）后降到 **0%**，且同域 top1 一条不塌。

⚠️ 两个实现上的硬约束：

1. **词表不硬编码在代码里**，放在 config 的 `DOMAIN_SEED_VOCAB`。
   理由：规格没有给 domain 的取值清单（只举例 `math/programming/novel/personal...`），
   这是**数据**不是**机制**，应该可换。

2. **遵循设计原则 7「确定性优先」**：先用规则通道（快、确定、免费），
   只在**判不出来**或**多类同时命中**时才升级到 LLM。
   实测教训（`检索降噪实测.md` 第二节）：多类命中的样本**本质上是模糊的**，
   硬判成某一类会出错 —— 所以这种情况要交给 LLM，判不出就归 `other`。

3. **缺 domain 不惩罚**。没有 domain 的记录门控系数取 1.0。
   理由：M1 及更早写入的记录没有 domain 字段；把"信息缺失"当成"领域不匹配"
   会无差别地压制一整批历史记录 —— 那是**假降噪**，比不降噪更糟。
"""

from __future__ import annotations

from typing import Any

import config

# 判不出来时的兜底领域
OTHER_DOMAIN = "other"


def _vocab() -> dict[str, list[str]]:
    """取当前生效的领域种子词表。

    每次调用都从 config 读，这样运行期改了立刻生效（便于调参和测试）。
    """
    raw = getattr(config, "DOMAIN_SEED_VOCAB", None) or {}
    return {str(k): [str(w) for w in v] for k, v in raw.items()}


def match_domains(text: str) -> list[str]:
    """返回这段文本**命中的全部**领域（按命中次数降序）。

    不做"选一个"的判断 —— 命中多个是**真实存在的模糊情况**，
    上层要根据它决定"能不能确定"。这是实测得来的教训：
    硬选一个会让跨类样本被错分，而错分在领域门控上是**硬伤害**。
    """
    if not text:
        return []
    scored: list[tuple[int, str]] = []
    for domain, words in _vocab().items():
        hits = sum(text.count(word) for word in words if word)
        if hits > 0:
            scored.append((hits, domain))
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return [domain for _, domain in scored]


def infer_domain(
    text: str,
    llm_client=None,
    *,
    allow_llm: bool | None = None,
) -> tuple[str, str]:
    """判定一段文本的领域。返回 `(domain, 判定依据)`。

    判定依据取值（便于排查"为什么判成这个"）：
        `"rule_unique"`  规则唯一命中 —— 最可信，且零成本
        `"llm"`          规则不确定，LLM 判的
        `"other_no_match"`  规则一个都没命中
        `"other_ambiguous"` 规则命中多个，且不允许/无法用 LLM
        `"other_llm_failed"` LLM 判不出来或报错

    为什么返回 `(值, 依据)` 而不是只返回值：领域判定会直接影响检索排序，
    出问题时必须能看出"是判错了还是规则本身不对"。
    """
    matches = match_domains(text)
    if len(matches) == 1:
        return matches[0], "rule_unique"

    use_llm = config.DOMAIN_LLM_ON if allow_llm is None else allow_llm
    ambiguous = len(matches) > 1

    if not use_llm or llm_client is None:
        return OTHER_DOMAIN, "other_ambiguous" if ambiguous else "other_no_match"

    # 只有疑点样本才调 LLM（设计原则 7：LLM 只处理疑点）
    try:
        label = _ask_llm(text, matches, llm_client)
    except Exception:  # noqa: BLE001 —— 判定失败不能影响写入
        return OTHER_DOMAIN, "other_llm_failed"

    if label:
        return label, "llm"
    return OTHER_DOMAIN, "other_llm_failed"


def _ask_llm(text: str, candidates: list[str], llm_client) -> str:
    """问 LLM 该归哪一类。返回合法标签，或空串表示判不出。"""
    known = sorted(_vocab())
    allowed = known + [OTHER_DOMAIN]
    options = "、".join(allowed)
    if candidates:
        hint = f"（规则初步命中：{'、'.join(candidates)}，但存在歧义）"
    else:
        hint = ""
    prompt = (
        f"把下面这句话归到一个类别里{hint}。\n"
        f"只能从这些类别里选一个：{options}\n"
        f"判不准就回答 {OTHER_DOMAIN}。\n"
        f"只回答类别名，不要解释。\n\n"
        f"句子：{text[:500]}"
    )
    answer = (llm_client.complete(prompt) or "").strip()
    # 从回答里挑出第一个合法标签（模型偶尔会多说几个字）
    for label in allowed:
        if label in answer:
            return label
    return ""


def gate_factor(record_domain: str | None, query_domain: str | None) -> float:
    """算出这条记录该乘的门控系数。

    规则（规格 §6.1 + 一条实测补的约定）：

    | 情况 | 系数 | 理由 |
    |---|---|---|
    | 任一侧没 domain | **1.0** | 信息缺失 ≠ 领域不匹配。见模块 docstring 第 3 条 |
    | 相同 | **1.0** | 不降权 |
    | 不同 | **FEATURE_DOMAIN_GATE**（默认 0.6） | 规格 |

    门控强度直接取 `FEATURE_DOMAIN_GATE` 的当前值 —— 规格写的就是
    "w_gate（默认 = 开关强度 0.6）"，所以**关掉开关（设 1.0）就等价于关闭门控**，
    不需要额外的开关位。
    """
    if not record_domain or not query_domain:
        return 1.0
    if record_domain == query_domain:
        return 1.0
    strength = float(config.FEATURE_DOMAIN_GATE)
    # 夹到 [0, 1]：弱开关是可调的，写错（比如 2.0）不该放大分数
    return min(1.0, max(0.0, strength))


def is_abstract_intent(text: str) -> bool:
    """检测"抽象/类比意图"——规格要求这类意图把门控放宽到 1.0。

    规格原文（§6.1）：
        "检测到抽象/类比意图（提示词含『类比/本质/换个角度』等信号或 LLM 判定）
         → 门控放宽至 1.0"

    为什么需要：用户问"某门课和线性代数有什么共同的本质"时，
    **跨领域的记录正是他想要的**。门控此时会误伤，所以必须放宽。

    这里只做规则通道（关键词）。理由：这是**放宽**而不是**收紧**，
    规则漏判的后果只是"少放宽一次"（退化成正常门控），不是错误结果。
    所以不值得为它付一次 LLM 调用。
    """
    if not text:
        return False
    return any(word in text for word in config.ABSTRACT_INTENT_WORDS)


def current_vocab_summary() -> dict[str, int]:
    """当前词表的规模概览（排查用：看词表是不是空了、太散）。"""
    return {domain: len(words) for domain, words in _vocab().items()}


def explain(text: str) -> str:
    """把判定过程说成人话，用于排查"它为什么被降权了"。"""
    matches = match_domains(text)
    domain, source = infer_domain(text, allow_llm=False)
    lines = [
        f"文本      {text[:60]}",
        f"命中领域  {matches if matches else '（无）'}",
        f"判定结果  {domain}（依据 {source}）",
        f"抽象意图  {is_abstract_intent(text)}",
    ]
    return "\n".join(lines)


def label_records(records: list[dict], llm_client=None) -> list[dict[str, Any]]:
    """给一批记录补 domain（导入器和批量处理用）。返回 `[{id, domain, source}]`。

    不改动传入的记录 —— 打标签和写库分开，调用方自己决定何时落盘。
    """
    out: list[dict[str, Any]] = []
    for row in records:
        domain, source = infer_domain(row.get("content") or "", llm_client)
        out.append({"id": row.get("id"), "domain": domain, "source": source})
    return out
