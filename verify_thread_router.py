"""话题归属判断验收：五类信号 + 三个"不误判"的边界。

对应 `决策记录.md` 第 43 节。

## 这个批次防什么

`memory/thread_router.py` 是**纯规则**判断（不调模型、不算嵌入），
所以它不会崩、不会抛异常 —— **写错了只会"悄悄判错"**。

判错的两种代价**不对称**（第 43.4 节）：

| 错法 | 后果 |
|---|---|
| 把新话题**误归**旧线 | ❌ **污染旧线语义，而且很难发现** |
| 把旧话题**误开**新线 | ✅ 只是多一条线，用户下次提及时能切回来 |

**所以本批次重点验的并不是"判得准"，而是"判不准时够保守"**：
- 判不出来 → **问用户**（clarify），不瞎猜
- 都不命中 → **开新线**（new），不硬归旧线

## 跑法

    python verify_thread_router.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

# 故障注入（供 tools/gate_selfcheck_thread_router.py 用）
_INJECTIONS = {
    "no_transition_check": lambda: _inject_no_transition(),
    "referent_returns_new": lambda: _inject_referent_returns_new(),
    "fallback_to_old_thread": lambda: _inject_fallback_to_old_thread(),
    "no_weak_referent": lambda: _inject_no_weak_referent(),
    "no_recent_referent": lambda: _inject_no_recent_referent(),
    "entity_tie_picks_first": lambda: _inject_entity_tie_picks_first(),
    "no_continuity": lambda: _inject_no_continuity(),
}


def _inject_no_continuity() -> None:
    """关掉"连续性"信号 → 顺着讲的话会被拆成新线。

    ⚠️ 这是**真实踩过的坑**：没有连续性判断时，
    "我把项目文档提交了"（没重复实体）会被判成新话题，
    于是同一个话题被拆成好几条线，状态链也就断了。
    """
    from memory import thread_router as tr

    tr.CONTINUITY_GAP_S = -1.0     # `0 <= gap <= -1` 永远不成立


def _inject_no_transition() -> None:
    """去掉转折词判断 → "对了，还有个事" 会被 ④ 当成承接。"""
    from memory import thread_router as tr

    tr.TRANSITION_HINTS = ()


def _inject_referent_returns_new() -> None:
    """有指代但无实体时返回 new（丢掉"问用户"）。"""
    from memory import thread_router as tr

    original = tr.route

    def patched(text, *, threads=(), active_thread_id=None):
        decision = original(text, threads=threads, active_thread_id=active_thread_id)
        if decision.action == tr.ACTION_CLARIFY:
            return tr.RouteDecision(
                tr.ACTION_NEW, None, decision.signal,
                "（注入：该问用户却直接开新线）", candidates=(), matched=decision.matched,
            )
        return decision

    tr.route = patched


def _inject_fallback_to_old_thread() -> None:
    """判不出来时**归到当前主线**（而不是开新线）——违背"宁漏不误"。"""
    from memory import thread_router as tr

    original = tr.route

    def patched(text, *, threads=(), active_thread_id=None):
        decision = original(text, threads=threads, active_thread_id=active_thread_id)
        if decision.action == tr.ACTION_NEW and active_thread_id:
            return tr.RouteDecision(
                tr.ACTION_REUSE, active_thread_id, decision.signal,
                "（注入：判不出来就硬归当前主线）", candidates=(), matched=decision.matched,
            )
        return decision

    tr.route = patched


def _inject_no_weak_referent() -> None:
    """去掉"弱指代"（那件事/那次/有印象…）→ 会被 ④ 的"那"误判成承接。

    ⚠️ 这个注入对应**我真实犯过的错**：第一版词表里没有"那件事"，
    于是"那件事你还有印象吗"被判成"承接当前线"（而不是"该问用户"）。
    是**泛化测试**发现它的，不是读代码看出来的。
    """
    from memory import thread_router as tr

    weak = {"那件事", "那次", "那回", "那时候", "那阵子", "那个事",
            "有印象", "还记得吗", "记得吗"}
    tr.REFERENT_PAST = tuple(w for w in tr.REFERENT_PAST if w not in weak)


def _inject_no_recent_referent() -> None:
    """去掉"刚才/继续"的 ⓪ 分支 → "继续刚才说的" 会走到 clarify。"""
    from memory import thread_router as tr

    tr.REFERENT_RECENT = ()


def _inject_entity_tie_picks_first() -> None:
    """实体并列时**随便选一个**（而不是要求澄清）。"""
    from memory import thread_router as tr

    def patched(hits):
        if not hits:
            return None, []
        first = sorted(hits)[0]
        return first, hits[first]

    tr._pick_best = patched


def _apply_injection() -> str:
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


_INJECTED = _apply_injection()


def check(label: str, ok: bool, detail: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"  [FAIL] {label} {detail}".rstrip())


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> int:
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    # ★ 必须用 `tr.xxx` 访问，**不能** `from memory.thread_router import route`。
    #
    #   原因：故障注入是改模块属性（`tr.route = patched`）。
    #   而 `from ... import route` 绑定的是**导入那一刻**的函数对象，
    #   注入之后本地 `route` 仍指向旧函数 → **所有注入静默失效** → 自检永远绿。
    #   这正是"注入没生效"那类假绿的来源（本项目踩过：Nodes.llm 那次）。
    import memory.thread_router as tr

    Thread = tr.Thread
    threads = [
        Thread("t_yushu", "某公司申请", frozenset({"某公司", "天才少年", "申请计划"})),
        Thread("t_kaoyan", "考试", frozenset({"考试", "某学校", "线代"})),
    ]
    active = "t_yushu"

    def route(text, **kwargs):
        """薄包装：每次都走 `tr.route`，这样注入才生效。"""
        return tr.route(text, **kwargs)

    # ------------------------------------------------------------ 1
    section("1. ⓪ 紧接当前（刚才/继续）→ 归当前主线，**不该问**")
    for text in ("继续刚才说的", "接着说那个先验", "回到刚才"):
        d = route(text, threads=threads, active_thread_id=active)
        check(f"「{text}」→ 归当前主线", d.action == tr.ACTION_REUSE
              and d.thread_id == active, f"实际 {d}")
    d = route("继续刚才说的", threads=threads, active_thread_id=None)
    check("没有主线时，'继续刚才' 不硬编（走 new 或 clarify）",
          d.action in (tr.ACTION_NEW, tr.ACTION_CLARIFY), f"实际 {d}")

    # ------------------------------------------------------------ 2
    section("2. ① 过去指代 + 实体 → 直接定位；**无实体 → 必须问**")
    d = route("你还记得我上次说的某公司申请计划吗", threads=threads, active_thread_id=active)
    check("指代+实体 → 归某公司线", d.action == tr.ACTION_REUSE and d.thread_id == "t_yushu",
          f"实际 {d}")
    check("信号是 referent（不是 entity —— 指代优先）",
          d.signal == tr.SIGNAL_REFERENT, f"实际 {d.signal}")

    d = route("你还记得我上次说的那个计划吗", threads=threads, active_thread_id=active)
    check("★★ 指代**无实体** → 必须要求澄清（不瞎猜）",
          d.action == tr.ACTION_CLARIFY, f"实际 {d}")

    # ★ 弱指代（"那件事"）不能被 ④ 的"那"误判成承接 —— 泛化测试发现的
    d = route("那件事你还有印象吗", threads=threads, active_thread_id=active)
    check("★★ 「那件事…」是指代旧事，不是承接（要问用户）",
          d.action == tr.ACTION_CLARIFY, f"实际 {d}（signal={d.signal}）")

    # ------------------------------------------------------------ 3
    section("3. ② 只有实体 → 直接定位")
    d = route("某公司那边有消息了", threads=threads, active_thread_id=active)
    check("实体命中 → 归某公司线", d.action == tr.ACTION_REUSE and d.thread_id == "t_yushu",
          f"实际 {d}")
    check("信号是 entity", d.signal == tr.SIGNAL_ENTITY, f"实际 {d.signal}")

    # 多线并列命中 → 该问
    d = route("某公司和考试的事我都想问", threads=threads, active_thread_id=active)
    check("★ 两条线并列命中 → 判不出来就要求澄清",
          d.action == tr.ACTION_CLARIFY, f"实际 {d}")

    # ------------------------------------------------------------ 4
    section("4. ③ 转折词 → 新话题（**必须排在 ④ 之前**）")
    for text in ("对了，还有个事", "另外问一下", "顺便问，明天天气怎么样"):
        d = route(text, threads=threads, active_thread_id=active)
        check(f"「{text}」→ 新话题", d.action == tr.ACTION_NEW, f"实际 {d}")
        check(f"「{text}」的信号是 transition（不是 cohesion）",
              d.signal == tr.SIGNAL_TRANSITION, f"实际 {d.signal}")

    # ------------------------------------------------------------ 5
    section("5. ④ 逻辑粘连（只看开头）→ 延续当前主线")
    for text in ("对，就是这样", "不是，我的意思是", "那你说该怎么办", "所以我应该先做哪个"):
        d = route(text, threads=threads, active_thread_id=active)
        check(f"「{text}」→ 延续当前主线",
              d.action == tr.ACTION_REUSE and d.thread_id == active, f"实际 {d}")

    # ★ "对" 在句子中间不算粘连
    d = route("我对这个不太懂", threads=threads, active_thread_id=active)
    check("★ 「我对这个不太懂」的'对'在中间 → 不算粘连",
          d.signal != tr.SIGNAL_COHESION, f"实际 {d}")

    # ------------------------------------------------------------ 6
    section("6. ★★ ④' 连续性：距上一条很近且无转折 → 算'顺着讲'，归当前主线")

    d = route("我把项目文档提交了", threads=threads, active_thread_id=active,
              gap_seconds=20)
    check("★★ 距上一条 20 秒、无转折 → 归当前主线（**不拆线**）",
          d.action == tr.ACTION_REUSE and d.thread_id == active, f"实际 {d}")
    check("信号是 continuity", d.signal == tr.SIGNAL_CONTINUITY, f"实际 {d.signal}")

    d = route("我把项目文档提交了", threads=threads, active_thread_id=active,
              gap_seconds=99999)
    check("★ 距上一条太久（>5 分钟）→ 不启用连续性 → 新话题",
          d.action == tr.ACTION_NEW, f"实际 {d}")
    check("太久时信号是 default（不是 continuity）",
          d.signal == tr.SIGNAL_DEFAULT, f"实际 {d.signal}")

    d = route("我把项目文档提交了", threads=threads, active_thread_id=active)
    check("★ 不知道间隔（gap=None）时不启用连续性 → 新话题（保守）",
          d.action == tr.ACTION_NEW, f"实际 {d}")

    d = route("对了，我把项目文档提交了", threads=threads, active_thread_id=active,
              gap_seconds=5)
    check("★★ 有转折词时**即使很近**也判新话题（③ 优先于 ④'）",
          d.action == tr.ACTION_NEW and d.signal == tr.SIGNAL_TRANSITION,
          f"实际 {d}")

    d = route("我上次说的某公司那个事", threads=threads, active_thread_id=active,
              gap_seconds=5)
    check("★★ 有指代时走指代逻辑（① 优先于 ④'，不是无脑归主线）",
          d.signal in (tr.SIGNAL_REFERENT, tr.SIGNAL_TITLE), f"实际 {d}")

    # ------------------------------------------------------------ 7
    section("7. ★★ ⑤ 什么都不命中 → **开新线**，不硬归旧线（宁漏不误）")
    d = route("今天食堂有什么菜", threads=threads, active_thread_id=active)
    check("★★ 无任何信号 → 新话题（**不**归当前主线）",
          d.action == tr.ACTION_NEW and d.thread_id is None, f"实际 {d}")
    check("信号是 default", d.signal == tr.SIGNAL_DEFAULT, f"实际 {d.signal}")
    check("为什么写清「不打扰用户」",
          "不打扰" in d.why or "默认" in d.why, f"实际 {d.why!r}")

    # ------------------------------------------------------------ 6b
    #
    # 2026-10-26：**软信号不单独决定**。原来"标题字面重合"就归旧线，
    # 但那条太软：一个噪声词进了标题，任何沾边的消息都会被吸进去，
    # 而"错误合并"比"错误拆分"贵得多（合并污染记忆、难恢复）。
    section("6b. ★★ 只有标题字面重合 → 不归旧线、也不新建（clarify）")
    title_only = [
        tr.Thread("t-doc", "项目文档提交", frozenset(), "entity"),
        tr.Thread("t-other", "别的线", frozenset(), "entity"),
    ]
    d = route("项目文档提交了吗", threads=title_only, active_thread_id=None)
    check("★★ 只有标题字面重合 → clarify（不硬归）",
          d.action == tr.ACTION_CLARIFY and d.thread_id is None, f"实际 {d}")
    check("★ 原因说清了「只有标题字面重合」",
          "标题" in d.why, d.why)
    # 但"有指代 + 标题重合"仍然要能归（那是用户在明确提旧事）
    d2 = route("我上次说的项目文档提交那事", threads=title_only,
               active_thread_id=None)
    check("★★ 用户明确提旧事（有指代）+ 标题重合 → 仍然归那条线",
          d2.action == tr.ACTION_REUSE and d2.thread_id == "t-doc", f"实际 {d2}")

    # ------------------------------------------------------------ 7
    section("7. 边界：空输入 / 纯标点 / 超长")
    for text in ("", "   ", "。。。", "？"):
        d = route(text, threads=threads, active_thread_id=active)
        check(f"「{text or '(空)'}」不崩、且判新话题",
              d.action == tr.ACTION_NEW, f"实际 {d}")
    long_text = "某公司" * 5000
    d = route(long_text, threads=threads, active_thread_id=active)
    check("超长文本不崩", d.action == tr.ACTION_REUSE, f"实际 {d}")

    # ------------------------------------------------------------ 8
    section("8. 结果必须**可解释**（每条都带 why）")
    samples = [
        "你还记得我上次说的某公司申请计划吗",
        "你还记得我上次说的那个计划吗",
        "某公司那边有消息了",
        "对了，还有个事",
        "对，就是这样",
        "今天食堂有什么菜",
    ]
    for text in samples:
        d = route(text, threads=threads, active_thread_id=active)
        check(f"「{text[:14]}」有 why", bool(d.why), f"实际 {d.why!r}")
        check(f"「{text[:14]}」说明了用了哪个信号", bool(d.signal), f"实际 {d.signal!r}")

    # ------------------------------------------------------------ 9
    section("9. ⚠️ 词表必须**保守**（宁可漏判，不要误判）")
    # 这些"看起来像"但不是明确信号的，不该被误收
    suspicious = ("那个", "这个", "它", "事情", "东西", "内容")
    for word in suspicious:
        check(f"词表里不该有泛指的「{word}」",
              word not in tr.REFERENT_PAST and word not in tr.REFERENT_RECENT,
              f"实际被收进了词表")

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 50}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"SCML-VERIFY passed={_passed} failed={_failed}")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
