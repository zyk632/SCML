"""排序修法的对照实验：远期相关记忆被近期噪音压下去，怎么修？

## 为什么做这个实验

`决策记录.md` 第 38 节实测到：用户问起 **30 天前**说的事，
强相关的旧记忆（`cos=0.879`）被 15 分钟前的琐事（`cos=0.375`）压到**第 4 名**。

外部讨论（`对话关系图与可接受遗忘_讨论记录_2026-10-17.md`）确认：
**接受遗忘不能替排序错误开脱** —— 用户直接问起旧事时被压制，**是错误，不是遗忘**。

但它**没给具体修法**。这个脚本就是补那一格：**把候选修法放在一起对照测**。

## 怎么做到"不改生产代码"

`memory/retrieval.py` 的 `score_memory()` 已经返回**原始分项**
（`relevance` / `recency` / `importance`）。

所以这里：**拿分项 → 自己按不同公式重排**。
生产代码一行不动。

## 四个方案 + 两个极端对照

    A 基线          0.5·cos + 0.3·rec + 0.2·imp        （现状）
    B 近因下限      rec' = max(rec, 0.1) → 再基线
    C cos 阈值      cos < 0.45 直接排除 → 再基线
    D 两阶段        先按 cos 取前 50% → 再基线
    E 相关度主导    0.7·cos + 0.15·rec + 0.15·imp
    G 纯相关度      只用 cos（极端对照：证明"时间到底该不该算"）

## 六个场景（覆盖外部讨论第 12.4 节列的干扰项）

    S1 远期正事 + 近期噪音      "你还记得…某公司天才少年计划吗"
    S2 模糊指代（无实体）        "你还记得我上次说的那个计划吗"
    S3 同实体但不同事件          问"面试为什么挂了"，库里有"再投一次"
    S4 重要但本轮无关            问天气，库里有"学习目标某学校"
    S5 重复记忆占多个 top-k      同一内容写两遍
    S6 语义相似但含义相反        "决定每天跑步" vs "决定不跑步了"

## 跑法

    python experiments/retrieval_ranking_experiment.py

⚠️ **不花钱**：只用本地嵌入，不调 LLM。
⚠️ **不写生产库**：全部在 `experiments/ranking_experiment_data/`。
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DATA = ROOT / "experiments" / "ranking_experiment_data"
DATA.mkdir(parents=True, exist_ok=True)
import os  # noqa: E402

os.environ["DATA_DIR"] = str(DATA)

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

import config  # noqa: E402

# 固定的"现在"，让实验可复现（不依赖真实时钟）
NOW = datetime(2026, 10, 17, 12, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------- 方案定义

def scheme_a_base(cos: float, rec: float, imp: float) -> float | None:
    """A 基线（现状）：0.5·cos + 0.3·rec + 0.2·imp。"""
    return 0.5 * cos + 0.3 * rec + 0.2 * imp


def scheme_b_recency_floor(cos: float, rec: float, imp: float) -> float | None:
    """B 近因设下限：远期不再被完全放弃（rec 最低算 0.1）。"""
    return 0.5 * cos + 0.3 * max(rec, 0.1) + 0.2 * imp


COS_FLOOR = 0.45


def scheme_c_cos_floor(cos: float, rec: float, imp: float) -> float | None:
    """C 相关度绝对阈值：cos 低于门槛的直接不进候选（返回 None）。"""
    if cos < COS_FLOOR:
        return None
    return 0.5 * cos + 0.3 * rec + 0.2 * imp


def make_scheme_c(floor: float):
    """造一个"指定阈值"的 C（用于阈值扫描）。"""
    def _scheme(cos: float, rec: float, imp: float) -> float | None:
        if cos < floor:
            return None
        return 0.5 * cos + 0.3 * rec + 0.2 * imp
    return _scheme


def scheme_d_two_stage(cos: float, rec: float, imp: float) -> float | None:
    """D 两阶段（简化实现）：**只看 cos 是否过线**，过线后用基线重排。

    ⚠️ 这里的"两阶段"和 C 的差别在**阈值来源**：
    C 用固定 0.45；D 故意用更宽松的 0.35（"只要不是完全不相关就留"），
    然后靠基线公式（含近因）在候选内重排。
    目的是区分"排除噪音"和"候选内重排"各自贡献了多少。
    """
    if cos < 0.35:
        return None
    return 0.5 * cos + 0.3 * rec + 0.2 * imp


def scheme_h_multiplicative(cos: float, rec: float, imp: float) -> float | None:
    """H 乘性近因（远期惩罚 30%）：**近因只在相关度已经够高时才加分**。

        score = cos × (0.7 + 0.3×rec) + 0.1×imp

    ⚠️ 关键性质：**远期惩罚是有界的** ——
    rec=0 时乘数 0.7，rec=1 时乘数 1.0，**最多只损失 30% 的 cos**。
    而加性公式里，近因最多能贡献 0.3 的**绝对分**，对 cos=0.5 的记忆来说那是 60%。
    """
    return cos * (0.7 + 0.3 * rec) + 0.1 * imp


def scheme_h2_mild(cos: float, rec: float, imp: float) -> float | None:
    """H2 更温和的乘性近因（远期惩罚 10%）：cos × (0.9 + 0.1×rec) + 0.1×imp。

    为什么试这个：H 的远期惩罚（30%）在 S2（模糊指代）上输给了噪音 ——
    因为 S2 的正主和噪音 cos 只差 0.059，**30% 的惩罚就吃掉了这点差距**。
    如果惩罚只有 10%，差距就还在。
    """
    return cos * (0.9 + 0.1 * rec) + 0.1 * imp


def scheme_h3_mid(cos: float, rec: float, imp: float) -> float | None:
    """H3 中间档（远期惩罚 15%）：cos × (0.85 + 0.15×rec) + 0.1×imp。"""
    return cos * (0.85 + 0.15 * rec) + 0.1 * imp


def scheme_e_relevance_led(cos: float, rec: float, imp: float) -> float | None:
    """E 相关度主导：0.7·cos + 0.15·rec + 0.15·imp。"""
    return 0.7 * cos + 0.15 * rec + 0.15 * imp


def scheme_g_cos_only(cos: float, rec: float, imp: float) -> float | None:
    """G 纯相关度（极端对照）：证明"时间到底该不该算"。"""
    return cos


@dataclass
class Scheme:
    name: str
    fn: object
    note: str = ""


SCHEMES: list[Scheme] = [
    Scheme("A 基线", scheme_a_base, "0.5/0.3/0.2（现状）"),
    Scheme("B 近因下限", scheme_b_recency_floor, "rec 最低 0.1"),
    Scheme("C cos 阈值", scheme_c_cos_floor, f"cos<{COS_FLOOR} 排除"),
    Scheme("D 两阶段", scheme_d_two_stage, "cos<0.35 排除，候选内基线重排"),
    Scheme("E 相关度主导", scheme_e_relevance_led, "0.7/0.15/0.15"),
    Scheme("H 乘性(罚30%)", scheme_h_multiplicative, "cos×(0.7+0.3rec)+0.1imp"),
    Scheme("H2 乘性(罚10%)", scheme_h2_mild, "cos×(0.9+0.1rec)+0.1imp"),
    Scheme("H3 乘性(罚15%)", scheme_h3_mid, "cos×(0.85+0.15rec)+0.1imp"),
    Scheme("G 纯相关度", scheme_g_cos_only, "只用 cos"),
]


# ---------------------------------------------------------------- 场景定义

@dataclass
class Memory:
    content: str
    days_ago: float
    importance: float = 0.6
    is_target: bool = False        # 这是"正主"（应该被找到的）
    should_not_appear: bool = False  # 这是"重要但本轮无关"（不该出现的）


@dataclass
class Scenario:
    name: str
    query: str
    memories: list[Memory]
    expect: str            # 期望的判定说明
    top_k: int = 5
    notes: list[str] = field(default_factory=list)


def _noise() -> list[Memory]:
    """一组"新近但无关"的噪音（S1/S2/S3/S5/S6 共用）。"""
    return [
        Memory("今天中午吃了红烧肉", 0.10),
        Memory("下午要去看牙医", 0.05),
        Memory("晚上准备背政治", 0.02),
        Memory("刚才楼下有点吵", 0.01),
    ]


SCENARIOS: list[Scenario] = [
    Scenario(
        "S1 远期正事+近期噪音",
        "你还记得我上次和你说我申请某公司天才少年计划了吗",
        [Memory("我打算申请某公司的天才少年计划，正在准备材料", 30, is_target=True)]
        + _noise(),
        "正主进 top1（用户明确问起）",
    ),
    Scenario(
        "S2 模糊指代（无实体）",
        "你还记得我上次说的那个计划吗",
        [Memory("我打算申请某公司的天才少年计划，正在准备材料", 30, is_target=True)]
        + _noise(),
        "正主尽量进 top3（没有实体，只能靠语义）",
    ),
    Scenario(
        "S3 同实体不同事件",
        "某公司那次面试为什么挂了",
        [
            Memory("某公司面试我挂了，因为算法题没做出来", 20, is_target=True),
            Memory("某公司又开了招聘，我打算再投一次", 5),
        ] + _noise(),
        "正主（面试挂了）进 top1，而不是「再投一次」",
    ),
    Scenario(
        "S4 重要但本轮无关",
        "今天天气怎么样",
        [
            Memory("我的学习目标是某学校计算机，这是我最重要的事", 10,
                   importance=0.95, should_not_appear=True),
            Memory("昨天看天气预报说这周有雨", 1),
            Memory("出门记得带伞", 0.5),
        ] + _noise(),
        "⚠️ 学习目标**不该**进 top3（重要 ≠ 本轮该讲）",
    ),
    Scenario(
        "S5 重复记忆占 top-k",
        "我上次说的那个申请计划是什么",
        [
            Memory("我打算申请某公司的天才少年计划，正在准备材料", 30, is_target=True),
            Memory("我打算申请某公司的天才少年计划，正在准备材料", 30),   # 重复行
        ] + _noise(),
        "正主仍在 top1（重复行不该把它挤掉）",
    ),
    Scenario(
        "S6 语义相似但含义相反",
        "我每天跑步那个决定是怎么定的",
        [
            Memory("我决定以后每天跑步，健身先坚持三个月", 15, is_target=True),
            Memory("我想了想决定不跑步了，太累而且伤膝盖", 3),
        ] + _noise(),
        "正主（跑步的决定）进 top1，而不是「决定不跑了」",
    ),
]


# ---------------------------------------------------------------- 执行

def build_store(name: str, memories: list[Memory], embedder, MemoryStream, LogStore):
    """给一个场景建独立库并写入（走生产路径 `MemoryStream.write`，会算嵌入）。"""
    db = DATA / f"{name[:2].strip()}.db"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db) + suffix)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
    store = LogStore(db)
    stream = MemoryStream(log_store=store, embedder=embedder)
    for mem in memories:
        stream.write(
            mem.content, "user_msg", session_id="s1",
            timestamp=(NOW - timedelta(days=mem.days_ago)).isoformat(timespec="milliseconds"),
            importance=mem.importance,
        )
    return store


def rank_all(store, query: str, embedder, score_memory) -> list[dict]:
    """算出**所有候选**的原始分项（不截断）。"""
    from memory.retrieval import Retriever

    retriever = Retriever(log_store=store, embedder=embedder)
    candidates = retriever._candidates(False)
    qvec = embedder.embed(query)
    rows = []
    for rec in candidates:
        parts = score_memory(qvec, rec, now=NOW)
        rows.append({
            "content": rec.get("content") or "",
            "cos": parts["relevance"],
            "rec": parts["recency"],
            "imp": parts["importance"],
        })
    return rows


def apply_scheme(rows: list[dict], scheme: Scheme) -> list[dict]:
    scored = []
    for row in rows:
        value = scheme.fn(row["cos"], row["rec"], row["imp"])
        if value is None:
            continue
        scored.append({**row, "score": value})
    scored.sort(key=lambda r: r["score"], reverse=True)
    return scored


def find_rank(ranked: list[dict], marker: str) -> int:
    """找第一个内容含 `marker` 的排名（1 起）；找不到返回 0。"""
    for index, row in enumerate(ranked, start=1):
        if marker in row["content"]:
            return index
    return 0


def main() -> int:
    from embedding import LocalEmbedder
    from memory.memory_stream import MemoryStream
    from memory.retrieval import score_memory
    from store.log_store import LogStore

    embedder = LocalEmbedder()
    print("=" * 78)
    print("排序修法对照实验（本地嵌入，不调 LLM，零成本）")
    print("=" * 78)
    print(f"固定 NOW = {NOW.isoformat()}")
    print(f"方案数 = {len(SCHEMES)}　场景数 = {len(SCENARIOS)}")
    print()

    # 结果表：{方案名: {场景名: (正主排名, 不该出现的排名)}}
    results: dict[str, dict[str, dict]] = {s.name: {} for s in SCHEMES}
    all_rows: dict[str, list[dict]] = {}      # 供阈值扫描复用
    cos_bounds: dict[str, tuple[float, float]] = {}   # 场景 → (噪音最大, 正主最小)

    for sc in SCENARIOS:
        print("-" * 78)
        print(f"【{sc.name}】{sc.query}")
        print(f"  期望：{sc.expect}")
        store = build_store(sc.name, sc.memories, embedder, MemoryStream, LogStore)
        base_rows = rank_all(store, sc.query, embedder, score_memory)
        all_rows[sc.name] = base_rows

        # 找出本场景的正主 / 不该出现的标记（用内容前 8 字当标记）
        target = next((m for m in sc.memories if m.is_target), None)
        forbid = next((m for m in sc.memories if m.should_not_appear), None)
        t_mark = target.content[:8] if target else ""
        f_mark = forbid.content[:8] if forbid else ""

        # 记下"噪音最高 cos / 正主最低 cos" —— 决定安全阈值区间
        if t_mark:
            t_cos = max((r["cos"] for r in base_rows if t_mark in r["content"]), default=0.0)
            n_cos = max((r["cos"] for r in base_rows if t_mark not in r["content"]), default=0.0)
            cos_bounds[sc.name] = (n_cos, t_cos)

        for scheme in SCHEMES:
            ranked = apply_scheme(base_rows, scheme)
            t_rank = find_rank(ranked, t_mark) if t_mark else 0
            f_rank = find_rank(ranked, f_mark) if f_mark else 0
            results[scheme.name][sc.name] = {
                "target_rank": t_rank,
                "forbid_rank": f_rank,
                "candidates": len(ranked),
            }
            flag = ""
            if t_mark:
                flag = f"正主 rank={t_rank}" + ("  ✅" if t_rank == 1 else
                                                ("  ⚠️" if 1 < t_rank <= 3 else "  ❌"))
            if f_mark:
                flag += f"　不该出现的 rank={f_rank}" + ("  ❌进来了" if 0 < f_rank <= 3 else "  ✅没进来")
            print(f"    {scheme.name:<12} cand={len(ranked):>2}  {flag}")

        # 打印 A 基线的详细排序（供人工看"为什么"）
        ranked_a = apply_scheme(base_rows, SCHEMES[0])
        print("      A 基线排序（前 5）:")
        for i, row in enumerate(ranked_a[:5], start=1):
            tag = " ← 正主" if t_mark and t_mark in row["content"] else ""
            tag += " ← 不该出现" if f_mark and f_mark in row["content"] else ""
            print(f"        {i}. cos={row['cos']:.3f} rec={row['rec']:.3f} "
                  f"imp={row['imp']:.3f}  {row['content'][:26]}{tag}")
        print()

    # ------------------------------------------------------------ 汇总
    print("=" * 78)
    print("汇总：正主排名（越小越好；0 = 没进候选）")
    print("=" * 78)
    header = f"{'方案':<14}" + "".join(f"{sc.name.split()[0]:>8}" for sc in SCENARIOS)
    print(header)
    print("-" * len(header))
    for scheme in SCHEMES:
        line = f"{scheme.name:<14}"
        for sc in SCENARIOS:
            info = results[scheme.name][sc.name]
            target = next((m for m in sc.memories if m.is_target), None)
            if target:
                rank = info["target_rank"]
                line += f"{rank:>8}"
            else:
                line += f"{'—':>8}"
        print(line)

    print()
    print("“不该出现”的场景（S4）：学习目标的排名（0/N/A = 没进候选，越大越好）")
    for scheme in SCHEMES:
        info = results[scheme.name][SCENARIOS[3].name]
        rank = info["forbid_rank"]
        verdict = "✅ 被排除" if rank == 0 else ("✅ 未进 top3" if rank > 3 else "❌ 进了 top3")
        print(f"  {scheme.name:<14} rank={rank:<3} {verdict}")

    # ------------------------------------------------------------ 评分
    print()
    print("=" * 78)
    print("评分（每个「正主进 top1」+1 分；「不该出现进 top3」-1 分）")
    print("=" * 78)
    scores: list[tuple[str, int, str]] = []
    for scheme in SCHEMES:
        score = 0
        detail = []
        for sc in SCENARIOS:
            info = results[scheme.name][sc.name]
            target = next((m for m in sc.memories if m.is_target), None)
            forbid = next((m for m in sc.memories if m.should_not_appear), None)
            if target:
                if info["target_rank"] == 1:
                    score += 1
                    detail.append(f"{sc.name.split()[0]}:✅")
                else:
                    detail.append(f"{sc.name.split()[0]}:{info['target_rank'] or '✗'}")
            if forbid and 0 < info["forbid_rank"] <= 3:
                score -= 1
                detail.append(f"{sc.name.split()[0]}:污染")
        scores.append((scheme.name, score, " ".join(detail)))
    for name, score, detail in sorted(scores, key=lambda x: -x[1]):
        print(f"  {name:<14} {score:>+3} 分　{detail}")

    out = ROOT / "experiments" / "ranking_experiment_result.json"
    out.write_text(json.dumps(
        {"now": NOW.isoformat(), "schemes": [s.name for s in SCHEMES],
         "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")

    # ------------------------------------------------------------ 阈值敏感性
    print()
    print("=" * 78)
    print("★ 阈值敏感性：单一 cos 阈值能不能同时满足所有场景？")
    print("=" * 78)
    print("各场景的『噪音最高 cos』与『正主 cos』—— 安全阈值必须落在两者之间：")
    print()
    print(f"  {'场景':<20}{'噪音最高':>10}{'正主':>10}{'安全区间':>18}")
    low_max = 0.0
    high_min = 1.0
    for name, (noise_max, target_cos) in cos_bounds.items():
        print(f"  {name:<20}{noise_max:>10.3f}{target_cos:>10.3f}"
              f"{f'({noise_max:.3f}, {target_cos:.3f})':>18}")
        low_max = max(low_max, noise_max)
        high_min = min(high_min, target_cos)
    print()
    if high_min > low_max:
        print(f"  → 所有场景的**公共安全区间** = ({low_max:.3f}, {high_min:.3f})"
              f"　宽度只有 {high_min - low_max:.3f}")
    else:
        print(f"  → ⚠️ **没有公共安全区间**（噪音最高 {low_max:.3f} ≥ 正主最低 {high_min:.3f}）")
        print("     结论：**单一全局阈值不够**，必须换方案。")

    print()
    print("  逐个阈值试（正主排名，越小越好；✗ = 被阈值误杀）：")
    floors = [0.30, 0.35, 0.40, 0.42, 0.45, 0.48, 0.50, 0.55, 0.60]
    print(f"  {'阈值':<8}" + "".join(f"{sc.name.split()[0]:>9}" for sc in SCENARIOS))
    for floor in floors:
        line = f"  {floor:<8.2f}"
        ok_count = 0
        total = 0
        for sc in SCENARIOS:
            target = next((m for m in sc.memories if m.is_target), None)
            if not target:
                line += f"{'—':>9}"
                continue
            total += 1
            t_mark = target.content[:8]
            ranked = apply_scheme(all_rows[sc.name], Scheme("scan", make_scheme_c(floor)))
            rank = find_rank(ranked, t_mark)
            if rank == 1:
                ok_count += 1
                line += f"{'✅1':>9}"
            elif rank == 0:
                line += f"{'✗误杀':>9}"
            else:
                line += f"{rank:>9}"
        line += f"   （{ok_count}/{total} 场景 top1）"
        print(line)

    return 0


if __name__ == "__main__":
    sys.exit(main())
