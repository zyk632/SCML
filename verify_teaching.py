"""验收：原理举例注入（教 AI 怎么用哲学 / 思维迁移）。

对应用户 2026-10-14 的要求：
    "我让经验能找到哲学，是为了**告诉 AI 怎么用哲学**。提示词注入时可以这样：
     **先加哲学，然后举一个下辖的经验/现象**，然后 AI 后续对话应该就可以自己学着用了。
     不过这个哲学语句举例注入应该是**对话前期的提示词，后续则不再加入**，
     因为会额外占用上下文。"
    "我这个项目设计初期应该还有**思维迁移**什么的 ——
     我这样哲学举例注入应该就算思维迁移了。"

规格对应（已核实）：附录 F.3「迁移学习思想（用户提议）」的**预训练-微调**一档
（启动注入通用/领域知识浓缩版）。

要验的六件事：
    ① 原理与实例**配对**（只列原理不算教学）
    ② 例子**尽量跨领域**（同领域两条说明不了"跨域"）
    ③ 别名/带噪声的原理名也能被归到对应原理下（归一化一致）
    ④ 渲染格式正确、空的时候不留空标题
    ⑤ 上限生效（用户明确说会占上下文）
    ⑥ 接线：`open_context` 给教材、**只有前期几轮注入**

直接跑：  python verify_teaching.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

RESULT_MARKER = "SCML-VERIFY"

# 故障注入：只给 tools/gate_selfcheck_teaching.py 用（CODING_STANDARDS §六.6）。
_INJECTIONS = {
    "no_alias_grouping": lambda: _inject_no_alias_grouping(),
    "no_diversity": lambda: _inject_no_diversity(),
    "always_teach": lambda: _inject_always_teach(),
    "teaching_when_off": lambda: _inject_teaching_when_off(),
}


def _inject_no_alias_grouping() -> None:
    """分组用 `normalize` 而不是 `resolve` —— 别名实例归不到主名原理下。

    ⚠️ 这正是我**犯过四次**的错（见 `principles.py` 里 normalize 的说明），
    注入它是为了确保这个错误不会回来。后果：跨域例子漏掉，教学只剩一个领域。
    """
    from memory import principles as pr
    from memory import teaching as te

    def patched(condensed_store, *, limit_principles=None,
                examples_per_principle=None, catalog=None):
        catalog = catalog or pr.PrincipleCatalog.load()
        if not catalog.canonical:
            return []
        records = condensed_store.list_all(include_rejected=False)
        grouped: dict = {}
        for record in records:
            raw = record.get("principle")
            if not raw:
                continue
            key = pr.normalize(str(raw))        # ← 只清洗，不查别名
            if not key:
                continue
            grouped.setdefault(key, []).append(record)
        lessons = []
        for name in catalog.canonical:
            bucket = grouped.get(name, [])
            bucket.sort(key=te._example_rank, reverse=True)
            chosen = te._pick_diverse(bucket, examples_per_principle or 2)
            lessons.append(te.PrincipleLesson(
                principle=name,
                examples=[te._render_example(r) for r in chosen],
                domains=[str(r.get("domain") or "未知") for r in chosen],
            ))
        return lessons[: limit_principles or len(lessons)]

    te.build_lessons = patched


def _inject_no_diversity() -> None:
    """挑例子时不做领域铺开，纯按质量取 —— 例子可能全来自同一个领域。"""
    from memory import teaching as te

    def patched(bucket, count):
        if count <= 0:
            return []
        return bucket[:count]        # ← 纯按质量，不看领域

    te._pick_diverse = patched


def _inject_always_teach() -> None:
    """每轮都教学 —— 违背用户"后续不再加入（会占上下文）"的要求。"""
    from memory import teaching as te

    te.should_teach_turn = lambda turn_index: True


def _inject_teaching_when_off() -> None:
    """关掉教学开关时教材仍然注入 —— 后期也白占上下文。"""
    from memory.mind import MemoryContext

    def patched(self, *, enable_teaching: bool = True) -> str:
        parts = []
        if self.profile_snippets:
            parts.append("【关于你】\n" + "\n".join(f"- {s}" for s in self.profile_snippets))
        if self.teaching_block:
            parts.append(self.teaching_block)      # ← 无视开关
        return "\n\n".join(parts)

    MemoryContext.as_prompt_block = patched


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
if _INJECTED:
    print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

TMP_DIR = Path(tempfile.gettempdir()) / "scml_teaching_check"

_passed = 0
_failed = 0
_failures: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"  [FAIL] {label} {detail}".rstrip())


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def reset_tmp() -> None:
    import time

    if not TMP_DIR.exists():
        TMP_DIR.mkdir(parents=True)
        return
    # ⚠️ 删不掉就**直接报错**，不许静默继续。
    #
    # 旧写法（本仓库有 10 个 verify_*.py 是这么写的）重试 5 次后什么都不做，
    # 然后 `mkdir(parents=True)` —— 于是测试会在**上一次留下的残留库**上跑。
    # 实测后果（2026-10-15）：`verify_jobs.py` 间歇性报
    # 「租约过期后回收了 1 条 实际 0」—— 那不是代码错，是残留库让计数不对，
    # 而且只偶尔出现，极难定位。
    #
    # 按项目准则「不许静默失败」：环境没弄干净就必须说出来。
    # （`verify_batch1.py` 从一开始就是正确写法，注释里写明过这个理由 ——
    #   这 10 个文件是退化的副本，现在对齐回去。）
    last_error: Exception | None = None
    for _ in range(5):
        try:
            shutil.rmtree(TMP_DIR)
            TMP_DIR.mkdir(parents=True)
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.3)
    raise RuntimeError(
        f'测试临时目录删不掉：{TMP_DIR}' + chr(10)
        + f'  最后一次错误：{last_error}' + chr(10)
        + '  —— 多半是还有未关闭的 SQLite 连接（Windows 会锁库）。' + chr(10)
        + '  —— 绝不能静默继续：测试会在残留库上跑，给出假红或假绿。'
    )


def main() -> int:
    reset_tmp()

    import config
    from embedding import MockEmbedder
    from memory import teaching as te
    from memory.mind import MemoryContext
    from store.condensed_store import CondensedStore

    embedder = MockEmbedder()
    store = CondensedStore(TMP_DIR / "teaching.db")

    # 造三条原理的下辖实例 —— **刻意让领域多样**（照用户"扬长避短"的跨域例子）
    #
    # ⚠️ 数据要设计成"**纯按质量会选两条数学**"，否则测不到"领域铺开"这个机制。
    #    第一版给军事那条 observations=5（排名靠前），去掉领域铺开它照样被选中 ——
    #    断言里的"跨域"是**碰巧**成立的，门禁自检的 `no_diversity` 注入因此溜过去了。
    #    现在：两条数学例子的质量明显更高，**只有主动铺开领域才捞得出军事那条**。
    store.add("面对解不出来的方程，改用换元化成标准形式|行动：换元|结果：解出来了|原理：扬长避短",
              list(embedder.embed("数学例子")), ["m1"], domain="数学",
              principle="扬长避短", importance=0.9, observations=9)
    store.add("劣势时先避开，等敌人疲乏再猛追|行动：避战|结果：以较小代价取胜|原理：避实击虚",
              list(embedder.embed("军事例子")), ["m2"], domain="军事",
              principle="避实击虚", importance=0.2, observations=1)
    store.add("同领域的另一条数学例子：先做会做的题|行动：跳过|结果：拿到分|原理：扬长避短原则",
              list(embedder.embed("数学例子2")), ["m3"], domain="数学",
              principle="扬长避短原则", importance=0.8, observations=5)
    # ⚠️ 这条放在**第三个领域**，是有意的：
    #    限额 2 + 领域铺开会选走「军事、数学」两条，这条进不来。
    #    所以"把限额调大后它出现"才能**单独证明带噪声的名字确实被归一化了** ——
    #    否则它和领域多样性混在一起，测不出是哪一条在起作用。
    store.add("先把问题拆成子问题分别解决|行动：拆解|结果：解决了|原理：分而治之",
              list(embedder.embed("算法例子")), ["m4"], domain="算法",
              principle="分而治之", importance=0.6, observations=1)
    store.add("断粮时先撤，保住主力再找机会|行动：撤退|结果：主力保住了|原理：避实击虚原则",
              list(embedder.embed("历史例子")), ["m5"], domain="历史",
              principle="避实击虚原则", importance=0.3, observations=2)

    # ------------------------------------------------------------ 1. 配对
    section("1. ★ 原理与实例配对（只列原理不算教学）")

    lessons = te.build_lessons(store)
    check("产出了教材", len(lessons) >= 1, f"实际 {len(lessons)} 条")
    by_name = {x.principle: x for x in lessons}
    check("★ 主清单里的原理都有条目（没有例子也要有原理）",
          "先验证再投入" in by_name,
          f"实际 {list(by_name)} —— 没有下辖经验时也该让模型知道有这条原理")
    check("★ 有实例的原理条目里**真的有实例**",
          by_name["扬长避短"].examples,
          f"实际 {by_name['扬长避短'].examples}")

    # ------------------------------------------------------------ 2. 跨领域
    section("2. ★ 例子尽量跨领域（同领域两条说明不了'跨域'）")

    check("★ 扬长避短的例子来自**不同领域**",
          len(set(by_name["扬长避短"].domains)) >= 2,
          f"实际领域 {by_name['扬长避短'].domains} —— "
          f"两条同领域例子看不出这条原理的通用性")
    check("领域信息被记下（渲染时要标出来）",
          by_name["扬长避短"].domains and all(by_name["扬长避短"].domains))
    check("例子数不超过上限",
          all(len(x.examples) <= config.TEACHING_EXAMPLES_PER_PRINCIPLE for x in lessons),
          f"上限 {config.TEACHING_EXAMPLES_PER_PRINCIPLE}")

    # ------------------------------------------------------------ 3. 归一化一致
    section("3. ★ 别名/带噪声的原理名也能归到同一原理下")

    # "避实击虚"（别名）和"避实击虚原则"（带噪声）都该归到"扬长避短"
    check("★ 别名实例被归到主名原理下（避实击虚 → 扬长避短）",
          any("军事" in d for d in by_name["扬长避短"].domains),
          f"实际领域 {by_name['扬长避短'].domains} —— "
          f"不归一的话这条跨域例子会漏掉，教学就只剩一个领域")

    # 限额调大 → 带噪声的那条（历史）应该出现。**它只能靠归一化进来**，
    # 因为纯按质量排序时它有 observations=2、importance=0.3，排不到前面。
    wide = {x.principle: x for x in te.build_lessons(store, examples_per_principle=5)}
    wide_text = " ".join(wide["扬长避短"].examples)
    check("★ 带噪声的原理名（'避实击虚原则'）也被归一化归进来了",
          "断粮时先撤" in wide_text,
          f"实际 {wide['扬长避短'].examples} —— "
          f"它质量最低，只能靠归一化才进得来")
    check("★ 归一化后不同写法共用一个原理条目（不分散成多个）",
          len([x for x in wide.values() if "扬长避短" in x.principle]) == 1,
          f"实际 {[x.principle for x in wide.values()]}")

    # ------------------------------------------------------------ 4. 渲染
    section("4. 渲染格式")

    block = te.render_teaching_block(lessons)
    check("渲染出教材块", block and "怎么用这些原理" in block)
    check("★ 渲染里**明说了'不同领域'这个要点**",
          "不同领域" in block,
          "这是要教的核心：同一原理在不同领域长得不一样")
    check("每条原理单独一行起头", block.count("・原理「") == len(lessons),
          f"实际 {block.count('・原理「')} 处，教材 {len(lessons)} 条")
    check("例子带领域标注", "[数学]" in block or "[军事]" in block,
          f"实际片段 {block[:200]}")
    check("★ 空教材渲染成空串（不留空标题）",
          te.render_teaching_block([]) == "")
    check("单条原理的渲染也不崩",
          te.PrincipleLesson(principle="测试").render().count("测试") == 1)

    # ------------------------------------------------------------ 5. 上限
    section("5. 上限生效（用户明确说会占上下文）")

    limited = te.build_lessons(store, limit_principles=1, examples_per_principle=1)
    check("★ 原理条数被上限约束", len(limited) == 1, f"实际 {len(limited)}")
    check("★ 例子数被上限约束",
          len(limited[0].examples) <= 1, f"实际 {len(limited[0].examples)}")
    check("上限设 0 时至少给 1 条（不返回空）",
          len(te.build_lessons(store, limit_principles=0)) >= 1,
          "返回空的话开场就没有教材了，等于功能静默失效")

    # ------------------------------------------------------------ 6. 接线
    section("6. ★ 接线：open_context 给教材，**只有前期几轮注入**")

    check("MemoryContext 支持教学块",
          hasattr(MemoryContext(), "teaching_block"),
          "接口得先有位置，宿主才能用")

    ctx = MemoryContext(teaching_block=block)
    check("★ enable_teaching=True 时教材进提示词",
          "怎么用这些原理" in ctx.as_prompt_block(enable_teaching=True))
    check("★ enable_teaching=False 时教材**不进**提示词（后期不再占上下文）",
          "怎么用这些原理" not in ctx.as_prompt_block(enable_teaching=False),
          "用户明确要求：后续不再加入，因为会额外占用上下文")
    check("★ 用户画像与近期事迹**不受教学开关影响**（那是两回事）",
          "关于你" in MemoryContext(profile_snippets=["测试"]).as_prompt_block(
              enable_teaching=False),
          "教学块可关，但画像注入不该跟着被关掉")
    check("空上下文渲染成空串", MemoryContext().as_prompt_block() == "")

    # 轮次判据
    check("★ 前期轮次该教学", te.should_teach_turn(1) and te.should_teach_turn(
        config.TEACHING_TURNS))
    check("★ 超过 TEACHING_TURNS 之后不再教学",
          not te.should_teach_turn(config.TEACHING_TURNS + 1),
          f"阈值 {config.TEACHING_TURNS}")
    check("第 0 轮（还没开始）不教学", not te.should_teach_turn(0))

    # ------------------------------------------------------------ 7. 边界
    section("7. 边界")

    empty = CondensedStore(TMP_DIR / "empty.db")
    empty_lessons = te.build_lessons(empty)
    check("空库时仍返回原理条目（只是没有例子）",
          len(empty_lessons) >= 1 and all(not x.examples for x in empty_lessons),
          f"实际 {[(x.principle, x.examples) for x in empty_lessons]}")
    check("空库的渲染里说明'还没有下辖经验'",
          "还没有下辖" in te.render_teaching_block(empty_lessons))

    # 已否定的经验不该被当例子教给模型
    rejected = CondensedStore(TMP_DIR / "rejected.db")
    rid = rejected.add("一条被否定的经验", list(embedder.embed("被否定")), [],
                       domain="数学", principle="扬长避短")
    rejected.reject(rid, "用户说不对")
    rejected_lessons = te.build_lessons(rejected)
    check("★ 已否定的经验**不会**被当例子（不能教错的）",
          all("被否定" not in " ".join(x.examples) for x in rejected_lessons),
          "把用户否定过的经验当教材教给模型，等于让它再犯一次")

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
