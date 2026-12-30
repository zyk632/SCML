"""从浓缩记录**顺着 `source_refs` 翻回原始记录**（T2.6 的"溯源"那一半）。

## 为什么需要它（和"下钻"不是一回事）

`retrieve_layered` 原来的下钻是：

```
L2 分数不够 → 拿 query **再查一遍 L0 全表**（向量检索）
```

那叫"**再查一遍**"，不叫"**溯源**"。区别在于：

| | 依据 | 能不能说清"这条结论从哪来" |
|---|---|---|
| 再查一遍 | 向量像不像 query | ❌ 说不清 |
| **溯源** | 巩固时记下的 `source_refs` | ✅ 精确到具体几条原话 |

**`source_refs` 是巩固时写进去的**（`card.source_refs`）——
它记录的就是"这张卡是从哪几条原始记忆里总结出来的"。**那才是真正的来源。**

## 这个模块只做一件事

```
一条 L2 记录（带 source_refs） → 它对应的原始 L0 记录
```

**不做**：向量检索（那是 `Retrieval` 的事）、排序（按 source_refs 的顺序就够了，
因为那个顺序是"材料被读进去的顺序"）。

## 边界

- `source_refs` 为空 / 坏掉 → 返回空列表（让调用方退回"再查一遍"）
- 某个 id 在 L0 里找不到（被删了？）→ **跳过它，但要如实报告缺了哪些**
  （不许静默少几条 —— 那是"以为找到了全部来源"的假象）
"""

from __future__ import annotations

import json
from typing import Any

# 报告的键名（调用方据此判断"要不要退回向量下钻"）
KEY_RECORDS = "records"
KEY_MISSING = "missing"
KEY_REFS = "refs"


def source_ids(condensed: dict[str, Any]) -> list[str]:
    """从一条浓缩记录里取出 `source_refs`（**容错**：字符串/列表/坏 JSON 都吃）。

    为什么容错：`source_refs` 在库里是 TEXT（JSON 数组），但有的调用方
    可能已经把它解析成 list 了。两种都要能处理。
    """
    raw = condensed.get("source_refs")
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw if x]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return []
        if isinstance(data, list):
            return [str(x) for x in data if x]
    return []


def trace_sources(
    condensed: dict[str, Any],
    log_store: Any,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """顺着一条浓缩记录的 `source_refs` 取回原始记录。

    返回：
        {"records": [...], "missing": [...], "refs": [...]}

        · `records` 按 `source_refs` 的**原顺序**（那是材料被读进去的顺序）
        · `missing` 是"提到了但找不到"的 id —— **不许静默丢**
        · `refs` 是原始 id 列表（便于调用方核对数量）

    **永不抛异常**（`log_store` 坏掉就返回空 + 把 refs 都记进 missing）。
    """
    refs = source_ids(condensed)
    if not refs:
        return {KEY_RECORDS: [], KEY_MISSING: [], KEY_REFS: []}
    if limit is not None and limit > 0:
        refs = refs[:limit]

    records: list[dict[str, Any]] = []
    missing: list[str] = []
    for ref in refs:
        try:
            row = log_store.get(ref)
        except Exception:  # noqa: BLE001 —— 单条查不到不该毁掉整次溯源
            row = None
        if row is None:
            missing.append(ref)
            continue
        records.append(dict(row))
    return {KEY_RECORDS: records, KEY_MISSING: missing, KEY_REFS: refs}


def trace_from_hits(
    condensed_hits: list[dict[str, Any]],
    log_store: Any,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """批量版：把多条浓缩记录的来源合并去重。

    用途：`retrieve_layered` 命中多条 L2 时，一次把它们的原文都取回来。

    **顺序**：按"命中顺序 + 各自的 source_refs 顺序"，并去重
    （同一句原话可能被两张卡引用，不该重复注入）。
    """
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    missing: list[str] = []
    all_refs: list[str] = []

    for hit in condensed_hits:
        result = trace_sources(hit, log_store, limit=limit)
        all_refs.extend(result[KEY_REFS])
        missing.extend(result[KEY_MISSING])
        for record in result[KEY_RECORDS]:
            rid = str(record.get("id") or "")
            if rid and rid in seen:
                continue
            if rid:
                seen.add(rid)
            merged.append(record)

    return {
        KEY_RECORDS: merged,
        KEY_MISSING: missing,
        KEY_REFS: all_refs,
    }
