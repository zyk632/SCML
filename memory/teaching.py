"""原理举例注入（用户 2026-10-14 提的"教 AI 怎么用哲学"）。

## 用户的原始要求

> "我让经验能找到哲学，是为了**告诉 AI 怎么用哲学**。提示词注入时可以这样：
>  **先加哲学，然后举一个下辖的经验/现象**，然后 AI 后续对话应该就可以自己学着用了。
>  不过这个哲学语句举例注入应该是**对话前期的提示词，后续则不再加入**，
>  因为会额外占用上下文。"
>
> "我这个项目设计初期应该还有**思维迁移**什么的 —— 我这样哲学举例注入应该就算思维迁移了。"

## 规格里的对应（已核实，不是我的推断）

附录 F.3「迁移学习思想（用户提议）」：

| 迁移范式 | SCML 对应 | 规格的含金量评估 |
|---|---|---|
| 预训练-微调 | **启动注入通用/领域知识浓缩版** | 低（工程细节） |
| 域适应 | 浓缩层跨场景迁移 | 中高（机制洞察） |

**用户这条落在第一档**（启动注入）。

### ⚠️ 但它比规格里写的那一档更有内容

规格设想的是**注入事实**（"这是你的通用知识"）。用户说的是**注入教它怎么用** ——
把 L3 原理和它下辖的 L2 实例**配对展示**，让模型从例子里学会"这条原理长什么样"。

**差别是实质性的**：
- 只列原理 → 模型知道有条原则叫"扬长避短"，但**不知道什么场合该想起来用它**
- 原理 + 例子 → 模型看到"军事上避开强敌 / 数学上换元化标准形"是**同一个道理**，
  于是能在新场合自己认出来

**这正是"思维迁移"的机制**：把去情境化的原理和情境化的实例一起给，
让模型自己完成"新情境 → 旧原理"的映射。

## ⚠️ 一条隐私红线（规格 §8.2）

`FEATURE_TRANSFER`（迁移注入）属于 **AI_FORBIDDEN** 列 ——
"**用户独占**（AI 不可擅自开）；隐私：记忆混入'别人的经验'"。

**但本模块注的是"用户自己的"原理与实例**，不混入别人的经验 ——
所以它**不是** `FEATURE_TRANSFER`，不触那条红线。
（区分点：**材料来源是自己还是别人**。）

## 一条实现约束：这是"教学"，不是"检索"

```
前期几轮：注入「原理 + 下辖实例」—— 教它怎么用
之后：    不再注入，改由**正常检索**按需带回
```

**为什么不能一直注入**：用户明确说"会额外占用上下文"。
而且一直注入会让模型**依赖提示词里的例子**，而不是从检索里自己找 ——
那就退化成了"每次都得重新教"，违背"厚积薄发"（原则 5）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import config


@dataclass(slots=True)
class PrincipleLesson:
    """一条原理 + 它的下辖实例（配对展示用）。"""

    principle: str
    # 下辖实例（来自 L2 浓缩层），每条是一句"场景→行动→结果"
    examples: list[str] = field(default_factory=list)
    # 这些实例来自哪些领域（用来展示"跨域"这个要点）
    domains: list[str] = field(default_factory=list)

    def render(self) -> str:
        """渲染成给模型看的一段。

        格式上刻意把**多个领域的例子**放在一起 ——
        "同一原理在不同领域长什么样"正是模型要学会的东西。
        """
        lines = [f"・原理「{self.principle}」"]
        if self.examples:
            for example in self.examples:
                lines.append(f"    - 例：{example}")
        else:
            lines.append("    （还没有下辖的具体经验）")
        return "\n".join(lines)


def build_lessons(
    condensed_store,
    *,
    limit_principles: int | None = None,
    examples_per_principle: int | None = None,
    catalog=None,
) -> list[PrincipleLesson]:
    """从浓缩层挑出「原理 + 下辖实例」的配对。

    ## 取舍规则（都有理由）

    1. **原理清单从哪里来**：从 `原理清单.md` 解析（人工冻结的那几条）。
       **不自动从浓缩层归纳原理** —— 那会让"教什么"随数据漂移，锚就没了。
    2. **每条原理带几个例子**：`EXAMPLES_PER_PRINCIPLE`（默认 2）。
       带太多会撑爆上下文；带 1 个体现不出"跨域"，带 2 个刚好能对比出不同领域。
    3. **例子怎么选**：优先**领域更多样**的（同领域的两条例子说明不了"跨域"），
       其次按重要性和 `observations` 排。
    4. **只有原理、没有例子**也照常渲染 —— 让模型至少知道有这条原理
       （"还没有下辖经验"也是有用的信息）。
    """
    from memory.principles import PrincipleCatalog

    catalog = catalog or PrincipleCatalog.load()
    if not catalog.canonical:
        return []

    max_principles = (
        config.TEACHING_MAX_PRINCIPLES if limit_principles is None
        else int(limit_principles)
    )
    per_principle = (
        config.TEACHING_EXAMPLES_PER_PRINCIPLE if examples_per_principle is None
        else int(examples_per_principle)
    )

    # 一次取全部记录，在内存里按**规范原理名**分组。
    #
    # ⚠️ 两个坑，都踩过：
    #    ① 不能直接 `list_by_principle(principle)` —— 那个方法走 SQL 的
    #       `WHERE principle = ?`（**字符串相等**），会漏掉别名和带噪声的写法。
    #    ② 分组必须用 `catalog.resolve()`，**不是 `normalize()`** ——
    #       `normalize` 只清洗文本、不查别名，于是"避实击虚"会自己成一组，
    #       "扬长避短"的跨域例子就漏掉了（这个错我犯过四次，见 principles.py 的说明）。
    records = condensed_store.list_all(include_rejected=False)
    grouped: dict[str, list[dict]] = {}
    for record in records:
        raw = record.get("principle")
        if not raw:
            continue
        key, _hit = catalog.resolve(str(raw))
        if not key:
            continue
        grouped.setdefault(key, []).append(record)

    lessons: list[PrincipleLesson] = []
    for name in catalog.canonical[: max(1, max_principles)]:
        bucket = grouped.get(name, [])
        bucket.sort(key=_example_rank, reverse=True)
        chosen = _pick_diverse(bucket, per_principle)
        lessons.append(PrincipleLesson(
            principle=name,
            examples=[_render_example(r) for r in chosen],
            domains=[str(r.get("domain") or "未知") for r in chosen],
        ))
    return lessons


def _example_rank(record: dict) -> tuple:
    """例子的排序键（降序取前面几个）。

    排序依据：`observations`（被观察到几次 → 更可信）> `importance` > 时间。
    """
    return (
        int(record.get("observations") or 0),
        float(record.get("importance") or 0.0),
        str(record.get("created_at") or ""),
    )


def _candidates_for(records: list[dict], domain: str) -> list[dict]:
    return [r for r in records if str(r.get("domain") or "未知") == domain]


def _pick_diverse(bucket: list[dict], count: int) -> list[dict]:
    """挑例子时**先把领域铺开**，再用剩余名额补。

    ## ⚠️ 第一版这里搞错了顺序

    第一版是「先按重要性全排序 → 再从头去重领域」，结果是：
    一条领域 A 的例子重要性 0.7、两条领域 B 的 0.9/0.8，
    排序后 B、B、A 排在前，去重时 A 早被截掉了 —— **跨域这个教学目的完全没达到**。

    正确顺序：**先每个领域挑一条最好的（把领域铺开），再用剩余名额按质量补**。
    理由：一条原理的价值就在于"它在不同领域都成立"，
    所以"领域多样"必须**优先于**"单条质量高"。
    """
    if count <= 0:
        return []

    # 按领域分组（组内已按 _example_rank 降序）
    by_domain: dict[str, list[dict]] = {}
    for record in bucket:
        domain = str(record.get("domain") or "未知")
        by_domain.setdefault(domain, []).append(record)

    # 第一轮：每个领域取质量最好的那一条 —— 保证领域铺开
    chosen: list[dict] = []
    for domain in sorted(by_domain):        # 排序保证可复现
        if len(chosen) >= count:
            break
        chosen.append(by_domain[domain][0])

    # 第二轮：还有名额就按质量补（此时领域已铺开，补同领域的不影响跨域性）
    if len(chosen) < count:
        rest = [r for r in bucket if r not in chosen]
        chosen.extend(rest[: count - len(chosen)])

    return chosen[:count]


def _render_example(record: dict) -> str:
    """把一条浓缩记录渲染成一句例子。带上领域标注（跨域是重点）。"""
    summary = str(record.get("summary") or record.get("content") or "").strip()
    summary = summary.replace("\n", " ")
    if len(summary) > config.TEACHING_EXAMPLE_MAX_CHARS:
        summary = summary[: config.TEACHING_EXAMPLE_MAX_CHARS] + "…"
    domain = record.get("domain")
    return f"[{domain}] {summary}" if domain else summary


def render_teaching_block(lessons: list[PrincipleLesson]) -> str:
    """把配对渲染成可注入提示词的一段。**空的时候返回空串**（别塞空标题）。"""
    if not lessons:
        return ""
    lines = [
        "【怎么用这些原理】",
        "下面每条原理都配了它在**不同领域**的具体例子。"
        "请注意例子的多样性 —— 同一条原理在不同领域长得很不一样，"
        "但底层是同一个道理。请在后续对话里**自己按这个方式**判断该用哪条。",
        "",
    ]
    lines.extend(lesson.render() for lesson in lessons)
    return "\n".join(lines)


def should_teach_turn(turn_index: int) -> bool:
    """这一轮该不该注入教材。

    用户原话："**对话前期的提示词，后续则不再加入**，因为会额外占用上下文。"

    `turn_index` 从 1 开始（第 1 轮就是开场）。0 或负数表示"还没开始" → 不教。

    ⚠️ 为什么用轮次而不是"每轮都教"或"只在第一轮教"：
        · 只在第一轮教 → 模型可能没看仔细就过去了，学过等于没学
        · 每轮都教 → 用户明确反对（占上下文），而且会让模型**依赖提示词**，
          不从检索里自己找 —— 那就退化成"每次都得重新教"，违背原则 5（厚积薄发）
        · 前期 N 轮 → 够它看到几个例子形成印象，然后交还给正常检索
    """
    return 1 <= int(turn_index) <= int(config.TEACHING_TURNS)
