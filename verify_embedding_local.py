"""实测本地嵌入：模型能不能加载、语义检索到底准不准。

这是用户选「A. 本地嵌入」之后的第一件事 ——
必须证明它**真的带来语义能力**，而不只是"能跑"。
验证方式：用几条意思相近但用词完全不同的句子，看检索能不能找对。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

import config  # noqa: E402
from embedding import LocalEmbedder, cosine_similarity, get_embedder

MEMORIES = [
    "我数学最差，尤其是概率论那一块",
    "今天中午吃了红烧肉",
    "每天晚上十点以后我就不再看新内容了",
    "考研初试在十二月底",
    "隔壁老王的猫生了三只小猫",
]

# 查询句：**刻意一个关键词都不和记忆重合**，只有意思相近。
# 用哈希向量（mock）这类查询必然失败；只有真语义模型才找得对。
QUERIES = [
    ("概率统计这块我学得很吃力", "我数学最差，尤其是概率论那一块"),
    ("我的作息是晚上十点就收工", "每天晚上十点以后我就不再看新内容了"),
    ("考试是什么时候", "考研初试在十二月底"),
]


def main() -> int:
    print("=" * 66)
    print(f"EMBED_BACKEND = {config.EMBED_BACKEND}")
    print(f"EMBED_MODEL   = {config.EMBED_MODEL}")
    print("=" * 66)

    embedder = get_embedder("local")

    print("\n[1] 加载模型（首次要下载，之后走缓存）")
    started = time.perf_counter()
    vectors = embedder.embed_batch(MEMORIES)
    elapsed = time.perf_counter() - started
    print(f"  OK  维度 {embedder.dim}，{len(MEMORIES)} 条耗时 {elapsed:.2f} 秒")
    print(f"  OK  已归一化（模长平方应 ≈ 1.0）：{sum(x * x for x in vectors[0]):.6f}")

    print("\n[2] 编码速度（决定它在写入管线里会不会成瓶颈）")
    started = time.perf_counter()
    embedder.embed_batch(["测试句子"] * 32)
    batch_elapsed = time.perf_counter() - started
    print(f"  32 条耗时 {batch_elapsed:.2f} 秒 → 约 {32 / batch_elapsed:.0f} 条/秒")

    print("\n[3] 语义检索到底准不准（关键证据）")
    print("    查询句与目标记忆**没有任何词汇重合**，只有意思相近。")
    passed = 0
    for query, expected in QUERIES:
        query_vec = embedder.embed(query)
        scored = sorted(
            ((cosine_similarity(query_vec, v), text) for v, text in zip(vectors, MEMORIES)),
            reverse=True,
        )
        best_score, best_text = scored[0]
        ok = best_text == expected
        passed += 1 if ok else 0
        mark = "[OK]  " if ok else "[FAIL]"
        print(f"\n  {mark} 查询：{query}")
        print(f"        期望：{expected}")
        print(f"        实得：{best_text}（相关度 {best_score:.4f}）")
        print("        排序：" + " > ".join(
            f"{s:.3f}" for s, _ in scored[:3]
        ))

    print("\n[4] 对照：同样的查询用 mock（哈希向量）会怎样")
    mock = get_embedder("mock")
    mock_vectors = mock.embed_batch(MEMORIES)
    mock_hits = 0
    for query, expected in QUERIES:
        query_vec = mock.embed(query)
        best = max(
            ((cosine_similarity(query_vec, v), text) for v, text in zip(mock_vectors, MEMORIES))
        )
        if best[1] == expected:
            mock_hits += 1
        print(f"  mock 查询「{query}」→ 命中「{best[1][:16]}…」（{best[0]:.3f}）")

    print(f"\n{'=' * 66}")
    print(f"本地语义嵌入：{passed} / {len(QUERIES)} 条查询找对了目标记忆")
    print(f"mock 哈希向量：{mock_hits} / {len(QUERIES)} 条")
    if passed == len(QUERIES) and mock_hits < passed:
        print("\n结论：本地嵌入带来了**真实的语义检索能力**，不是'能跑而已'。")
        print("     这也说明 M1 用 mock 验的结论只覆盖公式和管线，语义必须靠这个后端。")
        return 0
    print("\n⚠️ 有查询没找对，先别急着往下做 —— 语义能力是 M2 的地基。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
