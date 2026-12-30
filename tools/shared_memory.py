"""共享记忆的显式入口（手动写入/查看）。

## 为什么不做“自动把用户记忆提升为共享”

那会把甲的私事泄露给乙。共享库只接受**人工确认过的公共经验/人格底座**，
用户对话仍然只写各自私有库。

用法：

    python tools/shared_memory.py list
    python tools/shared_memory.py add "公共经验：先给结论，再解释" --domain study
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()


def _db_path(value: str | None) -> Path:
    import config

    if value:
        return Path(value)
    return Path(config.DATA_DIR) / "shared" / "store.db"


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    p_list = sub.add_parser("list")
    p_list.add_argument("--db", default=None)
    p_add = sub.add_parser("add")
    p_add.add_argument("summary")
    p_add.add_argument("--db", default=None)
    p_add.add_argument("--domain", default="other")
    p_add.add_argument("--importance", type=float, default=0.55)
    p_add.add_argument("--principle", default=None)
    args = parser.parse_args()

    from embedding import get_embedder
    from store.condensed_store import CondensedStore

    db = _db_path(args.db)
    store = CondensedStore(db)
    if args.command == "list":
        rows = store.list_all(include_rejected=True)
        for row in rows:
            print(f"{row['id']}  {row.get('domain')}  {row.get('summary')}")
        print(f"-- {len(rows)} 条，库：{db}")
        return 0

    embedder = get_embedder()
    cid = store.add(
        args.summary,
        list(embedder.embed(args.summary)),
        [],
        type="summary",
        domain=args.domain,
        importance=args.importance,
        principle=args.principle,
    )
    print(f"[OK] 写入共享库：{cid}  {db}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
