"""原理名归一化：让跨域桥接的分组键**不再靠字符串碰巧相等**。

## 它解决什么问题

`by_principle` 靠**字符串相等**分组。而 LLM 归纳原理名时会漂：

    第一次提取："扬长避短"      第二次提取："避实击虚"
    → 意思一样、字符串不同 → **分不到一组** → 跨域等价类断掉

**而且它不会报错**，只表现为"桥接效果不如预期" —— 这类问题最难发现。

## 设计：从严格到宽松，**不确定就产候选，绝不硬并**

| 顺序 | 判据 | 命中？ |
|---|---|---|
| 1 | 归一化后完全相等 | ✅ |
| 2 | 命中别名表 | ✅ |
| 3 | 归一化后互为子串（"扬长避短原则" ↔ "扬长避短"） | ✅ |
| 4 | 以上都不中 | ❌ → **新候选** |

### ⚠️ 为什么**不做**模糊匹配

两个原理名**长得像不等于意思一样**：

    "先验证再投入"  vs  "先投入再验证"   → 字符串极像，**意思相反**

用语义相似度更糟：原理名都是 4–8 字的抽象词组，实测它们之间的余弦**普遍偏高、
分不开**。所以**宁可多产候选让人看，也不许把两个不同的道理悄悄并成一个** ——
与项目里"假降噪比不降噪更糟"是同一条原则。

## 治理：新名字照常用，但进"待确认"

L3 类的东西**不能自动改写**（否则"防人格不稳定"的锚会跟着漂），
但"归纳出新原理"必须自动（否则永远学不到新道理）。
**分界就是"进不进主清单"**：

    当次分组：用归一化后的名字（新旧都行）—— 不阻断学习
    跨会话桥接：只有主清单里的名字才被认为**已确认**
    新名字：进 `原理清单.md` 的待确认区，人工点头才进主清单

清单从 `原理清单.md` **解析**（不是硬编码在代码里）——
这样人工维护只要改文档，不用改代码。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import config

# 归一化时要剥掉的尾巴（"扬长避短原则" → "扬长避短"）
_TAIL_NOISE = ("原则", "原理", "法则", "之道", "思想")
# 归一化时要剥掉的前缀
_HEAD_NOISE = ("要", "应该", "学会", "懂得")


def normalize(name: str) -> str:
    """把原理名归一化成可比较的形式。

    ⚠️⚠️ **只做文本清洗，不查别名！** 它**不是**分组键。

         normalize("避实击虚") → "避实击虚"    （清洗后还是它自己）
         catalog.resolve("避实击虚") → ("扬长避短", True)   ← **这才是分组键**

    这个区分我踩过**四次**（都是想分组时顺手写了 `normalize`），
    所以在这里和 `resolve` 的 docstring 里都写明。
    分组一律用 `catalog.resolve()`。

    只做**保守**的文本清洗（去空白标点、剥 Markdown 标记、剥前后缀噪声），
    **不做任何语义归一**。保守的理由见模块文档：宁可漏归一，也不许错归一。
    """
    text = (name or "").strip()
    if not text:
        return ""
    # ⚠️ 先剥 Markdown 标记：`原理清单.md` 里主名写成 `**扬长避短**`，
    #    不剥的话解析出来就是 `**扬长避短**`，**永远匹配不上任何东西**。
    text = text.replace("*", "").replace("`", "").replace("_", "")
    # 去掉空白与常见标点
    text = re.sub(r"[\s　]+", "", text)
    text = re.sub(r"[，。、；：,.;:!！?？\"'“”‘’（）()\[\]【】\-—]+", "", text)

    # ⚠️ 前缀/后缀**要反复剥**：`"要学会扬长避短"` 得连剥 `要` 和 `学会`。
    #    第一版只剥一层，于是 `要学会扬长避短` 归一化后是 `学会扬长避短`，匹配不上。
    #    每一层都要求"剥完还剩 ≥2 字"，避免把 `"原则"` 这种名字剥空。
    changed = True
    while changed:
        changed = False
        for head in _HEAD_NOISE:
            if text.startswith(head) and len(text) > len(head) + 1:
                text = text[len(head):]
                changed = True
                break
    changed = True
    while changed:
        changed = False
        for tail in _TAIL_NOISE:
            if text.endswith(tail) and len(text) > len(tail) + 1:
                text = text[: -len(tail)]
                changed = True
                break
    return text


@dataclass(slots=True)
class PrincipleCatalog:
    """原理主清单 + 别名表。从 `原理清单.md` 解析而来。"""

    canonical: list[str] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)   # 归一化别名 → 主名

    @classmethod
    def load(cls, path: str | Path | None = None) -> "PrincipleCatalog":
        """从 Markdown 解析清单。

        **解析失败时返回空清单而不是报错** —— 清单是人工维护的文档，
        格式偶尔写跑偏不该让整个巩固流程崩掉（那就成了单点故障）。
        空清单的效果是"全部产候选"，是安全的退化方向。
        """
        # ⚠️ 必须 `Path(...)` 包一层：调用方可能传字符串（比如测试里的 "不存在.md"），
        #    第一版直接 `file_path.is_file()` 会 `AttributeError: 'str' object has no attribute`。
        file_path = Path(path) if path is not None else Path(config.PRINCIPLE_CATALOG_PATH)
        catalog = cls()
        if not file_path.is_file():
            return catalog
        try:
            text = file_path.read_text(encoding="utf-8")
        except OSError:
            return catalog

        # 只解析"## 二、主清单"到下一个 "## " 之间的表格
        section = _section(text, "主清单")
        for line in section.splitlines():
            stripped = line.strip()
            if not stripped.startswith("|"):
                continue
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if len(cells) < 2:
                continue
            name = cells[0]
            # 跳过表头与分隔行
            if not name or name in {"原理"} or set(name) <= set("-: "):
                continue
            canonical = normalize(name)
            if not canonical:
                continue
            catalog.canonical.append(canonical)
            catalog.aliases[canonical] = canonical
            # 别名列：以顿号/逗号/斜杠分隔
            for alias in re.split(r"[、,，/／]", cells[1]):
                alias_norm = normalize(alias)
                if alias_norm:
                    catalog.aliases[alias_norm] = canonical
        return catalog

    def match(self, name: str) -> str | None:
        """归一化后匹配主清单。命中返回**主名**，不命中返回 `None`。"""
        key = normalize(name)
        if not key:
            return None
        if key in self.aliases:
            return self.aliases[key]
        # 互为子串（保守：要求短的那个至少 2 字，避免"法""道"这类单字乱匹配）
        for known, canonical in self.aliases.items():
            if len(known) < 2 or len(key) < 2:
                continue
            if known in key or key in known:
                return canonical
        return None

    def resolve(self, name: str) -> tuple[str, bool]:
        """**分组键的正确入口**。返回 `(规范名, 是否命中主清单)`。

        ⚠️ 要按原理分组时**用这个，不要用 `normalize`** ——
        `normalize` 只清洗文本、不查别名，会把"避实击虚"留在原地，
        于是它和"扬长避短"分到两组，跨域等价类就断了。

        **不命中时返回清洗后的原名，而不是 None** —— 这样当次分组照常工作，
        **不阻断学习**。调用方用第二个返回值决定"要不要记进待确认"。
        """
        matched = self.match(name)
        if matched:
            return matched, True
        return normalize(name), False


def _section(text: str, title_keyword: str) -> str:
    """取 `## ... <title_keyword> ...` 这一节的内容（到下一个 `## ` 为止）。"""
    lines = text.splitlines()
    collecting = False
    out: list[str] = []
    for line in lines:
        if line.startswith("## "):
            if collecting:
                break
            collecting = title_keyword in line
            continue
        if collecting:
            out.append(line)
    return "\n".join(out)


# ------------------------------------------------------------------ 候选管理

@dataclass(slots=True)
class CandidateRecord:
    """一个待确认的原理候选。"""

    name: str
    count: int = 0
    examples: list[str] = field(default_factory=list)


def collect_candidates(
    proposals: list[str], catalog: PrincipleCatalog | None = None
) -> dict[str, CandidateRecord]:
    """把"没命中主清单"的原理名汇总成候选（按出现次数排序）。

    为什么会重复出现：同一个新道理会在多段材料里被反复归纳出来，
    **出现次数本身就是"它是不是一个真道理"的信号** —— 只出现一次的可能是一次性说法，
    出现十次的值得优先确认。
    """
    catalog = catalog or PrincipleCatalog.load()
    out: dict[str, CandidateRecord] = {}
    for raw in proposals:
        key, hit = catalog.resolve(raw)
        if hit or not key:
            continue
        record = out.setdefault(key, CandidateRecord(name=key))
        record.count += 1
        if raw not in record.examples and len(record.examples) < 5:
            record.examples.append(raw)
    return dict(sorted(out.items(), key=lambda kv: (-kv[1].count, kv[0])))


def render_candidate_section(candidates: dict[str, CandidateRecord]) -> str:
    """把候选渲染成可贴进 `原理清单.md` 的 Markdown（供人工确认）。"""
    if not candidates:
        return "_（暂无候选）_"
    lines = ["| 候选原理 | 出现次数 | 原始写法 |", "|---|---|---|"]
    for record in candidates.values():
        raws = "、".join(record.examples)
        lines.append(f"| **{record.name}** | {record.count} | {raws} |")
    return "\n".join(lines)
