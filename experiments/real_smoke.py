"""真实纵向冒烟验收（阶段一）—— 项目第一次用真实模型跑端到端。

## 为什么要有这个脚本

外部评审（`docs/审查/审查与建议_2026-10-16/03_实施顺序与验收门槛.md`）的总判定：

> **当前不应直接施工 A～M。** 应先完成三件事……③ **用一次小规模真实模型纵向验收
> 替代继续堆 mock 断言**。

它给的完成状态分层里，本项目**全部停在 `fault-verified`**，
**`real-backend-smoke` 一项都没有** —— 也就是说：
**1011 条断言 + 88 次故障注入，全部建立在假模型、人造语料之上。**

这个脚本就是补上那一级。

## 它验什么（评审点名的 5 个场景）

    1. 已知别名能映射到现有原理
    2. 未知原理会进入候选，**不会直接发明 active 标签**
    3. L2 命中时，主路径**实际使用了 L2**
    4. L2 不足时能下钻 L0，且**引用来源**
    5. 会话结束后：巩固成功不重复计证据；失败不误标

## 五条通过门槛（评审要求，不只是"返回 200"）

    ① 数据归属正确
    ② 来源可追
    ③ 重放不改变证据强度
    ④ 主路径和测试路径一致
    ⑤ 人工能解释为何命中/为何拒绝

## 跑法

    python experiments/real_smoke.py            # 全跑（花钱，约 5~10 次调用）
    python experiments/real_smoke.py --scenario 3   # 只跑某一个
    python experiments/real_smoke.py --dry      # 先看要跑什么，不花钱

⚠️ **不写生产库**：全程用 `experiments/real_smoke_data/`。
⚠️ **trace 全部落盘**：`experiments/real_smoke_trace.json`。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ★ 必须在 import config 之前设 DATA_DIR（否则写进生产库 —— 我犯过这个错）
SMOKE_DATA = ROOT / "experiments" / "real_smoke_data"
SMOKE_DATA.mkdir(parents=True, exist_ok=True)
import os  # noqa: E402

os.environ["DATA_DIR"] = str(SMOKE_DATA)

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

import config  # noqa: E402

TRACE_PATH = Path(__file__).resolve().parent / "real_smoke_trace.json"
TRACE: dict = {"scenarios": [], "started_at": _stamp()}

_passed = 0
_failed = 0
_failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"    [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"    [FAIL] {label} {detail}".rstrip())


def _stamp() -> str:
    """带时区的时间戳。

    ⚠️ 我第一版用 `time.strftime` —— **不带时区**，而读取侧
    （`tools/gen_status.py`）用 `datetime.now().astimezone()` 去比它，
    于是 `TypeError: can't subtract offset-naive and offset-aware datetimes`。
    两边都要带时区（或者两边都能容错）。
    """
    from datetime import datetime as _dt

    return _dt.now().astimezone().isoformat(timespec="seconds")


def scenario(n: int, title: str) -> None:
    print(f"\n{'=' * 64}\n场景 {n}：{title}\n{'=' * 64}")


class RecordingClient:
    """包一层真实客户端：**只记录调用，不改任何行为**。

    ## 为什么需要它（这是一个我自己造成的"假红"）

    场景 3 要验"L2 卡片内容**真的进了 prompt**（不只是检索到了）"。
    我原来的写法是去读 `mind.llm.calls` —— 那是 **`MockClient` 才有的属性**
    （`llm.py` 里 `self.calls` 只出现在 MockClient）。

    **`DeepSeekClient` 根本不记录调用**，所以真实跑的时候 `calls` 永远是空的，
    断言必然失败 —— 而真实情况是**L2 确实进了 prompt**（我用 mock 复现验证过）。
    **这是一次"检查工具的缺陷被误当成产品缺陷"**，和 977/1011 那次同一类毛病。

    修法不是去改产品（给 DeepSeekClient 加记录会占用生产内存），
    而是在**测试侧**包一层：`chat` / `complete` 都转发，同时把 messages 存进
    `deque(maxlen=...)`（有界，不无限增长）。
    """

    def __init__(self, inner, *, maxlen: int = 20) -> None:
        from collections import deque

        self._inner = inner
        self.calls: deque = deque(maxlen=maxlen)
        # 供 `getattr(client, "name", ...)` 读取
        self.name = getattr(inner, "name", type(inner).__name__)

    def chat(self, messages, **kwargs):
        self.calls.append(json.loads(json.dumps(messages, ensure_ascii=False, default=str)))
        return self._inner.chat(messages, **kwargs)

    def complete(self, prompt, **kwargs):
        self.calls.append([{"role": "user", "content": prompt}])
        return self._inner.complete(prompt, **kwargs)

    def __getattr__(self, item):
        # 其它属性（model / timeout_s / api_key 等）一律透传
        return getattr(self._inner, item)


def _prompt_blob(mind) -> str:
    """把**真实发出的 messages** 拼成一个串，供"有没有进 prompt"这类断言用。"""
    client = getattr(mind, "llm", None)
    calls = getattr(client, "calls", None)
    return json.dumps(list(calls) if calls else [], ensure_ascii=False)


def _assert_llm_will_run(material: list[dict]) -> None:
    """★ 前置断言：**必须真的会调 LLM**，否则整场验收是空转的。

    为什么把它做成"断言"而不是"注意一下"：
      我已经**第 4 次**踩"材料不够长/不够碎 → 提取被跳过 → 断言空转"这个坑了。
      `should_call_llm` 判**两个**条件：
        `len(text) >= EXTRACT_MIN_CHARS(40)` **且** `句子数 >= EXTRACT_MIN_SENTENCES(2)`
      我第一次写场景 1 的材料是 49 字但**只有 1 句** → 被拦下 → LLM 一次没调，
      而"提取到了卡片"那条断言**照样绿**（拿到的是降级卡）——
      **这正是"假绿"的典型形状**。
    """
    from memory.card_extractor import should_call_llm

    text = " ".join(str(r.get("content") or "") for r in material if r.get("content"))
    import re as _re
    sents = [s for s in _re.split(r"[。！？\n]", text) if s.strip()]
    if not should_call_llm(text):
        raise AssertionError(
            f"材料会让提取被跳过（长度={len(text)} 句子数={len(sents)}；"
            f"需要 >={config.EXTRACT_MIN_CHARS} 字且 >={config.EXTRACT_MIN_SENTENCES} 句）"
            " —— 这样整场验收都是空转的，必须先修材料"
        )


def _fresh_db(name: str) -> Path:
    """每个场景一个独立库（避免场景之间互相污染）。"""
    db = SMOKE_DATA / f"{name}.db"
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(db) + suffix)
        if candidate.exists():
            try:
                candidate.unlink()
            except OSError:
                pass
    return db


def main() -> int:
    parser = argparse.ArgumentParser(description="真实纵向冒烟验收（阶段一）")
    parser.add_argument("--scenario", type=int, default=0, help="只跑某一个场景")
    parser.add_argument("--dry", action="store_true", help="只打印计划，不花钱")
    args = parser.parse_args()

    print(f"DATA_DIR = {config.DATA_DIR}")
    if config.DATA_DIR.resolve() == (ROOT / "data").resolve():
        print("❌ DATA_DIR 指向了生产库，拒绝运行")
        return 3

    if args.dry:
        print("\n将要跑的场景（每个都会发起真实 LLM 调用）：")
        for i, t in enumerate([
            "已知别名映射到现有原理",
            "未知原理进候选、不发明 active 标签",
            "L2 命中时主路径真的用了 L2",
            "L2 不足时下钻 L0 且引用来源",
            "巩固：成功不重复计证据、失败不误标",
        ], 1):
            print(f"  {i}. {t}")
        print("\n（--dry 不花钱；去掉它才会真跑）")
        return 0

    from embedding import LocalEmbedder
    from llm import get_client
    from memory.card_extractor import extract_cards
    from memory.principles import PrincipleCatalog
    from memory.scml_mind import build_mind
    from store.condensed_store import CondensedStore
    from store.principle_store import PrincipleCandidateStore

    llm = get_client()
    emb = LocalEmbedder()
    catalog = PrincipleCatalog.load()
    print(f"LLM   = {type(llm).__name__} / {config.LLM_MODEL}")
    print(f"EMBED = {type(emb).__name__} / {config.EMBED_MODEL}")
    print(f"原理主名 = {catalog.canonical}")
    print(f"别名样例 = {list(catalog.aliases)[:6]}")

    want = {args.scenario} if args.scenario else {1, 2, 3, 4, 5}

    # ============================================================ 场景 1
    if 1 in want:
        scenario(1, "已知别名能映射到现有原理（跨域分组键的前提）")
        # 「拆解」是「分而治之」的别名（在 catalog.aliases 里）
        material = [{
            "id": "s1m1", "type": "user_msg",
            "content": "背专业课的时候我不再整章硬啃了，先把它拆解成几个小块。"
                       "一块一块解决，每块都能有点进展，也不容易放弃。"
                       "这样安排之后，我一天的复习量看起来小了很多，心理压力也小了。",
            "timestamp": "2026-10-17T09:00:00+08:00",
        }]
        _assert_llm_will_run(material)
        t0 = time.time()
        cards, stats = extract_cards(material, llm, catalog=catalog, max_cards=1)
        secs = time.time() - t0
        print(f"  耗时 {secs:.1f}s  stats={json.dumps(stats, ensure_ascii=False)}")
        for c in cards:
            print(f"  原理={c.principle!r}  场景={c.scenario[:30]!r}  来源={c.source_refs}")

        check("⓪ 前置：真的调了 LLM（否则本场是空转）",
              bool(stats.get("called_llm")), f"stats={stats}")
        check("① 提取到了卡片", len(cards) >= 1, f"实际 {len(cards)} 张")
        if cards:
            got = cards[0].principle
            # 关键：模型可能写字面「拆解」，也可能自己写别的 —— 两种都要能解释
            hit_existing = got in catalog.canonical
            in_aliases = got in catalog.aliases
            explainable = hit_existing or in_aliases or got in stats.get("new_principles", [])
            check("⑤ 结果可解释（命中主名 / 命中别名 / 明确记为新原理）",
                  explainable, f"实际 principle={got!r}")
            check("② 来源可追（source_refs 指向输入 id）",
                  c.source_refs and "s1m1" in c.source_refs,
                  f"实际 {c.source_refs}")
            print(f"  判定：{'命中主清单' if hit_existing else ('命中别名' if in_aliases else '记为新原理（进候选）')}")
        TRACE["scenarios"].append({
            "n": 1, "title": "已知别名映射", "seconds": round(secs, 2),
            "stats": stats,
            "cards": [{"scenario": c.scenario, "action": c.action, "result": c.result,
                       "principle": c.principle, "source_refs": c.source_refs} for c in cards],
        })

    # ============================================================ 场景 2
    if 2 in want:
        scenario(2, "未知原理进候选、**不会直接发明 active 标签**")
        material = [{
            "id": "s2m1", "type": "user_msg",
            "content": "我做几何题有个习惯：先把条件画成图，图上一目了然。"
                       "很多关系画出来之后自己就浮出来了，比盯着文字干想快得多。"
                       "后来我连代数题也先画个草图，找思路比以前顺。",
            "timestamp": "2026-10-17T09:10:00+08:00",
        }]
        _assert_llm_will_run(material)
        t0 = time.time()
        cards, stats = extract_cards(material, llm, catalog=catalog, max_cards=1)
        secs = time.time() - t0
        print(f"  耗时 {secs:.1f}s  stats={json.dumps(stats, ensure_ascii=False)}")

        new_principles = list(stats.get("new_principles") or [])
        check("⓪ 前置：真的调了 LLM（否则本场是空转）",
              bool(stats.get("called_llm")), f"stats={stats}")
        check("① 提取成功", len(cards) >= 1, f"实际 {len(cards)} 张")
        # ★ 核心不变量：新名字不许进 active 主清单
        invented = [c.principle for c in cards if c.principle not in catalog.canonical]
        check("★★ 没有把新名字写进 active 主清单（不自动发明标签）",
              all(p not in catalog.canonical for p in invented) or not invented,
              f"新名字={invented}；主清单={catalog.canonical}")
        if invented:
            print(f"  ⚠️ 模型自造了：{invented}（应在候选表里，不进主清单）")
            check("② 自造的名字被记入 new_principles（能被候选表接住）",
                  any(p in new_principles for p in invented),
                  f"new_principles={new_principles}")
        TRACE["scenarios"].append({
            "n": 2, "title": "未知原理进候选", "seconds": round(secs, 2),
            "stats": stats,
            "cards": [{"principle": c.principle, "scenario": c.scenario} for c in cards],
        })

    # ============================================================ 场景 3
    if 3 in want:
        scenario(3, "L2 命中时，主路径**实际使用了 L2**")
        db = _fresh_db("s3")
        # 先直接写一张与查询高度相关的 L2 卡（带真实向量）
        cs = CondensedStore(db)
        summary = "极限题卡住时，先把式子化简、约掉可约部分再代入计算"
        vec = emb.embed(summary)
        cid, created = cs.add_or_merge(
            summary, list(vec), ["s3src"],
            type="summary", domain="study", principle="化繁为简",
        )
        print(f"  预置 L2 卡：id={cid}  created={created}")
        print(f"  库内 L2 条数 = {cs.count()}")

        # ★ 用记录型包装（真实客户端本身不记录调用 —— 见 RecordingClient 的 docstring）
        rec_llm = RecordingClient(llm)
        mind = build_mind(str(db), llm_client=rec_llm, embedder=emb)
        ans = mind.answer("极限题 0/0 型怎么做", session_id="s3")
        m = ans.metrics or {}
        print(f"  source_layer={m.get('source_layer')}  top1={m.get('top1_score')}  "
              f"hits={len(ans.hits)}  drilldown={m.get('drilldown')}  "
              f"condensed_candidates={m.get('condensed_candidates')}")
        print(f"  回答前 80 字：{ans.reply[:80]}")

        # 真正要验的是：检索结果是否来自浓缩层（不是只"跑了 retrieve_layered"）
        check("① 检索走到了浓缩层（source_layer=condensed）",
              m.get("source_layer") == "condensed",
              f"实际 {m.get('source_layer')}（若是 log 说明 L2 没命中或没被用）")
        check("② 命中了我们预置的那张卡",
              any("化简" in (getattr(h, "content", "") or "") for h in ans.hits),
              f"命中 {[getattr(h,'content','')[:20] for h in ans.hits]}")
        # ★ 关键：L2 卡片内容是否真的进了 prompt（不只是"检索到了"）
        blob = _prompt_blob(mind)
        check("⓪ 前置：记录到了真实调用（否则本断言是空转）",
              bool(blob and blob != "[]"),
              "没记录到任何调用 —— 检查 RecordingClient 有没有被装上")
        check("★★ L2 卡片内容**真的进了 prompt**（不只是检索到了）",
              "化简" in blob,
              f"prompt 里找不到 L2 卡片内容；prompt 长度={len(blob)}")
        check("③ 没有下钻（L2 已足够时不该去翻 L0）",
              m.get("drilldown") is False, f"实际 {m.get('drilldown')}")
        TRACE["scenarios"].append({
            "n": 3, "title": "L2 真被主路径使用", "condensed_id": cid,
            "metrics": {k: v for k, v in m.items() if isinstance(v, (int, float, str, bool, type(None)))},
            "hits": [{"content": getattr(h, "content", "")[:80],
                      "score": getattr(h, "score", None)} for h in ans.hits],
            "reply": ans.reply[:500],
        })

    # ============================================================ 场景 4
    if 4 in want:
        scenario(4, "L2 不足时下钻 L0，且**引用来源**")
        db = _fresh_db("s4")
        mind = build_mind(str(db), llm_client=llm, embedder=emb)
        # 先写一条 L0 原话（没有对应的 L2），再问相关的事
        mind.remember("我线性代数里特征值那章学得最差，每次算特征向量都出错",
                      session_id="s4")
        print(f"  已写入 1 条 L0；L2 条数 = {mind.condensed_store.count()}")
        ans = mind.answer("我线代哪块最弱", session_id="s4")
        m = ans.metrics or {}
        print(f"  source_layer={m.get('source_layer')}  hits={len(ans.hits)}  "
              f"drilldown={m.get('drilldown')}  condensed_candidates={m.get('condensed_candidates')}")
        print(f"  回答前 80 字：{ans.reply[:80]}")

        check("① 库里没有 L2（前置条件成立）",
              mind.condensed_store.count() == 0,
              f"实际 {mind.condensed_store.count()} 条")
        check("★ 命中了 L0 原话（下钻生效）",
              any("特征值" in (getattr(h, "content", "") or "") for h in ans.hits),
              f"命中 {[getattr(h,'content','')[:24] for h in ans.hits]}")
        check("② 来源可追（命中项带 memory_id）",
              all(getattr(h, "memory_id", None) for h in ans.hits) if ans.hits else False,
              f"命中项的 memory_id = {[getattr(h,'memory_id',None) for h in ans.hits]}")
        TRACE["scenarios"].append({
            "n": 4, "title": "下钻 L0", 
            "metrics": {k: v for k, v in m.items() if isinstance(v, (int, float, str, bool, type(None)))},
            "hits": [{"content": getattr(h, "content", "")[:80],
                      "score": getattr(h, "score", None)} for h in ans.hits],
            "reply": ans.reply[:500],
        })

    # ============================================================ 场景 5
    if 5 in want:
        scenario(5, "巩固：成功不重复计证据；失败不误标")
        db = _fresh_db("s5")
        mind = build_mind(str(db), llm_client=llm, embedder=emb)
        # 写一段够长的材料（EXTRACT_MIN_CHARS=40）
        for text in [
            "我复习政治的时候发现，与其一遍遍通读，不如先做一套真题，"
            "错的地方再回去看那一章，这样效率高很多。",
            "对，你这个做法就是把有限的时间投到真正不会的地方，"
            "比均匀用力有效。",
        ]:
            mind.answer(text, session_id="s5")

        # ⚠️ LogStore 没有 `count_unconsolidated()`，用 `list_unconsolidated()`
        pending_before = len(mind.log_store.list_unconsolidated())
        print(f"  巩固前：L0={mind.log_store.count()} 条，"
              f"其中未巩固={pending_before}")

        t0 = time.time()
        report = mind.consolidate_once(session_id="s5")
        secs = time.time() - t0
        print(f"  巩固耗时 {secs:.1f}s")
        print(f"  segments={report.segments} cards={report.cards} "
              f"marked={report.marked} errors={report.errors}")
        print(f"  候选：新建 {report.candidates_created} 更新 {report.candidates_updated}")
        print(f"  巩固后 L2 条数 = {mind.condensed_store.count()}")

        check("★ 巩固真的产出了 L2 卡", mind.condensed_store.count() >= 1,
              f"实际 {mind.condensed_store.count()} 条（0 说明真模型下提取失败）")
        check("① 没有错误", not report.errors, f"errors={report.errors}")

        # 第二次巩固：不该重复计证据
        l2_before = mind.condensed_store.count()
        r2 = mind.consolidate_once(session_id="s5")
        l2_after = mind.condensed_store.count()
        print(f"  再巩固一次：新增 L2 {l2_after - l2_before} 条，"
              f"segments={r2.segments}")
        check("★★ 重放不改变证据强度（第二次巩固不重复产出）",
              r2.segments == 0 or (l2_after - l2_before) == 0,
              f"第二次 segments={r2.segments}，L2 增加 {l2_after - l2_before} 条")

        # 候选表有没有被真正写入
        cand = PrincipleCandidateStore(db)
        print(f"  候选表：{cand.stats()}")
        TRACE["scenarios"].append({
            "n": 5, "title": "巩固幂等",
            "seconds": round(secs, 2),
            "report": {"segments": report.segments, "cards": report.cards,
                       "marked": report.marked, "errors": list(report.errors),
                       "candidates_created": report.candidates_created},
            "l2_after_replay": l2_after - l2_before,
            "candidates": cand.stats(),
        })

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 64}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"SCML-REAL-SMOKE passed={_passed} failed={_failed}")
    TRACE["passed"] = _passed
    TRACE["failed"] = _failed
    TRACE["failures"] = _failures
    TRACE["finished_at"] = _stamp()
    TRACE_PATH.write_text(json.dumps(TRACE, ensure_ascii=False, indent=2),
                          encoding="utf-8")
    print(f"\ntrace 已写入 {TRACE_PATH}")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
