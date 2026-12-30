"""清理话题线里被错误抽进来的"实体"（维护脚本）。

## 为什么需要它

2026-10-26 真机 bug：用户把一份**英文审稿意见**的截图发过来，OCR 之后
`Overall assessment: Definite reject … Table 1 …` 里的**每个普通英文单词**
都被当成实体，写进了那条线的 `entities`。后果有两个：

1. 这句话"命中实体"→ 被归进了同一条旧线（而不是开新线）；
2. 那些垃圾词留在线上，**以后任何英文截图都会归进去**。

抽取规则已经收紧（只收像名字/型号/标识符的），但**已经写进去的垃圾要清掉**，
否则旧线还会继续吸。

## 用法

    python tools/clean_thread_entities.py            # 只看（默认 dry-run）
    python tools/clean_thread_entities.py --apply    # 真的写回去
    python tools/clean_thread_entities.py --db <path> --apply
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402
from memory.entity_extractor import _looks_like_name  # noqa: E402


def keep_entity(name: str) -> bool:
    """这条"实体"该不该留。

    ⚠️ 中文一律保留：中文实体没有"大小写/数字"这种形状可判，
    一刀切会把"示例人名"这种真人名也删掉（第一版就差点这么干）。
    只清理**英文方向**的噪声。
    """
    text = str(name or "").strip()
    if not text:
        return False
    if any(ord(ch) > 127 for ch in text):
        return True
    return _looks_like_name(text)


def main() -> int:
    force_utf8_stdout()
    parser = argparse.ArgumentParser(description="清理话题线里的垃圾实体")
    parser.add_argument("--db", default=str(ROOT / "data" / "users" / "default" / "store.db"))
    parser.add_argument("--apply", action="store_true", help="真的写回（默认只看）")
    args = parser.parse_args()

    from store.message_store import MessageStore

    store = MessageStore(args.db)
    chats = store.all_chat_ids()
    total_removed = 0
    touched = 0
    for chat_id in chats:
        for thread in store.list_threads(chat_id):
            entities = [str(e) for e in (thread.get("entities") or [])]
            kept = [e for e in entities if keep_entity(str(e))]
            removed = [e for e in entities if e not in kept]
            if not removed:
                continue
            touched += 1
            total_removed += len(removed)
            print(f"[{chat_id}] {str(thread.get('title'))[:18]:<20} "
                  f"去掉 {len(removed)} 个：{removed[:8]}")
            if args.apply:
                store.set_entities(str(thread["thread_id"]), kept)
    print(f"\n{'已写回' if args.apply else '（dry-run，没写）'}："
          f"{touched} 条线，共 {total_removed} 个垃圾实体")
    if not args.apply and touched:
        print("确认没问题后加 --apply 再跑一次。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
