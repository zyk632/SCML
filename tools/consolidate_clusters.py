"""手动跑一次跨会话聚类巩固（T2.2）。

用法：

    python tools/consolidate_clusters.py
    python tools/consolidate_clusters.py --user default --dry-run

它做的是：把**不同会话**里语义相近、还没巩固的记录聚成簇，
再按簇交给巩固器提取经验卡。不会删除任何 L0 原文。

⚠️ 现在是**手动入口**。自动调度没接：窗口内提取会先消费 pending，
自动先聚类可能把另一个还在聊的会话的半段材料提前总结。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    force_utf8_stdout()
    parser = argparse.ArgumentParser(description="SCML 跨会话聚类巩固（T2.2）")
    parser.add_argument("--user", default="default", help="用户目录（data/users/<user>）")
    parser.add_argument(
        "--db", default=None,
        help="库路径（默认 data/users/<user>/store.db）",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="只看会聚成什么、会写什么，不落库、不标记",
    )
    parser.add_argument(
        "--backend", default="auto", choices=["auto", "sklearn", "greedy"],
        help="聚类后端；auto = 有 sklearn 就用，否则贪心",
    )
    args = parser.parse_args(argv)

    safe = "".join(ch for ch in (args.user or "default") if ch.isalnum() or ch in "-_")
    db = Path(args.db) if args.db else ROOT / "data" / "users" / (safe or "default") / "store.db"
    if not db.is_file():
        print(f"[x] 找不到库：{db}")
        print("    先启动过一次服务，或确认 --user / --db。")
        return 2

    # 延迟导入：避免 --help 也去加载嵌入模型
    from embedding import get_embedder
    from llm import get_client
    from memory.scml_mind import build_mind

    print(f"[i] 库：{db}")
    print("[i] 正在加载嵌入模型 / 构建记忆层……")
    mind = build_mind(str(db), llm_client=get_client(), embedder=get_embedder())
    print(f"[i] 聚类后端：{args.backend}")
    report = mind.consolidate_clusters_once(
        mark=not args.dry_run, backend=args.backend
    )
    print(report.summary())
    if args.dry_run:
        print("[i] dry-run：没有写库、没有标记。")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
