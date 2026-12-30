"""把库里已有的"助手风格卡"补打标记（一次性/可重复跑）。

```bash
python tools/flag_style_cards.py            # 只看（dry-run）
python tools/flag_style_cards.py --apply    # 真打标记
```

## 为什么需要

`memory/persona_guard.py` 在**写卡时**就会打 `assistant_style`，
但库里已经有历史卡（2026-10-27 实测：76 张里 8 张是"助手如何自嘲/如何调整语气"）。
不补标记的话，这些旧卡在检索里仍然是全权 —— 人格照样固化。

## 它做什么

1. 遍历某租户库里的全部 L2 卡；
2. 用**确定性规则**（不调模型）判断是不是风格卡；
3. `--apply` 时给 `meta.assistant_style` 打标（之后检索按权重降权）。

不会删卡、不会改正文 —— **可逆**（把 meta 里的键去掉即可）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="给已有的助手风格卡打标记")
    parser.add_argument("--db", default=None, help="库路径（默认默认用户的 store.db）")
    parser.add_argument("--apply", action="store_true", help="真的写库（默认只看）")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    import config
    from memory.persona_guard import looks_like_assistant_style
    from store.condensed_store import CondensedStore

    from store.paths import tenant_db

    db = Path(args.db) if args.db else tenant_db("default")
    from memory.persona_guard import should_flag_card
    from store.log_store import LogStore

    store = CondensedStore(db)
    log_store = LogStore(db)
    cards = store.list_all(include_rejected=True)
    hits = []
    for card in cards:
        text = f"{card.get('summary') or ''} {card.get('principle') or ''}"
        kinds = []
        for ref in (card.get("source_refs") or []):
            record = log_store.get(str(ref).split(":")[-1])
            if record:
                kinds.append(str(record.get("type") or ""))
        if should_flag_card(str(card.get("domain") or ""), text, kinds):
            hits.append(card)

    changed = 0
    if args.apply:
        for card in hits:
            if (card.get("meta") or {}).get("assistant_style"):
                continue
            if store.set_meta_flag(str(card["id"]), "assistant_style", True):
                changed += 1

    payload = {
        "db": str(db),
        "cards": len(cards),
        "style_cards": len(hits),
        "changed": changed,
        "applied": bool(args.apply),
        "samples": [
            {"id": str(card["id"]),
             "summary": str(card.get("summary") or "")[:70]}
            for card in hits[:8]
        ],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"库：{db}")
    print(f"共 {len(cards)} 张卡，判定为「助手风格卡」{len(hits)} 张")
    for item in payload["samples"]:
        print(f"  - {item['summary']}")
    if args.apply:
        print(f"[OK] 已打标记 {changed} 张（检索时按 RETRIEVAL_STYLE_CARD_WEIGHT 降权）")
    else:
        print("（这是预览。加 --apply 才会写库）")
    return 0


if __name__ == "__main__":
    force_utf8_stdout()
    sys.exit(main())
