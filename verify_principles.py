"""验收：原理名归一化（跨域桥接分组键的正确性）。

## 为什么这件事值得单独验

`by_principle` 靠**字符串相等**分组。而 LLM 归纳原理名时会漂：

    "扬长避短" vs "避实击虚"  → 意思一样、字符串不同 → **分不到一组 → 跨域连接断掉**

**而且它不会报错**，只表现为"桥接效果不如预期" —— 这类问题最难发现。

要验的五件事：
    ① 归一化只做保守清洗（剥前后缀噪声），**不做语义归一**
    ② 别名表能把同义写法收回来
    ③ **两个"长得像但意思相反"的必须分得开**（"先验证再投入" vs "先投入再验证"）
    ④ 命中主清单 / 未命中都要有确定行为（未命中不阻断学习）
    ⑤ 候选收集 + 渲染（人工确认的入口）

直接跑：  python verify_principles.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

RESULT_MARKER = "SCML-VERIFY"

# 故障注入：只给 tools/gate_selfcheck_principles.py 用（CODING_STANDARDS §六.6）。
_INJECTIONS = {
    "no_alias": lambda: _inject_no_alias(),
    "aggressive_substring": lambda: _inject_aggressive_substring(),
    "no_markdown_strip": lambda: _inject_no_markdown_strip(),
    "hard_merge_unknown": lambda: _inject_hard_merge_unknown(),
}


def _inject_no_alias() -> None:
    """删掉别名表 —— 只剩主名，"避实击虚"再也回不到"扬长避短"。"""
    from memory import principles as pr

    original = pr.PrincipleCatalog.load

    def patched(cls, path=None):
        catalog = original.__func__(cls, path) if hasattr(original, "__func__") else original(path)
        catalog.aliases = {c: c for c in catalog.canonical}
        return catalog

    pr.PrincipleCatalog.load = classmethod(lambda cls, path=None: patched(cls, path))


def _inject_aggressive_substring() -> None:
    """⚠️ 把子串判据的**方向写反**：`key in known` 而不是 `known in key`。

    后果正是那条对抗用例警告的事：短名会匹配到长名，把**意思相反**的两条并成一个。
    注入它是为了证明门禁真的会拦住"错误合并"。
    """
    from memory import principles as pr

    def patched(self, name: str):
        key = pr.normalize(name)
        if not key:
            return None
        if key in self.aliases:
            return self.aliases[key]
        for known, canonical in self.aliases.items():
            if len(known) < 2 or len(key) < 2:
                continue
            if key in known:        # ← 方向写反（原本是 known in key）
                return canonical
        return None

    pr.PrincipleCatalog.match = patched


def _inject_no_markdown_strip() -> None:
    """不剥 Markdown 标记 —— 清单里的 `**扬长避短**` 永远匹配不上。"""
    import re

    from memory import principles as pr

    def patched(name: str):
        text = (name or "").strip()
        if not text:
            return ""
        text = re.sub(r"[\s　]+", "", text)
        text = re.sub(r"[，。、；：,.;:!！?？\"'“”‘’（）()\[\]【】\-—]+", "", text)
        return text        # ← 没剥 * ` _

    pr.normalize = patched


def _inject_hard_merge_unknown() -> None:
    """未命中主清单时**硬并到第一个原理** —— 等于把所有新道理都吞掉。"""
    from memory import principles as pr

    original = pr.PrincipleCatalog.resolve

    def patched(self, name: str):
        resolved, hit = original(self, name)
        if not hit and self.canonical:
            return self.canonical[0], False     # ← 硬并，但名字被换掉
        return resolved, hit

    pr.PrincipleCatalog.resolve = patched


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


def main() -> int:
    import config
    from memory.principles import (
        CandidateRecord,
        PrincipleCatalog,
        collect_candidates,
        normalize,
        render_candidate_section,
    )

    catalog = PrincipleCatalog.load()
    print(f"清单路径：{config.PRINCIPLE_CATALOG_PATH}")
    print(f"主清单：{catalog.canonical}")

    # ------------------------------------------------------------ 1. 清单能解析
    section("1. 清单从 Markdown 解析（人工维护不用改代码）")

    check("清单文件存在", Path(config.PRINCIPLE_CATALOG_PATH).is_file())
    check("解析出了主清单", len(catalog.canonical) >= 3,
          f"实际 {catalog.canonical}")
    check("用户给的三个例子都在", {"扬长避短", "分而治之", "先验证再投入"}
          <= set(catalog.canonical),
          f"实际 {catalog.canonical}")
    check("别名表有内容", len(catalog.aliases) > len(catalog.canonical),
          f"主名 {len(catalog.canonical)}，别名映射 {len(catalog.aliases)}")
    check("主名自己也在别名表里（恒等映射）",
          all(catalog.aliases.get(c) == c for c in catalog.canonical))
    check("★ 文件不存在时返回空清单而不是报错（安全的退化方向）",
          PrincipleCatalog.load("不存在的文件.md").canonical == [],
          "清单是人工维护的文档，格式跑偏不该让整个巩固流程崩掉")

    # ------------------------------------------------------------ 2. 归一化只做保守清洗
    section("2. 归一化：只做保守文本清洗，**不做语义归一**")

    check("去空白", normalize("  扬长避短  ") == "扬长避短")
    check("剥后缀噪声", normalize("扬长避短原则") == "扬长避短")
    check("剥前缀噪声", normalize("要学会扬长避短") == "扬长避短")
    check("去标点", normalize("扬长避短。") == "扬长避短")
    check("★ 不剥到只剩一个字（'原则'两字的名字要保住）",
          len(normalize("原则")) >= 2, f"实际 {normalize('原则')!r}")
    check("空输入返回空串", normalize("") == "" and normalize("   ") == "")
    check("不认识的词原样保留（不硬改成某个主名）",
          normalize("某个新道理") == "某个新道理")

    # ------------------------------------------------------------ 3. 别名命中
    section("3. 别名表：把同义写法收回来")

    check("★ 主名直接命中", catalog.match("扬长避短") == "扬长避短")
    check("★ 别名命中主名", catalog.match("避实击虚") == "扬长避短",
          f"实际 {catalog.match('避实击虚')}")
    check("另一个别名也命中", catalog.match("避其锋芒") == "扬长避短")
    check("分而治之的别名命中", catalog.match("化整为零") == "分而治之",
          f"实际 {catalog.match('化整为零')}")
    check("带噪声的别名也命中（先归一化再匹配）",
          catalog.match("避实击虚原则") == "扬长避短")
    check("子串也能命中（'扬长避短' ⊂ '扬长避短原则'）",
          catalog.match("扬长避短的方法") == "扬长避短")
    check("空输入不匹配", catalog.match("") is None)

    # ------------------------------------------------------------ 4. ★ 对抗用例
    section("4. ★ 对抗：两个'长得像但意思相反'的必须分得开")

    # "先验证再投入" vs "先投入再验证" —— 字符串极像（只差词序），**意思相反**。
    # 用编辑距离或语义相似度会把它俩并成一个，那是**灾难**（等于把相反的教训合并）。
    a = catalog.resolve("先验证再投入")
    b = catalog.resolve("先投入再验证")
    check("★ 正反两条**不能**归到同一个主名",
          a[0] != b[0],
          f"实际 {a} vs {b} —— 并成一个就等于把相反的教训合并了")
    check("正的那条命中主清单", a[1] is True)
    check("反的那条不命中（会被记为候选，交人工判断）", b[1] is False)

    # 另一个对抗：字形相近但无关
    c = catalog.resolve("分而治之")
    d = catalog.resolve("分而治水")
    check("★ 形近但无关的也不许并", c[0] != d[0], f"实际 {c} vs {d}")

    # ------------------------------------------------------------ 5. 未命中的行为
    section("5. 未命中主清单时的确定行为（**不阻断学习**）")

    resolved, hit = catalog.resolve("欲擒故纵")
    check("★ 未命中时返回归一化后的**原名**（不是 None）",
          resolved == "欲擒故纵" and hit is False,
          "返回 None 会让当次分组拿不到键 —— 那就阻断学习了")
    check("未命中时明确告知（第二个返回值 False）", hit is False)
    check("未命中但带噪声的会被清洗后再返回",
          catalog.resolve("欲擒故纵原则")[0] == "欲擒故纵")

    # ------------------------------------------------------------ 6. 候选收集
    section("6. 候选收集与渲染（人工确认的入口）")

    proposals = ["欲擒故纵", "欲擒故纵", "欲擒故纵原则", "扬长避短", "避实击虚", "另辟蹊径"]
    candidates = collect_candidates(proposals, catalog)
    check("命中的不进候选（扬长避短、避实击虚被滤掉）",
          "扬长避短" not in candidates and "避实击虚" not in candidates,
          f"实际候选 {list(candidates)}")
    check("未命中的进候选", {"欲擒故纵", "另辟蹊径"} <= set(candidates),
          f"实际 {list(candidates)}")
    check("★ 同义写法被合并计数（'欲擒故纵' + '欲擒故纵原则' = 3 次）",
          candidates["欲擒故纵"].count == 3,
          f"实际 {candidates['欲擒故纵'].count}")
    check("★ 候选按出现次数降序（出现多的更可能是真道理）",
          list(candidates)[0] == "欲擒故纵", f"实际顺序 {list(candidates)}")
    check("候选记下原始写法（方便人工判断该不该并）",
          "欲擒故纵原则" in candidates["欲擒故纵"].examples,
          f"实际 {candidates['欲擒故纵'].examples}")

    rendered = render_candidate_section(candidates)
    check("渲染成可贴进文档的 Markdown 表格",
          "| 候选原理 |" in rendered and "欲擒故纵" in rendered)
    check("空候选渲染成占位文本",
          "暂无候选" in render_candidate_section({}))

    # ------------------------------------------------------------ 7. 接进提取流程
    section("7. 接进提取流程：提示词给清单 + 事后归一化")

    from memory import card_extractor as ce

    prompt = ce._build_system_prompt(catalog)
    check("★ 系统提示词里带了主清单（让模型优先复用既有名字）",
          all(name in prompt for name in catalog.canonical),
          "不给清单的话，同一条道理会散成十几个名字")
    check("提示词明确说'优先从中选'", "优先" in prompt)
    check("提示词也允许新起名字（不阻断学习）",
          "新起" in prompt or "自己起" in prompt, f"实际提示词片段 {prompt[-120:]}")
    check("清单为空时**不加**那一整段（不留空标题）",
          "## 已知原理" not in ce._build_system_prompt(PrincipleCatalog()),
          "注意：SYSTEM_PROMPT 正文里本来就有'扬长避短'这个**举例**，"
          "所以要查段落标题 '## 已知原理'，不能查 '已知原理' —— "
          "第一版就是查错了字符串")
    check("主清单非空时**有**那一段",
          "## 已知原理" in ce._build_system_prompt(catalog))

    # 归一化在提取里真的生效：让 stub 返回一个别名
    class StubLLM:
        model = "stub"

        def complete(self, prompt, *, system=None):
            return ("<<<卡片开始>>>\n场景：面对强敌\n行动：先避开，等他衰弱\n"
                    "结果：以较小代价取胜\n原理：避实击虚\n<<<卡片结束>>>")

        def chat(self, messages, **kwargs):
            raise NotImplementedError

    material = [{
        "id": "m1", "type": "user_msg",
        "content": "面对打不过的对手，我先避开，等他疲乏了再打。这样代价小得多，"
                   "正面硬拼肯定不划算，这个思路在别的地方也能用。",
    }]
    cards, stats = ce.extract_cards(material, StubLLM(), catalog=catalog)
    check("★ 提取时别名被归一到主名（避实击虚 → 扬长避短）",
          cards[0].principle == "扬长避短", f"实际 {cards[0].principle!r}")
    check("归一到主名的不算新原理", stats["new_principles"] == [],
          f"实际 {stats['new_principles']}")

    class StubNew:
        model = "stub"

        def complete(self, prompt, *, system=None):
            return ("<<<卡片开始>>>\n场景：面对诱惑\n行动：故意放松让他轻敌\n"
                    "结果：一举拿下\n原理：欲擒故纵\n<<<卡片结束>>>")

        def chat(self, messages, **kwargs):
            raise NotImplementedError

    cards_new, stats_new = ce.extract_cards(material, StubNew(), catalog=catalog)
    check("★ 新造的原理名照常使用（不阻断学习）",
          cards_new[0].principle == "欲擒故纵", f"实际 {cards_new[0].principle!r}")
    check("★ 同时被记为候选（待人工确认）",
          stats_new["new_principles"] == ["欲擒故纵"],
          f"实际 {stats_new['new_principles']}")

    # ------------------------------------------------------------ 8. 报错路径不静默
    section("8. 清单坏掉不能让提取整批失败")

    bad_path = Path(tempfile.gettempdir()) / "scml_bad_catalog.md"
    bad_path.write_text("这不是一个正常的表格\n随便写点东西", encoding="utf-8")
    bad_catalog = PrincipleCatalog.load(bad_path)
    check("★ 格式不对的清单解析成空清单（不抛异常）",
          bad_catalog.canonical == [], f"实际 {bad_catalog.canonical}")
    check("空清单下提取仍能跑（只是全部算新造）",
          ce.extract_cards(material, StubNew(), catalog=bad_catalog)[0][0].principle
          == "欲擒故纵")
    try:
        bad_path.unlink()
    except OSError:
        pass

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
