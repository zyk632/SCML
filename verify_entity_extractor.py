"""实体抽取验收：**高精度低召回**，重点验"不误抽"和"边界在哪"。

对应 `决策记录.md` 第 44.6 的结论：
> 实体比词表稳，但**实体抽取没做** —— 这是真瓶颈。

## 这个批次防什么

实体抽错的代价**不对称**（同第 43.4 的"宁漏不误"）：

| 错法 | 后果 |
|---|---|
| **误抽**（把"今天"当实体） | ❌ 把不相干的线连起来，**污染且难发现** |
| **漏抽**（"某公司"没抽出来） | ✅ `thread_router` 走保守路径（clarify / 新话题），可纠正 |

**所以本批次重点验**：
1. 该抽的抽得到（已知实体 / 引号 / 英文）
2. **不该抽的绝不抽**（单字、纯数字、整句、常见虚词）
3. **边界诚实**：中文无引号的新实体**抽不出来** —— 这条要写成断言，不许假装能抽

## 跑法

    python verify_entity_extractor.py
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

_INJECTIONS = {
    "no_known_match": lambda: _inject_no_known_match(),
    "quote_unbounded": lambda: _inject_quote_unbounded(),
    "english_single_char": lambda: _inject_english_single_char(),
    "english_words_are_entities": lambda: _inject_english_words_are_entities(),
    "no_dedup": lambda: _inject_no_dedup(),
    "allow_digits": lambda: _inject_allow_digits(),
    "known_single_char": lambda: _inject_known_single_char(),
}


def _inject_no_known_match() -> None:
    """去掉"已知实体匹配" → 最可靠的那一路失效。"""
    from memory import entity_extractor as ee

    ee._from_known = lambda text, known: []


def _inject_quote_unbounded() -> None:
    """引号里内容不限长度 → 整句被当成实体。"""
    from memory import entity_extractor as ee

    ee._MAX_QUOTED_LEN = 10_000


def _inject_english_words_are_entities() -> None:
    """退回"任何英文单词都算实体" → 英文截图会把话题线污染成垃圾场。"""
    from memory import entity_extractor as ee

    ee._looks_like_name = lambda token: True


def _inject_english_single_char() -> None:
    r"""允许单字符英文 → 抽出 "a"、"b" 这种噪声。

    ⚠️ 第一版我只改了 `_MIN_ENGLISH_LEN = 1`，**注入没生效**。
    原因：真正的门槛在**正则**里 —— `[A-Za-z][A-Za-z0-9._\-]{1,29}`
    要求"字母 + 至少 1 个后续字符"，所以单字符 "a" **根本不匹配**，
    长度检查只是第二道保险。

    **这是"注入没打在真正决定行为的那个地方"的典型**（同第 13 节那条纪律）。
    所以这里两处都放开。
    """
    import re as _re

    from memory import entity_extractor as ee

    ee._ENGLISH_RE = _re.compile(r"[A-Za-z][A-Za-z0-9._\-]{0,29}")
    ee._MIN_ENGLISH_LEN = 1
    # ★ 2026-10-26：又多了第三道门（"像不像名字"）。注入三处都要放开，
    #   否则它会像上面那版一样"看着生效、其实没打在决定行为的点上"。
    ee._looks_like_name = lambda token: True


def _inject_no_dedup() -> None:
    """同名不去重 → 返回重复实体。"""
    from memory import entity_extractor as ee

    _orig = ee.extract_entities

    def patched(text, *, known=(), max_entities=20):
        base = _orig(text, known=known, max_entities=max_entities)
        return base + base        # 故意重复

    ee.extract_entities = patched


def _inject_allow_digits() -> None:
    """让纯数字也被当成实体（"2026"、"三天" 里的数字）。"""
    import re as _re

    from memory import entity_extractor as ee

    ee._ENGLISH_RE = _re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{1,29}")


def _inject_known_single_char() -> None:
    """允许单字已知实体参与匹配 → "我"/"你" 会被误命中。"""
    from memory import entity_extractor as ee

    _orig = ee._from_known

    def patched(text, known):
        # 把长度保护去掉
        found = []
        seen = set()
        for raw in known:
            name = (raw or "").strip()
            if not name or name in seen:
                continue
            if name in text:
                seen.add(name)
                found.append(ee.Entity(name, ee.KIND_KNOWN, ee.CONFIDENCE[ee.KIND_KNOWN]))
        return found

    ee._from_known = patched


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

    import memory.entity_extractor as ee

    def names(text, known=()):
        return ee.entity_names(text, known=known)

    KNOWN = ("某公司", "考试", "面试", "某学校")

    # ------------------------------------------------------------ 1
    section("1. 该抽的抽得到：已知实体 / 引号 / 英文")
    check("已知实体（子串命中）",
          "某公司" in names("我们聊过的那个某公司", KNOWN),
          f"实际 {names('我们聊过的那个某公司', KNOWN)}")
    check("已知实体（另一条线的）",
          "面试" in names("说正事，面试怎么样了", KNOWN),
          f"实际 {names('说正事，面试怎么样了', KNOWN)}")
    check("引号里的内容",
          "天才少年计划" in names("我申请了「天才少年计划」", KNOWN),
          f"实际 {names('我申请了「天才少年计划」', KNOWN)}")
    check("书名号里的内容",
          "三体" in names("我在看《三体》", KNOWN),
          f"实际 {names('我在看《三体》', KNOWN)}")
    english = names("那个 bge-small-zh-v1.5 模型怎么样", KNOWN)
    check("英文/数字 token（保留完整名字）",
          any("bge-small-zh" in e for e in english), f"实际 {english}")

    # ------------------------------------------------------------ 2
    section("2. ★★ 不该抽的**绝不抽**（误抽会污染话题线）")
    for text in ("今天食堂有什么菜", "明天会下雨吗", "我觉得还行", "三天后再说"):
        got = names(text, KNOWN)
        check(f"「{text}」不该抽出实体", got == [], f"实际 {got}")
    # 纯数字不是实体
    check("纯数字不抽成实体",
          all(not e.isdigit() for e in names("2026 年 10 月", KNOWN)),
          f"实际 {names('2026 年 10 月', KNOWN)}")
    check("★ 纯数字年份也不抽",
          "2026" not in names("2026 年 10 月", KNOWN),
          f"实际 {names('2026 年 10 月', KNOWN)}")
    # 单字符英文不是实体
    single = names("用 a 和 b 表示这两个量", KNOWN)
    check("★ 单字符英文不抽（'a'/'b' 是变量名噪声）",
          single == [], f"实际 {single}")
    # 引号里如果是整句，不当实体
    long_quote = names("她说「我今天真的很累不想再学了」", KNOWN)
    check("★ 引号里是整句时不抽（超过长度上限）",
          long_quote == [], f"实际 {long_quote}")
    # 单字已知实体不匹配（避免 "我" 这种误命中）
    check("★ 单字实体不参与匹配（防止 '我'/'你' 误命中）",
          "我" not in names("我今天很累", ("我", "你")),
          f"实际 {names('我今天很累', ('我', '你'))}")

    # ------------------------------------------------------------ 2b
    #
    # 2026-10-26 真机 bug：一份英文审稿意见的截图，OCR 之后每个普通单词
    # 都被当成实体（Overall/assessment/Table/Please/those…）→ 这句话"命中实体"
    # → 被归进了同一条旧线，而那条线的实体集也早被这些词占满。
    section("2b. ★★ 英文只收「像名字的」，普通单词不是实体")
    residue = names(
        "Overall assessment: Definite reject. Table 1 shows CIFAR-100 VGG16 "
        "authorized accuracy. Please correct those.", KNOWN,
    )
    check("★★ 普通英文单词不抽（Overall/assessment/Table/Please/those）",
          all(word not in residue for word in
              ("Overall", "assessment", "Table", "Please", "those", "authorized")),
          f"实际 {residue}")
    check("★★ 像型号/编号的英文照抽（CIFAR-100 / VGG16）",
          "CIFAR-100" in residue and "VGG16" in residue, f"实际 {residue}")
    codes = names("Q11 和 get_embedding_dimension 都改过", KNOWN)
    check("★ 带数字/下划线的标识符照抽", "Q11" in codes
          and any("get_embedding_dimension" in c for c in codes), f"实际 {codes}")
    acronyms = names("我们用 GPU 跑的，接口是 API", KNOWN)
    check("★ 全大写缩写照抽（GPU / API）",
          "GPU" in acronyms and "API" in acronyms, f"实际 {acronyms}")

    # ------------------------------------------------------------ 3
    section("3. ★★★ 边界诚实：**中文无引号的新实体抽不出来**")
    #
    # 这是本模块最诚实的断言 —— 不许假装能抽。
    # 它直接影响"实体表怎么增长"（见 44.8 待做第 1 条）。
    got = names("我申请了某公司的天才少年计划", KNOWN)
    check("★★ 已知实体能匹配（因为表里有'某公司'）",
          "某公司" in got, f"实际 {got}")
    # 换一个新公司/项目名（表里没有、也没引号）→ 抽不出
    unknown_text = "我投了月之暗面的算法岗"
    got2 = names(unknown_text, KNOWN)
    check("★★★ **表里没有的中文新实体抽不出来**（这是已知限制，不是 bug）",
          "月之暗面" not in got2 and got2 == [],
          f"实际 {got2} —— 如果能抽出来，说明规则比我以为的强（请更新文档）")

    # ------------------------------------------------------------ 4
    section("4. 去重与排序")
    dup = names("某公司 某公司 某公司", KNOWN)
    check("同名只留一个", dup.count("某公司") == 1, f"实际 {dup}")
    # ⚠️ 原来这里写的是 "bge 模型"（三个小写字母）—— 2026-10-26 收紧英文抽取后
    #    它不再算实体（普通小写词不是名字）。改成真名字形态 bge-small-zh。
    mixed = names("先看《三体》，再聊某公司，最后说 bge-small-zh 模型", KNOWN)
    check("多种来源能同时抽到", len(mixed) >= 3, f"实际 {mixed}")
    check("输出按出现位置排序（可复现）",
          mixed == names("先看《三体》，再聊某公司，最后说 bge-small-zh 模型", KNOWN),
          f"两次结果不一致：{mixed}")

    # ------------------------------------------------------------ 5
    section("5. 边界：空输入 / 超长 / 特殊字符")
    for text in ("", "   ", "。", "？？？", "！@#￥%"):
        got = names(text, KNOWN)
        check(f"「{text or '(空)'}」不崩且返回空", got == [], f"实际 {got}")
    long_text = "某公司" * 3000
    check("超长文本不崩（且限制条数）",
          len(names(long_text, KNOWN)) <= 20, f"实际 {len(names(long_text, KNOWN))}")
    check("max_entities 生效",
          len(ee.extract_entities("a1 b2 c3 d4 e5", max_entities=3)) <= 3)

    # ------------------------------------------------------------ 6
    section("6. 与 thread_router 集成：抽出来的实体能直接喂进去")
    from memory.thread_router import ACTION_REUSE, Thread, route

    threads = [
        Thread("t_yushu", "某公司", frozenset({"某公司", "天才少年"})),
        Thread("t_kaoyan", "考试", frozenset({"考试", "某学校"})),
    ]
    # 模拟真实链路：先用 extractor 抽，再交给 router
    # （router 自己也会匹配 known，这里只验"能对上"）
    got = names("我上次说的某公司那事", ("某公司", "天才少年"))
    check("抽取结果与 router 的实体表对得上", "某公司" in got, f"实际 {got}")
    d = route("我上次说的某公司那事", threads=threads, active_thread_id="t_kaoyan")
    check("router 能据此归到某公司线",
          d.action == ACTION_REUSE and d.thread_id == "t_yushu", f"实际 {d}")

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
