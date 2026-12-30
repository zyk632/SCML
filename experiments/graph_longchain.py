"""补充实验：**长链**下，图展开到底有没有增量？

## 为什么还要做这个

`graph_vs_vector.py` 的结果是：**无条件图展开是负收益** ——
查询"数学好难"时它硬把某公司线带进来（因为 `expand_by_graph` 从**当前主线**出发，
不管查询是什么）。

**但那个实验的链只有 3 条**，而 `top3` 恰好能覆盖整条链。
所以"展开没用"可能只是因为**链太短**。

这个实验把链拉长到 10 条，看：
- 向量 `top3` 能覆盖几步？（10 条里）
- 加上**定向展开**（从查询判定出的那条线展开）能覆盖几步？
- 加上**无条件展开**（从当前主线）会怎样？

## 定向展开 vs 无条件展开

    无条件：expand_by_graph(store, chat)            ← 永远从 active_thread
    定向  ：expand_by_graph(store, chat, anchor=某条线)  ← 先判断查询属于哪条

**"定向"才是第 42 节图设计该有的用法** —— 图是"进去之后看房间之间"，不是"随便进一间"。

只用本地嵌入，不调 LLM。
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

DATA = ROOT / "experiments" / "graph_longchain_data"
DATA.mkdir(parents=True, exist_ok=True)
os.environ["DATA_DIR"] = str(DATA)

NOW = datetime(2026, 10, 18, 20, 0, tzinfo=timezone.utc)

# 一条 10 步的长链（模拟用户从 8 月开始的一件持续的事）
CHAIN = [
    "8 月初我听说某公司有天才少年计划",
    "我去官网看了报名条件",
    "要求有机器人相关项目经验",
    "我开始补一个强化学习的项目",
    "项目做了一半，遇到环境配置问题",
    "环境终于配好了，跑通了第一个 demo",
    "把申请材料写完了",
    "上周把申请书发给某公司了",
    "某公司这周回复说让我补充项目文档",
    "我把项目文档提交了，还在等通知",
]

# 噪音（别的线）
NOISE = {
    "考研": ["我在复习数学", "线代还是不太会", "今天做了两套卷子"],
    "生活": ["中午吃了红烧肉", "外面下雨了", "室友打游戏到半夜",
             "打了三把排位全输了", "网购的鞋到了", "图书馆没座位"],
}


def main() -> int:
    from embedding import LocalEmbedder
    from memory.thread_graph import expand_by_graph
    from memory.memory_stream import MemoryStream
    from memory.retrieval import Retriever
    from store.log_store import LogStore
    from store.message_store import MessageStore

    emb = LocalEmbedder()

    db = DATA / "long.db"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db) + suffix)
        if p.exists():
            p.unlink()

    msgs = MessageStore(db)
    logs = LogStore(db)

    t_chain = msgs.create_thread("c", title="某公司申请", now=NOW)
    for i, text in enumerate(CHAIN):
        msgs.ingest(chat_id="c", text=text, platform_message_id=f"c{i}",
                    thread_id=t_chain, received_at=NOW + timedelta(hours=i))

    t_kaoyan = msgs.create_thread("c", title="考研", now=NOW)
    for i, text in enumerate(NOISE["考研"]):
        msgs.ingest(chat_id="c", text=text, platform_message_id=f"k{i}",
                    thread_id=t_kaoyan, received_at=NOW + timedelta(minutes=10 + i))

    t_life = msgs.create_thread("c", title="生活", now=NOW)
    for i, text in enumerate(NOISE["生活"]):
        msgs.ingest(chat_id="c", text=text, platform_message_id=f"l{i}",
                    thread_id=t_life, received_at=NOW + timedelta(minutes=30 + i))

    msgs.set_active_thread("c", t_chain)

    stream = MemoryStream(log_store=logs, embedder=emb)
    for i, text in enumerate(CHAIN):
        stream.write(text, "user_msg", session_id="s",
                     timestamp=(NOW + timedelta(hours=i)).isoformat(timespec="milliseconds"))
    for i, text in enumerate(NOISE["考研"]):
        stream.write(text, "user_msg", session_id="s",
                     timestamp=(NOW + timedelta(minutes=10 + i)).isoformat(timespec="milliseconds"))
    for i, text in enumerate(NOISE["生活"]):
        stream.write(text, "user_msg", session_id="s",
                     timestamp=(NOW + timedelta(minutes=30 + i)).isoformat(timespec="milliseconds"))

    retriever = Retriever(log_store=logs, embedder=emb)
    chain_set = set(CHAIN)

    print("=" * 78)
    print("长链（10 步）下，图展开有没有增量？")
    print("=" * 78)
    print(f"链共 {len(CHAIN)} 步；噪音 {sum(len(v) for v in NOISE.values())} 条")
    print()

    queries = [
        "某公司那个申请到哪一步了",
        "我上次说的某公司计划怎么样了",
        "数学好难",
    ]

    for query in queries:
        print("-" * 78)
        print(f"【查询】{query}")
        vec = retriever.retrieve(query, top_k=3)
        vec_texts = [str(h.get("content") or "") for h in vec]

        def stat(items):
            hit = sum(1 for x in items if x in chain_set)
            noise = sum(1 for x in items if x not in chain_set)
            return f"链 {hit}/10  噪音 {noise}"

        print(f"  ① 纯向量 top3                {stat(vec_texts)}")

        # 定向展开：从"查询命中最多的那条线"出发（模拟先判线再展开）
        from memory.entity_extractor import entity_names
        from memory.thread_router import Thread as RT, route as rroute

        rthreads = [RT(t["thread_id"], t.get("title") or "", frozenset(t["entities"]))
                    for t in msgs.list_threads("c")]
        decision = rroute(query, threads=rthreads,
                          active_thread_id=msgs.active_thread("c"))
        anchor = decision.thread_id or msgs.active_thread("c")

        # `expand_by_graph` 目前只支持从 active 展开，这里手工模拟"从 anchor 展开"
        anchor_msgs = msgs.messages_of_thread(anchor, newest_first=True, limit=10)
        directed = [m["text_raw"] for m in anchor_msgs]

        # 无条件展开（现状）：从当前主线
        uncond = [h.content for h in expand_by_graph(msgs, "c", max_radius=2,
                                                     max_threads=8, limit=20)]

        print(f"  ② 定向展开（anchor={decision.action}）  {stat(directed)}"
              f"  ← 共 {len(directed)} 条")
        print(f"  ③ 无条件展开（从当前主线）      {stat(uncond)}  ← 共 {len(uncond)} 条")
        print()
        print(f"  纯向量命中了哪几步：")
        for text in vec_texts:
            idx = CHAIN.index(text) + 1 if text in chain_set else None
            where = f"第 {idx} 步" if idx else "（不在链里）"
            print(f"    {where:<10} {text[:34]}")
        print()

    print("=" * 78)
    print("结论要点")
    print("=" * 78)
    print("· 『定向展开』= 先判断查询属于哪条线，再展开那条（图设计该有的用法）。")
    print("· 『无条件展开』= 永远从当前主线展开（我们现在的实现）。")
    print("· 如果无条件展开在『数学好难』这类查询上带出某公司，说明它**该定向**。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
