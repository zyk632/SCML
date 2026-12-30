"""真实纵向冒烟（阶段一）—— 先探路，确认接口与真实输出形状。

为什么先探路（而不是直接写完整验收脚本）：
    评审（`docs/审查/审查与建议_2026-10-16/03`）要求"用一次小规模真实模型纵向验收
    替代继续堆 mock 断言"。而真实模型的**输出形状我没见过** ——
    直接写"断言真实输出必须是什么"就是猜，而猜出来的断言本身就是假的
    （本项目已出过 5 次"假绿"，全部是这个毛病）。

所以这个脚本只做一件事：**花最小的钱，把真实形状打出来**。
    · 真实 LLM 调用 1~2 次（挑最关键的：卡片提取，因为它是 L2 的入口）
    · 真实嵌入（本地，不花钱）
    · 完整 trace 落盘，供人工看

跑法：
    python experiments/real_smoke_probe.py

⚠️ 它会**花钱**（约几厘钱），而且**不写生产库**（用独立 DATA_DIR）。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ★ 必须在 import config 之前设 DATA_DIR —— 否则会写进生产库。
#   这是我犯过的错（错写成 SCML_DATA_DIR），那次误写了 4 条进生产库。
SMOKE_DIR = ROOT / "experiments" / "real_smoke_data"
SMOKE_DIR.mkdir(parents=True, exist_ok=True)
import os  # noqa: E402

os.environ["DATA_DIR"] = str(SMOKE_DIR)

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

import config  # noqa: E402


def line(title: str) -> None:
    print(f"\n{'=' * 62}\n{title}\n{'=' * 62}")


def main() -> int:
    print(f"DATA_DIR = {config.DATA_DIR}")
    print(f"（确认它在 experiments/ 下、不是生产库 {ROOT / 'data'}）")

    from embedding import LocalEmbedder
    from llm import get_client

    line("0. 后端确认")
    llm = get_client()
    print(f"LLM   : {type(llm).__name__} / model={config.LLM_MODEL}")
    emb = LocalEmbedder()
    print(f"EMBED : {type(emb).__name__} / model={config.EMBED_MODEL}")
    print("⚠️ 下面会发起真实调用，产生费用")

    # ------------------------------------------------------------ 真实调用 1
    line("1. 真实卡片提取（L2 的入口）—— 看真实输出形状")

    from memory.card_extractor import _build_system_prompt, extract_cards
    from memory.principles import PrincipleCatalog

    catalog = PrincipleCatalog.load()
    print(f"原理清单：主名 {catalog.canonical}")

    material = [
        {
            "id": "m1",
            "type": "user_msg",
            "content": "我高数一直不行，尤其是极限那部分，每次看到 0/0 就卡住。"
                       "后来我改成先把式子化简，能约分的约掉再算，就顺多了。",
            "timestamp": "2026-10-17T10:00:00+08:00",
        },
        {
            "id": "m2",
            "type": "assistant_msg",
            "content": "你这个做法抓到了关键：先化简再求极限，能避开很多直接代入的坑。",
            "timestamp": "2026-10-17T10:00:05+08:00",
        },
    ]

    t0 = time.time()
    try:
        # ⚠️ 真实签名：`extract_cards(material, llm_client, *, from_level, cache, max_cards, catalog)`
        #    没有 `embedder` 参数（我第一版写错了，脚本报 TypeError）。
        cards, stats = extract_cards(
            material, llm, catalog=catalog, max_cards=2,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 提取失败：{type(exc).__name__}: {exc}")
        return 2
    elapsed = time.time() - t0

    print(f"\n耗时 {elapsed:.1f} 秒")
    print(f"提取到 {len(cards)} 张卡")
    print(f"stats = {json.dumps(stats, ensure_ascii=False, default=str)}")
    print()
    if cards:
        for i, card in enumerate(cards, 1):
            print(f"--- 卡 {i} ---")
            print(f"  场景   : {getattr(card, 'scenario', None)}")
            print(f"  行动   : {getattr(card, 'action', None)}")
            print(f"  结果   : {getattr(card, 'result', None)}")
            print(f"  原理   : {getattr(card, 'principle', None)}")
            print(f"  路径   : {getattr(card, 'extraction_path', None)}")
            print(f"  降级   : {getattr(card, 'degraded', None)}")
            print(f"  来源   : {getattr(card, 'source_refs', None)}")
    else:
        print("⚠️ 一张卡都没提取出来 —— 真实模型没按格式输出？")
        print("   这正是探路要发现的：mock 回调总是返回正确格式，真模型不一定。")

    # ------------------------------------------------------------ 真实调用 2
    line("2. 真实对话回答（看回答形状 + token/缓存）")

    from memory.scml_mind import build_mind

    mind = build_mind(llm_client=llm, embedder=emb)
    t0 = time.time()
    ans = mind.answer("我高数极限老是卡在 0/0，有什么办法吗", session_id="smoke-1")
    elapsed = time.time() - t0

    print(f"耗时 {elapsed:.1f} 秒")
    print(f"回答（前 200 字）：\n  {ans.reply[:200]}")
    print(f"\n命中 {len(ans.hits)} 条记忆")
    for hit in ans.hits[:3]:
        print(f"  · {getattr(hit, 'content', '')[:50]}  (score={getattr(hit, 'score', '?')})")
    m = ans.metrics or {}
    print(f"\nmetrics 关键项：")
    for key in ("llm_calls", "token_usage", "cache_hit_tokens", "cache_miss_tokens",
                "cache_hit_rate", "source_layer", "hits_count", "top1_score",
                "drilldown", "query_domain", "latency_ms"):
        if key in m:
            print(f"  {key} = {m[key]}")

    # ------------------------------------------------------------ trace 落盘
    line("3. trace 落盘（供人工看）")
    trace = {
        "data_dir": str(config.DATA_DIR),
        "llm_model": config.LLM_MODEL,
        "embed_model": config.EMBED_MODEL,
        "cards": [
            {k: getattr(c, k, None) for k in
             ("scenario", "action", "result", "principle", "extraction_path", "degraded", "source_refs")}
            for c in cards
        ],
        "extract_stats": stats,
        "extract_seconds": round(elapsed, 2),
        "answer": {
            "reply": ans.reply,
            "hits": [
                {"content": getattr(h, "content", ""), "score": getattr(h, "score", None),
                 "when_text": getattr(h, "when_text", None)}
                for h in ans.hits
            ],
            "metrics": {k: v for k, v in (ans.metrics or {}).items()
                        if isinstance(v, (int, float, str, bool, type(None)))},
        },
    }
    out = Path(__file__).resolve().parent / "real_smoke_probe.json"
    out.write_text(json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
