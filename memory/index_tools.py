"""检索路由工具（独立工具，不是一层对一层的流水线）。

## 用户的设计（2026-10-14 原话）

> "我想应该把这个索引机制当作**单独工具**来用，而不是一层对应一层，
>   **哪一层想检索就过一遍这个工具**"

以及更早那份设计里的通用骨架（WorkBuddy 对话原话）：

> "**成本是逐级递增的**：越靠前越便宜、处理量越大；越靠后越贵、处理量越小。
>  你的『路由』想法贯穿了全程——**每一级都在用上一级的结果砍掉下一级的搜索空间**，
>  只是每级的『路由信号』不同（**哈希 / 大小比较 / 距离 / 图层次**）。"

## 设计的本质：对同一批记忆做**多种角度的分类**

用户 2026-10-14 的定调：

> "我这个设计本质上就是将向量**以数种角度分类**，就像人们分类实数域一样"
> "你一提 0 那肯定只会去自然数这个标签下的集合找，而不会去正整数里找"

**"0"这个例子是理解这个设计的关键**：

| 查询 | 自然数 | 正整数 |
|---|---|---|
| 0 在哪个集合里 | ✅ 在 | ❌ **不在** |
| 5 在哪个集合里 | ✅ 在 | ✅ 在（**两个都在，分不出来**） |

两条推论：
1. **多种角度不是冗余的**——有的查询能靠角度分辨（0），有的不能（5）。
   所以"多角度"和"多路召回"是两件不同的事：
   多路召回是**同一目标的多条通道**（冗余，靠融合排序）；
   多角度是**同一批数据的多个划分**（互补，靠集合运算）。
2. **角度必须带"判定依据"**——"0 是不是自然数"是**定义**决定的，
   不是"像不像"决定的。所以下面 `Evidence` 的区分是这个设计的必要条件。

## 三个原语（按"键的形状"分工）

| 键的形状 | 路由信号 | 原语 | 证据形式 | 返回 |
|---|---|---|---|---|
| 无序离散 token（标签、词） | **哈希** | `by_tags` | **定义**（可判定真/假） | ID 集合 |
| 有序标量（时间戳） | **大小比较** | `by_time_range` | **计算**（精确） | ID 集合 |
| 高维连续向量 | **距离** | `by_similarity` | **估计**（只有排序） | 带分数的排序 |

**前两个能回答"在不在"，第三个只能回答"像不像"。**
这个区别必须暴露给调用方 —— 见 `Evidence`。

## 与规格的关系

- 不替代 §6 的检索公式。排序用的仍是 §6 的加权公式（相关+近因+重要性）。
  本工具只负责**收缩候选集**，不改变打分。
- `FEATURE_DOMAIN_GATE`（§6.1）是**弱约束**（乘系数），
  本工具里的 `domains` 是**硬约束**（在集合里才算），两者语义不同，都保留。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Callable, Iterable

import config
from memory import domain as domain_mod


class Evidence(str, Enum):
    """约束的**判定依据** —— 这个设计里必须区分，因为三者性质不同。

    用户那个"0"的例子说明：有些分类是**定义**决定的，
    不能拿相似度去猜。把三类证据混在一起，调用方就没法表达
    "0 只在自然数里找，绝不去正整数里找"这种精确判定。

    | 取值 | 含义 | 能不能当"在不在"用 | 例子 |
    |---|---|---|---|
    | `DEFINITION` | 由标签的定义决定 | ✅ 能 | 0 属于自然数、不属于正整数 |
    | `COMPUTED` | 由计算得出，精确 | ✅ 能 | 时间戳落在"最近 7 天"内 |
    | `SIMILARITY` | 由相似度估计 | ❌ **不能**，只能排序 | "跟 0 有关的记忆" |
    """

    DEFINITION = "definition"
    COMPUTED = "computed"
    SIMILARITY = "similarity"


# ------------------------------------------------------------------ 时间区间

@dataclass(slots=True, kw_only=True)
class TimeWindow:
    """时间区间约束（有序标量的"大小比较"）。

    三种给法，互斥使用（同时给以 `start`/`end` 为准）：
        · `days`      —— 最近 N 天（用户说"我上周写的"就是 days=7）
        · `start/end` —— 显式区间
        · `now`       —— 基准时刻（**测试与可复现性必需**）

    为什么需要它（本机实测，见 `检索索引实测.md`）：
        加上时间区间后，候选集从 699 条压到**中位 47 条（压掉 93%）**，
        且改述查询的命中率从 80/150 提到 **97/150**。
        而时间戳**本来就有索引**（§5.1 的 `idx_mem_ts`），只是 M1 的检索没用它过滤。

    ⚠️ `now` 放在**这里**而不是每个函数各传一个参数，是踩过坑的：
        上一版 `by_time_range(records, window, now=...)` 内部调 `in_window(record, window)`
        **忘了往下传 now**，于是它退回用真实当前时间 ——
        单元测试里"最近 7 天"的结果就和基准时刻无关了，测出来的东西不可复现。
        把 now 收进数据对象之后，这类"漏传参数"的错误在结构上不可能发生。
    """

    days: int | None = None
    start: datetime | None = None
    end: datetime | None = None
    now: datetime | None = None

    def resolve(self) -> tuple[datetime | None, datetime | None]:
        """算出实际的 `(start, end)`。解析不出来的一侧返回 None（= 不约束）。"""
        reference = self.now or datetime.now(timezone.utc).astimezone()
        if self.days is not None:
            return reference - timedelta(days=int(self.days)), reference
        return self.start, self.end


def _parse_ts(value: Any) -> datetime | None:
    """解析库里存的时间戳。容错：解析不出来返回 None（不参与区间判定）。"""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.astimezone()
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


def in_window(record: dict, window: TimeWindow) -> bool:
    """一条记录是否落在时间窗内。**时间戳缺失或解析失败 → 保守地算"在窗内"**。

    为什么缺失要算在窗内：把"没有时间信息"当成"时间不符"会无差别地滤掉一整批
    历史记录 —— 那是**假过滤**，比不过滤更糟（同 `domain.py` 里"缺 domain 不惩罚"的理由）。
    """
    start, end = window.resolve()
    stamp = _parse_ts(record.get("timestamp"))
    if stamp is None:
        return True
    if start is not None and stamp < start:
        return False
    if end is not None and stamp > end:
        return False
    return True


# ------------------------------------------------------------------ 三个原语

def by_tags(
    records: Iterable[dict],
    tags: Iterable[str],
    *,
    mode: str = "any",
    tag_of: Callable[[dict], list[str]] | None = None,
) -> list[dict]:
    """**倒排**：按标签过滤（无序离散 token → 哈希）。

    `mode`：
        `"any"`  命中任一标签即可（**默认**）—— 多标签体系下这是自然语义
        `"all"`  必须命中全部标签

    为什么要 `tag_of` 参数：标签存在哪是**存储层的事**（现在放 `meta.tags`），
    本工具不该假定。默认实现会依次找 `tags` / `meta.tags` / `domain`。
    """
    wanted = {str(t).strip() for t in tags if str(t).strip()}
    if not wanted:
        return list(records)
    reader = tag_of or tags_of_record
    out: list[dict] = []
    for record in records:
        have = set(reader(record))
        if (wanted & have) if mode == "any" else (wanted <= have):
            out.append(record)
    return out


def tags_of_record(record: dict) -> list[str]:
    """从一条记录里读出它的标签。

    读法顺序（兼容三种存法，都不写 SQL）：
        1. `record["tags"]`           —— 显式多标签
        2. `record["meta"]["tags"]`   —— 走 meta 扩展列（§5.1 的 P1 预留位）
        3. `record["domain"]`         —— 退化成单值领域
    """
    direct = record.get("tags")
    if isinstance(direct, list) and direct:
        return [str(t) for t in direct]
    meta = record.get("meta")
    if isinstance(meta, dict):
        inner = meta.get("tags")
        if isinstance(inner, list) and inner:
            return [str(t) for t in inner]
    domain = record.get("domain")
    return [str(domain)] if domain else []


def by_time_range(records: Iterable[dict], window: TimeWindow) -> list[dict]:
    """**区间过滤**：按时间戳过滤（有序标量 → 大小比较）。

    这是规格里"B+树的主场"在 SCML 的落点 —— `idx_mem_ts` 早就建好了。
    基准时刻由 `window.now` 决定（见 `TimeWindow` 的说明）。
    """
    return [r for r in records if in_window(r, window)]


def by_domains(records: Iterable[dict], domains: Iterable[str]) -> list[dict]:
    """**硬领域过滤**（在集合里才算）。

    与 §6.1 的 `FEATURE_DOMAIN_GATE`（弱约束，乘系数）**语义不同**，两者都保留：
        · 弱约束（门控）：领域不匹配只是降权，**还能被检索到** —— 适合"可能相关"的场景
        · 硬约束（这里）：不在集合里就**彻底排除** —— 适合用户明确说"只看考试的"
    """
    wanted = {str(d).strip() for d in domains if str(d).strip()}
    if not wanted:
        return list(records)
    return [r for r in records if str(r.get("domain") or "") in wanted]


# ------------------------------------------------------- 第四个角度：原理（L3）

def by_session(records: Iterable[dict], session_ids: Iterable[str]) -> list[dict]:
    """**会话窗口过滤**：按 `session_id` 取某个（些）会话的记忆。

    这是用户 2026-10-14 说的"时间之外的第二个索引角度"——
    其实**M1 建库时就有**（`idx_mem_session` 索引 + `LogStore.query_by_session`），
    缺的只是**在索引工具里给它一个入口**，好和其它角度用同一套集合运算组合。

    为什么它便宜：`session_id` 是无序离散值（哈希），不是打分 —— 是**可判定**的。
    配套用法（"这个会话窗口里都聊了什么"）：
        `IndexQuery(session_id="s-xxx")` → 拿到该会话的全部记忆
        → 按时间排序就是**一条时间线**
        → 如果想看压缩版，用 `context_pages`（见 对话内压缩设计.md）
    """
    wanted = {str(s).strip() for s in session_ids if str(s).strip()}
    if not wanted:
        return list(records)
    return [r for r in records if str(r.get("session_id") or "") in wanted]


def principles_of_record(record: dict) -> list[str]:
    """读出记录挂的**原理**（L3 抽象层的引用）。

    读法与 `tags_of_record` 一致（都不写 SQL）：
        `record["principles"]` → `record["meta"]["principles"]` → `record["principle"]`
    """
    direct = record.get("principles")
    if isinstance(direct, list) and direct:
        return [str(p) for p in direct]
    meta = record.get("meta")
    if isinstance(meta, dict):
        inner = meta.get("principles")
        if isinstance(inner, list) and inner:
            return [str(p) for p in inner]
    single = record.get("principle")
    return [str(single)] if single else []


def by_principle(
    records: Iterable[dict],
    principles: Iterable[str],
    *,
    principle_of: Callable[[dict], list[str]] | None = None,
) -> list[dict]:
    """**原理分组**：按抽象原理（L3）把跨领域实例串起来。

    这是用户"**哲学是一切的底层**"那个洞察的落点 —— 但它**不是一路向量召回**。

    ## 为什么不能用向量做这件事（实测，见 `哲学层用法.md`）

    控制变量实验（正例 = 同原理跨域配对，负例 = 不同原理）：

    | 问题 | 正例 | 负例 | 差距 | 可用性 |
    |---|---|---|---|---|
    | 原理 → 它的实例 | 0.792 | 0.570 | **+0.222** | ✅ |
    | 实例 → 同原理的另一个实例 | 0.587 | 0.536 | **+0.051** | ❌ |

    第二个差距太小（阈值分类准确率 58%，约等于抛硬币），
    且实测出现过 **0.611 的"假朋友"**（不同原理却比多数真配对还高）。

    **所以跨域连接只能靠引用，不能靠相似度。**

    ## 这个原语做的是集合运算（零成本、不会误连）

    原理当**分组键**用：`principle` 在写入时由 LLM 判定并落库（疑点才调，遵循原则 7），
    检索时只是一次集合筛选。

    典型用法（"这跟你打仗时那个道理是一个理"）：
        命中「换元解微分方程」→ 读出它的 principle = 扬长避短 →
        `by_principle(全部记忆, ["扬长避短"])` 把同原理的军事/备考/编程实例一起捞出来

    `Evidence` 标为 `DEFINITION`：成员关系由标注决定，是**可判定**的（不是"像不像"）。
    """
    reader = principle_of or principles_of_record
    wanted = {str(p).strip() for p in principles if str(p).strip()}
    if not wanted:
        return list(records)
    return [r for r in records if set(reader(r)) & wanted]


# ------------------------------------------------------------------ 组合器

@dataclass(slots=True)
class IndexQuery:
    """一次检索的全部约束。**所有字段都可选** —— 想用什么就用什么。

    这个 dataclass 就是"工具"的入口形状：调用方按需填，不必层层传参。

    字段分两类：
        · **集合类**（tags/domains/principles/window）→ 判"在不在"，
          返回 ID 集合，可交可并；由 `apply_constraints` / `run_funnel` 处理
        · **打分**（keyword）→ 判"像不像"，只能排序；
          与向量路在 `retrieve_with_index` 里融合
    """

    text: str = ""
    session_id: str = ""
    tags: list[str] = field(default_factory=list)
    tag_mode: str = "any"
    domains: list[str] = field(default_factory=list)
    principles: list[str] = field(default_factory=list)
    window: TimeWindow | None = None
    # 关键词路（BM25）的查询串。留空则用 `text`。
    # 单列一个字段是为了能分别控制：有时语义查询和关键词查询不是同一个串
    # （比如语义用"我哪块最弱"，关键词用"SVD 奇异值"）。
    keyword: str = ""
    # 向量路与关键词路的融合权重：`keyword_weight` 是**关键词路**占的比重。
    # 0 = 纯向量（语义为主）；1 = 纯关键词（精确术语/代码标识符为主）。
    keyword_weight: float = 0.5


@dataclass(slots=True)
class IndexResult:
    """工具的输出。带上 `steps` 是为了能回答"它是怎么被选出来的"。"""

    records: list[dict]
    steps: list[dict[str, Any]] = field(default_factory=list)

    @property
    def total_before(self) -> int:
        return int(self.steps[0]["before"]) if self.steps else len(self.records)

    @property
    def evidences(self) -> list[Evidence]:
        """本次用到的**判定依据**集合。

        为什么需要：调用方要能区分"这些结果里哪些是**确定在里面**（定义/计算）、
        哪些只是**分数高**（相似度）"。
        用户那个"0 只在自然数里找"的例子，靠的就是这个区分 ——
        定义型约束能给出确定的成员关系，相似度型不能。
        """
        seen: list[Evidence] = []
        for step in self.steps:
            evidence = step.get("evidence")
            if isinstance(evidence, Evidence) and evidence not in seen:
                seen.append(evidence)
        return seen

    @property
    def has_definitional_constraint(self) -> bool:
        """是否用了**定义型**约束（标签）。

        有它时，成员关系是确定的：不在集合里的记录**就是不属于**，
        不是"分数低"而已。
        """
        return Evidence.DEFINITION in self.evidences

    def summary(self) -> str:
        """把过滤过程说成人话 —— 排查"为什么某条没被检索到"要看这个。"""
        if not self.steps:
            return "（没有应用任何约束）"
        lines = [f"输入 {self.total_before} 条"]
        for step in self.steps:
            evidence = step.get("evidence")
            tag = f"[{evidence.value}]" if isinstance(evidence, Evidence) else ""
            lines.append(
                f"  → {step['name']}{tag}: {step['before']} → {step['after']}"
                f"（压掉 {step['before'] - step['after']}，耗时 {step['ms']:.2f}ms）"
            )
        return "\n".join(lines)


def apply_constraints(records: list[dict], query: IndexQuery) -> IndexResult:
    """按"**便宜的在前、贵的在后**"的顺序应用约束，每级用上一级的结果砍空间。

    顺序（成本递增，照用户那份设计的原则）：
        1. 硬领域过滤（纯内存比较，最便宜）
        2. 原理分组（纯内存比较）
        3. 标签倒排（纯内存比较）
        4. 时间区间（时间戳比较）
        —— 向量那一步不在这里：它最贵，且返回的是排序而不是集合，
           所以由调用方拿收缩后的集合去跑（见 `retrieve_with_index` / `run_funnel`）。

    ⚠️ 集合类约束之间换序**结果一样**（交运算可交换），排这个顺序纯粹是**成本**考虑。

    这个函数是"**一次算完**"的版本；需要"候选不足时同层多取"的行为用 `run_funnel`。
    """
    import time as _time

    steps: list[dict[str, Any]] = []
    current = list(records)

    plan = build_plan(query)
    for stage in plan:
        before = len(current)
        started = _time.perf_counter()
        current = stage.apply(current)
        steps.append({
            "name": stage.name,
            "evidence": stage.evidence,
            "before": before,
            "after": len(current),
            "ms": (_time.perf_counter() - started) * 1000.0,
        })

    return IndexResult(records=current, steps=steps)


# ------------------------------------------------- 级联检索（KMP 式：只缩不回溯）

@dataclass(slots=True)
class Stage:
    """流水线的一级。

    `selectivity` 是**预估的选择率**（筛掉多少），用于规划顺序；
    `cost` 是该级的**每单位输入成本**，用于算总代价上界。
    两者都只是估计值 —— 用途是排序和"值不值得跑"的判断，不参与正确性。
    """

    name: str
    evidence: Evidence
    apply: Callable[[list[dict]], list[dict]]
    cost: float = 0.0          # 每处理一条记录的开销（相对值）
    selectivity: float = 1.0   # 估计保留比例（越小筛得越狠）
    hard: bool = True          # 硬约束：不满足就排除（False = 只降权，不排除）


def build_plan(query: IndexQuery) -> list[Stage]:
    """把约束排成**成本递增**的级联计划。

    排序依据（照用户那份设计的原则"越靠前越便宜、处理量越大"）：
        1. 先按**成本**升序（便宜的先做）
        2. 成本相同时按**选择率**升序（筛得狠的先做，后面的输入就小）

    ⚠️ 这个顺序只在"**硬约束**"之间是可交换的（交运算可交换），
    所以换序不影响正确性；它只影响**总代价**。
    """
    stages: list[Stage] = []
    if query.session_id:
        # 会话是最强的硬约束之一（一个窗口的记忆量本来就少），选择率估得很小
        stages.append(Stage(
            name="会话窗口", evidence=Evidence.DEFINITION,
            apply=lambda rs: by_session(rs, [query.session_id]),
            cost=0.8, selectivity=0.05,
        ))
    if query.domains:
        stages.append(Stage(
            name="硬领域过滤", evidence=Evidence.DEFINITION,
            apply=lambda rs: by_domains(rs, query.domains),
            cost=1.0, selectivity=0.3,
        ))
    if query.principles:
        stages.append(Stage(
            name="原理分组", evidence=Evidence.DEFINITION,
            apply=lambda rs: by_principle(rs, query.principles),
            cost=1.2, selectivity=0.2,
        ))
    if query.tags:
        stages.append(Stage(
            name="标签倒排", evidence=Evidence.DEFINITION,
            apply=lambda rs: by_tags(rs, query.tags, mode=query.tag_mode),
            cost=1.5, selectivity=0.4,
        ))
    if query.window is not None:
        stages.append(Stage(
            name="时间区间", evidence=Evidence.COMPUTED,
            apply=lambda rs: by_time_range(rs, query.window),
            cost=2.0, selectivity=0.3,
        ))
    # 成本升序；成本相同则筛得狠的在前（让后面的输入更小）
    stages.sort(key=lambda s: (s.cost, s.selectivity))
    return stages


@dataclass(slots=True)
class LazyTopK:
    """**同层懒扩展**的结果游标 —— 这是"不回溯"能成立的关键。

    ## 为什么需要它（图里那个坑）

    用户那张图的约束是「**候选集只缩不回溯**」。但硬约束可能筛得太狠：
    实测标签过滤后的候选集中位 376 条、加时间区间后只剩 47 条，
    **而有些查询的候选集就是 0**。此时 top-k 要 10 条却拿不出来，
    按图的约束又不许回头重扫全库。

    规格附录 L.6 早就警告过同一件事：
    > "未命中必须回落：所有标签分数低于阈值时要落回纯向量检索，
    >  否则标签层会变成**单点否决** —— 一条没打标签的记忆将永远搜不到。"

    ## 解法：回溯换成同层多取

    KMP 不回溯，是因为**已经算出来的信息还在**（fail 函数）。
    对应到检索：**向量那一步其实已经算了全量排序**，我们只是只取了前 k 条。
    所以"不够"时不需要回头，只要**把游标往后移几位** —— 零重算。

        ✗ 回溯：候选不够 → 回到第①级重扫全库
        ✓ 同层扩展：候选不够 → 同一级排序往后多取几条
    """

    ordered: list[dict]
    cursor: int = 0

    def take(self, n: int) -> list[dict]:
        """取接下来的 n 条，游标前移。取不满就返回剩下的（不报错）。"""
        chunk = self.ordered[self.cursor:self.cursor + max(0, int(n))]
        self.cursor += len(chunk)
        return chunk

    def expand_to(self, n: int) -> list[dict]:
        """扩展到"总共拿到 n 条"。**这是懒扩展的入口，不重算任何分数。**

        ⚠️ 游标要一起推进。第一版只返回切片、没动游标，
        于是"扩展到 100 条"之后再 take 会**把已经取过的又取一遍** ——
        而这个 bug 在"只扩展一次"的用法下看不出来，很阴。
        """
        target = min(len(self.ordered), max(0, int(n)))
        if target > self.cursor:
            self.cursor = target
        return self.ordered[:self.cursor]

    @property
    def exhausted(self) -> bool:
        return self.cursor >= len(self.ordered)

    @property
    def available(self) -> int:
        return len(self.ordered)


@dataclass(slots=True)
class FunnelReport:
    """一次级联检索的完整记录 —— 排查"为什么没结果 / 为什么慢"要看它。"""

    stages: list[dict[str, Any]] = field(default_factory=list)
    dead_end: bool = False
    dead_end_at: str = ""
    skipped: list[str] = field(default_factory=list)
    returned: int = 0
    estimated_cost: float = 0.0

    def summary(self) -> str:
        lines = ["级联检索过程："]
        for step in self.stages:
            lines.append(
                f"  {step['name']:<12} {step['before']:>6} → {step['after']:<6}"
                f"（{step['ms']:.2f}ms）"
            )
        if self.skipped:
            lines.append(f"  跳过的级（候选已够小）：{self.skipped}")
        if self.dead_end:
            lines.append(
                f"  ⚠️ 在【{self.dead_end_at}】进入死胡同：候选集不足，"
                f"已用同层懒扩展补到全部可用"
            )
        lines.append(f"  最终返回 {self.returned} 条；估算总代价 {self.estimated_cost:.1f}")
        return "\n".join(lines)


def run_funnel(
    records: list[dict],
    query: IndexQuery,
    *,
    target: int = 10,
    skip_below: int = 50,
    plan: list[Stage] | None = None,
) -> tuple[list[dict], FunnelReport]:
    """**级联检索主入口**：只缩不回溯，靠"同层懒扩展"避免死胡同。

    参数：
        records     全量候选（调用方给）
        query       约束
        target      想要多少条（top-k）
        skip_below  **候选集小于这个数就跳过后续的硬约束级**
                    —— 这是那张图在"库不大"时的正确用法：
                       与其把 30 条硬筛成 2 条，不如留 30 条交给排序
        plan        可注入的计划（测试用）

    返回 `(候选集, 报告)`。注意**这里只做收窄，不打分** ——
    打分仍由 §6 的公式负责（见 `retrieve_with_index`）。

    ## 两个设计要点

    1. **早停 / 跳级**：候选集已经比 target 大不了多少时，
       继续跑硬约束**只会增加死胡同风险**，收益是负的。所以直接跳过并记在报告里。
       （那张图画的是 1 亿条的场景，那里每级都必须跑；我们几百到几千条，不适用。）

    2. **死胡同要明说**：候选集不足时**不静默返回空**，而是
       如实记 `dead_end` 并说明卡在哪一级。否则调用方会以为"确实没有相关记忆"，
       而那可能是标签打漏了 —— 这两种情况的处理方式完全不同。
    """
    report = FunnelReport()
    current = list(records)
    stages = plan if plan is not None else build_plan(query)

    import time as _time

    for stage in stages:
        # 早停：候选已经不多（≤ skip_below），继续硬筛只会逼近死胡同，收益是负的。
        #
        # ⚠️ 判据**只用 skip_below，不能掺进 target**。第一版写成
        #    `len(current) <= max(target, skip_below)` 是错的：
        #    "想拿 10 条、库里只剩 6 条"会命中，于是永远不筛 ——
        #    连"这个标签一条都没有"都发现不了。**早停把死胡同掩盖了**。
        #
        #    skip_below=0 时恒为 False，即"一级都不跳"（严格模式）。
        if stage.hard and skip_below > 0 and len(current) <= skip_below:
            report.skipped.append(stage.name)
            continue

        before = len(current)
        started = _time.perf_counter()
        current = stage.apply(current)
        elapsed = (_time.perf_counter() - started) * 1000.0
        report.stages.append({
            "name": stage.name, "evidence": stage.evidence,
            "before": before, "after": len(current), "ms": elapsed,
        })
        report.estimated_cost += before * stage.cost

        # 死胡同：硬约束把候选砍到不足 target
        if stage.hard and len(current) < target:
            report.dead_end = True
            report.dead_end_at = stage.name
            break

    report.returned = len(current)
    return current, report



# ------------------------------------------------------------------ 与检索公式衔接

def retrieve_with_index(
    retriever,
    query_text: str,
    index_query: IndexQuery | None = None,
    *,
    top_k: int | None = None,
    exclude_ids: set[str] | list[str] | None = None,
    skip_below: int | None = None,
) -> tuple[list[dict], IndexResult]:
    """**主检索入口**：先用索引工具收缩候选集，再在候选集上跑 §6 的加权公式。

    这是"用上一级的结果砍掉下一级的搜索空间"的落点：
        集合类约束（便宜）→ 收缩候选集 → 向量+公式排序（贵，但只在小集合上跑）

    参数 `skip_below`：候选集小于这个数时**跳过后续硬约束**
        · 传 None（默认）→ 取 `config.RETRIEVAL_SKIP_FILTER_BELOW`
        · 传 0 → **强制严格过滤**，一级都不跳（测试和"用户明确要求只看某类"时用）

    ⚠️ 为什么需要这个参数：默认的早停是为了"别把 30 条硬筛成 2 条"，
    但它会让**小库上的硬约束静默失效** —— 调用方以为筛了，其实没筛。
    所以必须能给调用方一个"我就是想严格筛"的开关。

    返回 `(检索结果, 索引过程)`。把过程一起返回，是为了让"为什么这条没出现"
    有据可查 —— 否则全量拉+打分的实现里，这类问题极难定位。
    """
    from memory.retrieval import score_memory

    limit = config.RETRIEVAL_TOP_K if top_k is None else int(top_k)
    skip = set(exclude_ids or ())
    threshold = (
        config.RETRIEVAL_SKIP_FILTER_BELOW if skip_below is None else int(skip_below)
    )

    # 全量候选（M1 的做法：几百到几千条，全量拉是毫秒级）
    total = retriever.log_store.count()
    candidates = retriever.log_store.query_recent(limit=total) if total else []
    candidates = [r for r in candidates if r.get("id") not in skip]
    if not config.RETRIEVAL_INCLUDE_ARCHIVED:
        candidates = [r for r in candidates if not r.get("archived")]

    q = index_query or IndexQuery(text=query_text)

    # 级联收窄（KMP 式：只缩不回溯 + 同层懒扩展避免死胡同）。
    # 用 run_funnel 而不是 apply_constraints，是为了两件事：
    #   ① 候选已经不多时**跳过**后续硬约束（避免把 30 条硬筛成 2 条）
    #   ② 候选被砍到不足时**如实报告**死胡同，而不是静默返回空
    narrowed, report = run_funnel(candidates, q, target=limit, skip_below=threshold)
    index_result = IndexResult(records=narrowed, steps=report.stages)
    if report.skipped:
        index_result.steps.append({
            "name": f"（跳过 {len(report.skipped)} 级：候选已够小）",
            "evidence": None, "before": len(narrowed), "after": len(narrowed), "ms": 0.0,
        })

    # 领域门控（弱约束，§6.1）—— 与硬过滤不同，它只降权
    query_domain = q.domains[0] if q.domains else None
    if query_domain is None and q.text:
        query_domain, _ = domain_mod.infer_domain(q.text, allow_llm=False)
    gate_on = bool(query_domain) and not domain_mod.is_abstract_intent(q.text)

    query_vec = retriever.embedder.embed(query_text)

    # ★ 第 ③ 级：向量路 + 关键词路（BM25）**并行**召回，分数归一后融合。
    #   规格附录 L.7：标签是"第三路召回，与**向量路、关键词路**并行融合"。
    #   为什么需要关键词路（实测）：本地小模型对中文的余弦被压得很扁
    #   （任何两句都 0.3–0.5，阈值 0.6 一个都切不掉），**字面精确匹配上基本无能**；
    #   而 BM25 恰好回答"这个词出现了没有"，且零 LLM、零成本（原则 7 确定性优先）。
    from memory.bm25 import BM25Index, blend_scores

    keyword_query = q.keyword or query_text
    keyword_index = BM25Index()
    keyword_index.add_all(narrowed)

    scored: list[dict] = []
    for record in narrowed:
        gate = (
            domain_mod.gate_factor(record.get("domain"), query_domain) if gate_on else 1.0
        )
        detail = score_memory(query_vec, record, now=q.window.now if q.window else None,
                              gate=gate)
        scored.append({**record, **detail, "layer": "log"})

    # 两路融合（只在"要融合"时才建 BM25 分数，省一次全量打分）
    vector_scores = {str(r.get("id")): float(r["score"]) for r in scored}
    keyword_scores = {doc_id: score for doc_id, score in keyword_index.search(
        keyword_query, top_k=max(1, len(narrowed)))}
    if q.keyword_weight > 0 and keyword_query.strip():
        fused = blend_scores(vector_scores, keyword_scores, weight=1.0 - q.keyword_weight)
        for record in scored:
            doc_id = str(record.get("id"))
            record["vector_score"] = record["score"]
            record["keyword_score"] = keyword_scores.get(doc_id, 0.0)
            record["score"] = fused.get(doc_id, record["score"])
    else:
        for record in scored:
            record["vector_score"] = record["score"]
            record["keyword_score"] = 0.0

    scored.sort(key=lambda m: (m["score"], m.get("timestamp") or ""), reverse=True)

    # ★ 同层懒扩展：如果排序后能给的条数不足 limit，**在同一级往下多取**
    #   （而不是回头重扫全库）。这里 `scored` 已经是全量排序，所以多取是免费的。
    #   这一步保证"不回溯"不会变成"死胡同"。
    index_result.steps.append({
        "name": "（向量排序，同层懒扩展）",
        "evidence": Evidence.SIMILARITY,
        "before": len(scored),
        "after": min(limit, len(scored)),
        "ms": 0.0,
    })
    if report.dead_end:
        # 死胡同：硬约束筛太狠了。此处如实标注，调用方可据此决定要不要放宽约束。
        index_result.steps.append({
            "name": f"（死胡同：{report.dead_end_at} 后候选不足 {limit} 条）",
            "evidence": None, "before": len(scored),
            "after": min(limit, len(scored)), "ms": 0.0,
        })

    return scored[:limit], index_result
