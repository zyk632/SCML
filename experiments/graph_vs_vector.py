"""对照实验：**图展开到底补了什么**？（纯向量 vs 图展开 vs 合并）

## 为什么要做这个实验

第 42 节的图设计做了很久，但**它到底补了什么**一直没被验证。
而且直接改生产检索有风险：现在已经有一个"时间衰减"，
再加"拓扑衰减"就是**两个衰减因子叠加**，没人能解释它为什么这么排。

所以先做**离线对照**：

```
纯向量检索  vs  图展开  vs  合并
```

## 这个实验要证的具体命题

用户问 **"某公司那个申请到哪一步了"** —— 这种问题需要的**不是一条记忆，是一整条链**：

```
[准备材料]  →  [发了申请]  →  [等回复]
                 ↑ 向量检索大概只命中这一条（cos 最高）
```

**图的价值就在这里**：它能把同一条线的**其他步骤**也带进来。
纯向量做不到 —— 因为它按"这句话和查询像不像"排，
而"准备材料"和"到哪一步了"并不像。

## 指标

    chain_recall   这条线里的 N 条，召回了几个（**这是核心指标**）
    noise          召回的里面，有多少条**不属于这条线**
    tokens         大概占多少字

只用本地嵌入，不调 LLM。
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

import os  # noqa: E402

DATA = ROOT / "experiments" / "graph_vs_vector_data"
DATA.mkdir(parents=True, exist_ok=True)
os.environ["DATA_DIR"] = str(DATA)

NOW = datetime(2026, 10, 18, 20, 0, tzinfo=timezone.utc)


def main() -> int:
    from embedding import LocalEmbedder
    from memory.thread_graph import expand_by_graph, render_graph
    from store.log_store import LogStore
    from store.message_store import MessageStore
    from memory.memory_stream import MemoryStream
    from memory.retrieval import Retriever

    emb = LocalEmbedder()

    # ---- 造库 ------------------------------------------------------------
    db = DATA / "exp.db"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db) + suffix)
        if p.exists():
            p.unlink()

    msgs = MessageStore(db)
    logs = LogStore(db)

    # 主线：某公司申请（3 步）
    t_yushu = msgs.create_thread("c", title="某公司申请", now=NOW)
    chain = [
        "我打算申请某公司的天才少年计划，正在准备材料",
        "我刚把申请书发给某公司了",
        "某公司还没回我，在等结果",
    ]
    for i, text in enumerate(chain):
        msgs.ingest(chat_id="c", text=text, platform_message_id=f"y{i}",
                    thread_id=t_yushu, received_at=NOW + timedelta(minutes=i))

    # ---- 噪音：27 条无关的生活琐事（**必须够多**，否则 top-k 会等于全库） ----
    #
    # ⚠️ 第一版只造了 6 条消息，`top5` 几乎等于全库 → 链召回 3/3，
    #    **完全看不出差异**。这是实验设计错误（库太小），不是方案的问题。
    NOISE_TEXTS = [
        "中午吃了红烧肉", "晚上食堂人好多", "今天不想吃饭", "买了杯奶茶", "室友煮了面",
        "外面下雨了", "今天好冷", "天气预报说明天晴",
        "室友打游戏到半夜", "隔壁宿舍好吵", "宿管查寝了", "室友借我充电器",
        "打了三把排位全输了", "这个游戏平衡性太差", "周末想开黑", "新赛季皮肤好看",
        "今天跑了五公里", "膝盖有点疼", "操场人太多",
        "网购的鞋到了", "快递放驿站了", "这个键盘手感不错", "退了一件衣服",
        "图书馆没座位", "手机快没电了", "地铁太挤", "头发该剪了",
    ]
    t_misc = msgs.create_thread("c", title="生活琐事", now=NOW)
    noise_messages = []
    for i, text in enumerate(NOISE_TEXTS):
        noise_messages.append(text)
        msgs.ingest(chat_id="c", text=text, platform_message_id=f"n{i}",
                    thread_id=t_misc,
                    received_at=NOW + timedelta(minutes=30 + i))

    # 支线：考研（2 条）
    t_kaoyan = msgs.create_thread("c", title="考研", now=NOW)
    for i, text in enumerate(["我在复习数学", "线代还是不太会"]):
        noise_messages.append(text)
        msgs.ingest(chat_id="c", text=text, platform_message_id=f"k{i}",
                    thread_id=t_kaoyan, received_at=NOW + timedelta(minutes=10 + i))

    msgs.set_active_thread("c", t_yushu)

    # 同时写进 LogStore（向量检索用）
    stream = MemoryStream(log_store=logs, embedder=emb)
    for i, text in enumerate(chain):
        stream.write(text, "user_msg", session_id="s",
                     timestamp=(NOW + timedelta(minutes=i)).isoformat(timespec="milliseconds"))
    for i, text in enumerate(NOISE_TEXTS):
        stream.write(text, "user_msg", session_id="s",
                     timestamp=(NOW + timedelta(minutes=30 + i)).isoformat(timespec="milliseconds"))
    for i, text in enumerate(["我在复习数学", "线代还是不太会"]):
        stream.write(text, "user_msg", session_id="s",
                     timestamp=(NOW + timedelta(minutes=10 + i)).isoformat(timespec="milliseconds"))

    # ---- 查询 ------------------------------------------------------------
    queries = [
        ("某公司那个申请到哪一步了", "问进展 —— 需要整条链"),
        ("我上次说的某公司计划怎么样了", "带指代 —— 需要整条链"),
        ("数学好难", "只和考研有关，不该带出某公司"),
    ]

    retriever = Retriever(log_store=logs, embedder=emb)
    chain_set = set(chain)

    print("=" * 78)
    print("图展开 vs 纯向量：谁更能把「同一条链」带回来？")
    print("=" * 78)
    print(f"主线「某公司申请」的链（{len(chain)} 条）：")
    for i, text in enumerate(chain, 1):
        print(f"  {i}. {text}")
    print()

    for query, note in queries:
        print("-" * 78)
        print(f"【查询】{query}")
        print(f"  意图：{note}")
        print()

        # ① 纯向量
        vec_hits = retriever.retrieve(query, top_k=3)
        vec_texts = [str(h.get("content") or "") for h in vec_hits]

        # ② 图展开（半径 2）
        graph_hits = expand_by_graph(msgs, "c", max_radius=2, max_threads=8, limit=20)
        graph_texts = [h.content for h in graph_hits]

        # ③ 合并（向量优先，图补充，去重）
        merged: list[str] = []
        for text in vec_texts + graph_texts:
            if text and text not in merged:
                merged.append(text)

        def chain_recall(items: list[str]) -> str:
            got = sum(1 for x in items if x in chain_set)
            return f"{got}/{len(chain)}"

        def noise(items: list[str]) -> str:
            bad = sum(1 for x in items if x and x not in chain_set)
            return f"{bad}/{len(items)}"

        print(f"  ① 纯向量 top3   链召回 {chain_recall(vec_texts):<6} 噪音 {noise(vec_texts):<6}")
        for text in vec_texts:
            mark = "✓" if text in chain_set else " "
            print(f"       {mark} {text[:34]}")
        print()
        print(f"  ② 图展开(半径2) 链召回 {chain_recall(graph_texts):<6} 噪音 {noise(graph_texts):<6}")
        for hit in graph_hits:
            mark = "✓" if hit.content in chain_set else " "
            print(f"       {mark} d={hit.distance} {hit.content[:30]}")
        print()
        print(f"  ③ 合并          链召回 {chain_recall(merged):<6} 噪音 {noise(merged):<6}")
        print(f"       共 {len(merged)} 条")
        print()

    print("=" * 78)
    print("怎么读这个结果")
    print("=" * 78)
    print("· 『链召回』是核心：问『到哪一步了』需要的是**整条链**，不是一条。")
    print("· 纯向量的链召回通常只有 1/N —— 它按『像不像』排，")
    print("  而『准备材料』和『到哪一步了』并不像。")
    print("· 图展开能把同一条线的其他步骤带回来，但它也会带噪音（同一工作集里的别的线）。")
    print("· **合并 > 两者各取一半** 才说明『图补了向量漏掉的』。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
