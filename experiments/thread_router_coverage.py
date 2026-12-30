"""规则版话题判断的覆盖率统计：**余弦到底还剩多少活要干？**

对应 `决策记录.md` 第 43 节的建议：
> 写一个规则判断器（纯字符串/词表，不调模型）→ 拿 20~30 条"重启后第一句"测
> → 统计三类占比：规则能判 / 需要余弦 / 该澄清。判读：规则覆盖 70%+ 就说明余弦只是兜底。

## ⚠️ 这个实验的一个诚实局限

**实体表是手工给的**（`THREADS`），不是自动抽出来的。
所以测出来的覆盖率**偏高** —— 真实环境里"实体抽取"本身会漏。

**它回答的是："如果实体都在，规则够不够用"**，
不回答"实体抽取能不能做对"。后者是另一个问题。

## 跑法

    python experiments/thread_router_coverage.py
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

from memory.thread_router import (  # noqa: E402
    ACTION_CLARIFY, ACTION_NEW, ACTION_REUSE, Thread, route,
)

ACTIVE = "ACTIVE"       # 测试语料里的占位符：表示"归当前主线"
ACTIVE_ID = "t_yushu"   # 实际的主线 id（假设用户正在聊某公司）

THREADS = [
    Thread("t_yushu", "某公司申请", frozenset({"某公司", "天才少年", "申请计划"})),
    Thread("t_kaoyan", "考试", frozenset({"考试", "某学校", "线代", "数学"})),
    Thread("t_interview", "面试", frozenset({"面试", "面试官"})),
]


@dataclass
class Case:
    text: str
    expect_action: str
    expect_thread: str | None
    note: str = ""


CASES: list[Case] = [
    # ---- A 类：过去指代 + 实体 → 应该能直接定位
    Case("你还记得我上次说的某公司申请计划吗", ACTION_REUSE, "t_yushu", "①+②"),
    Case("之前聊考试那个，我又想了想", ACTION_REUSE, "t_kaoyan", "①+②"),
    Case("我上次跟你说的面试", ACTION_REUSE, "t_interview", "①+②"),
    Case("接着上次的某公司的事说", ACTION_REUSE, "t_yushu", "①+②"),

    # ---- B 类：过去指代但没实体 → 只能问
    Case("你还记得我上次说的那个计划吗", ACTION_CLARIFY, None, "①无②"),
    Case("上次那个事怎么样了", ACTION_CLARIFY, None, "①无②"),

    # ---- B2 类：紧接当前（"刚才/继续"）→ 归当前主线，不该问
    Case("继续刚才说的", ACTION_REUSE, ACTIVE, "⓪"),
    Case("接着说那个先验", ACTION_REUSE, ACTIVE, "⓪"),

    # ---- C 类：只有实体 → 直接定位
    Case("某公司那边有消息了", ACTION_REUSE, "t_yushu", "②"),
    Case("考试的事我想再问问", ACTION_REUSE, "t_kaoyan", "②"),

    # ---- D 类：转折词 → 新话题
    Case("对了，还有个事", ACTION_NEW, None, "③"),
    Case("另外问一下", ACTION_NEW, None, "③"),
    Case("顺便问，明天天气怎么样", ACTION_NEW, None, "③"),

    # ---- E 类：粘连 → 延续当前
    Case("对，就是这样", ACTION_REUSE, ACTIVE, "④"),
    Case("不是，我的意思是", ACTION_REUSE, ACTIVE, "④"),
    Case("那你说该怎么办", ACTION_REUSE, ACTIVE, "④"),
    Case("所以我应该先做哪个", ACTION_REUSE, ACTIVE, "④"),

    # ---- F 类：什么都没 → 新话题（不打扰用户）
    Case("今天食堂有什么菜", ACTION_NEW, None, "⑤默认"),
    Case("明天会下雨吗", ACTION_NEW, None, "⑤默认"),
    Case("帮我查一下 asyncio 怎么用", ACTION_NEW, None, "⑤默认"),

    # ---- G 类：陷阱
    Case("对了，上次那个某公司的事", ACTION_REUSE, "t_yushu", "③+①+② → 应归某公司"),
    Case("我对这个不太懂", ACTION_NEW, None, "陷阱：'对'在中间，不该判粘连"),
    Case("顺便问一下，考试线代怎么复习", ACTION_REUSE, "t_kaoyan", "③+② → 实体优先于转折"),
    Case("那不是重点", ACTION_REUSE, ACTIVE, "陷阱：'那'开头 → 承接"),
    Case("还有，我想说", ACTION_REUSE, ACTIVE, "④：'还有'开头"),
    Case("今天不太舒服", ACTION_NEW, None, "纯生活，无信号"),
]

# ★★ 泛化测试：**词表里没直接收过的说法**
#
# 上面 26 条是我照着词表设计的（自己出题自己答），100% 不能当真。
# 这一组故意用**词表外的变体**，看规则的真实边界：
#   · 靠**实体**能救回来的 → 说明实体比词表更稳
#   · 靠不了实体的 → 就是词表覆盖不足的证据
GENERALIZATION_CASES: list[Case] = [
    Case("上回说到哪了", ACTION_CLARIFY, None, "词表外（'说到哪'），且无实体"),
    Case("我们聊过的那个某公司", ACTION_REUSE, "t_yushu", "词表外（'聊过'）+ 实体 → 应靠实体救回"),
    Case("再讲一遍某公司那个", ACTION_REUSE, "t_yushu", "词表外（'再讲一遍'）+ 实体 → 应靠实体救回"),
    Case("某公司你还记得吧", ACTION_REUSE, "t_yushu", "语序变了，实体+指代"),
    Case("想问问申请计划", ACTION_REUSE, "t_yushu", "只有实体'申请计划'"),
    Case("我还是想考某学校", ACTION_REUSE, "t_kaoyan", "只有实体'某学校'"),
    Case("说正事，面试怎么样了", ACTION_REUSE, "t_interview", "词表外（'说正事'）+ 实体'面试'"),
    Case("换话题，明天天气", ACTION_NEW, None, "词表外（'换话题' vs 表里的'换个话题'）"),
    Case("我先问个别的", ACTION_NEW, None, "词表外（'问个别的' vs 表里的'聊别的'）"),
    Case("那件事你还有印象吗", ACTION_CLARIFY, None, "词表外（'有印象'），且无实体"),
]


def run_group(cases: list[Case], label: str) -> tuple[int, int, dict[str, int]]:
    """跑一组语料，返回 (判对, 判错, 信号分布)。"""
    correct = 0
    wrong = 0
    by_signal: dict[str, int] = {}
    print()
    print(f"【{label}】")
    print(f"{'#':>3}  {'期望':<16}{'实际':<16}{'信号':<12}输入")
    print("-" * 78)
    for index, case in enumerate(cases, start=1):
        decision = route(case.text, threads=THREADS, active_thread_id=ACTIVE_ID)
        expected_thread = ACTIVE_ID if case.expect_thread == ACTIVE else case.expect_thread
        expect_str = case.expect_action + (
            f"({case.expect_thread})" if case.expect_thread else "")
        got_str = decision.action + (
            f"({decision.thread_id})" if decision.thread_id else "")

        ok = decision.action == case.expect_action
        if ok and expected_thread:
            ok = decision.thread_id == expected_thread
        if ok:
            correct += 1
            mark = "✅"
        else:
            wrong += 1
            mark = "❌"
        by_signal[decision.signal] = by_signal.get(decision.signal, 0) + 1
        print(f"{index:>3}  {expect_str:<16}{got_str:<16}{decision.signal:<12}"
              f"{mark} {case.text[:24]}")
        if not ok:
            print(f"       └─ 为什么：{decision.why}")
    print(f"  → 判对 {correct}/{len(cases)}，判错 {wrong}")
    return correct, wrong, by_signal


def main() -> int:
    print("=" * 78)
    print("规则版话题判断 · 覆盖率统计")
    print("=" * 78)
    print(f"主线（圆心）= {ACTIVE_ID}　线有 {len(THREADS)} 条："
          f"{', '.join(t.thread_id for t in THREADS)}")

    # ---- 第一组：照词表设计（自己出题自己答，只能证明"实现没写错"）
    c1, w1, sig1 = run_group(CASES, f"A. 照词表设计（{len(CASES)} 条）—— 自己出题自己答")

    # ---- 第二组：词表外的说法（真考验泛化）
    c2, w2, sig2 = run_group(
        GENERALIZATION_CASES, f"B. 词表外的说法（{len(GENERALIZATION_CASES)} 条）—— 真泛化")

    total = len(CASES) + len(GENERALIZATION_CASES)
    correct = c1 + c2
    wrong = w1 + w2
    print()
    print("=" * 78)
    print("结果")
    print("=" * 78)
    print(f"  A 组（照词表设计）：{c1}/{len(CASES)} 判对，{w1} 判错")
    print(f"  B 组（词表外说法）：{c2}/{len(GENERALIZATION_CASES)} 判对，{w2} 判错")
    print(f"  合计：{correct}/{total} = {correct / total:.0%}")
    print()
    print(f"  信号分布：A={sig1}　B={sig2}")
    print()
    print("  ⚠️ **A 组 100% 不算证据** —— 语料和词表都是我写的。")
    print("     只有 B 组（词表外）能看出规则的真实边界。")

    # ---- 覆盖率结论
    explicit_a = len(CASES) - sig1.get("clarify", 0)
    explicit_b = len(GENERALIZATION_CASES) - sig2.get("clarify", 0)
    print()
    print("=" * 78)
    print("★ 结论：余弦还剩多少活？")
    print("=" * 78)
    print(f"  A 组给明确答案：{explicit_a}/{len(CASES)} = {explicit_a / len(CASES):.0%}")
    print(f"  B 组给明确答案：{explicit_b}/{len(GENERALIZATION_CASES)} = "
          f"{explicit_b / len(GENERALIZATION_CASES):.0%}")
    print()
    if w2 == 0:
        print("  → B 组**零判错**：说明**实体比词表更稳**（词表外的说法靠实体救回来了）。")
        print("     这一条比 A 组的 100% 有价值得多。")
    else:
        print(f"  → B 组有 {w2} 条判错：词表覆盖不足，需要按真实语料补词。")
    print()
    print("  ⚠️ 两个必须记住的局限：")
    print("     ① **实体表是手工给的** —— 真实环境实体抽取会漏，覆盖率会下降；")
    print("     ② **语料是我写的** —— 真实聊天里的说法会更多样。")
    return 0 if wrong == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
