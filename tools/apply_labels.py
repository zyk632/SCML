"""把子智能体/外部产出的标注写进待标表（2026-11-08）。

## 用途

`tools/coverage_audit.py fill` 是"人一行行敲"用的；
这个脚本是"一批文件已经标好"时用的：读 `labels*.tsv`，校验后写进主表。

## 输入格式（与 rubric 一致）

无表头，每行 5 列，Tab 分隔：

    序号 \t 行为 \t 色彩 \t 强度 \t 备注

- 行为：回答 / 陈述 / 提问 / 骂 / 拒绝 / 收尾 / 短应 / NONE
- 色彩：平淡 / 喜 / 怒 / 哀 / 惧 / 好奇 / 疑惑 / 害羞
- 强度：轻 / 中 / 强（平淡留空）

## 用法

    python tools/apply_labels.py data/audit/label_job/labels1.tsv ...
    python tools/apply_labels.py --overwrite data/audit/label_job/labels_v2_*.tsv   # 重标时覆盖
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.coverage_audit import (  # noqa: E402
    ACTS, COLORS, DEFAULT_LEVEL, FIELDS, LEVELS, _read, _write, split_colors,
)

SHEET = Path(__file__).resolve().parent.parent / "data" / "audit" / "coverage_200.tsv"


def parse_rows(path: Path) -> list[tuple[str, str, str, str, str]]:
    out: list[tuple[str, str, str, str, str]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 4:
            print(f"[!] {path.name}:{number} 列数不足（{len(parts)}）：{line[:60]}")
            continue
        idx, act, color = parts[0].strip(), parts[1].strip(), parts[2].strip()
        # 两种格式：
        #   旧 5 列：idx act color level note
        #   新 7 列：idx act color color2 level trigger note
        if len(parts) >= 7:
            color2, level, trigger, note = parts[3].strip(), parts[4].strip(), parts[5].strip(), parts[6].strip()
        else:
            color2, trigger = "", ""
            level = parts[3].strip()
            note = parts[4].strip() if len(parts) > 4 else ""
        out.append((idx, act, color, color2, level, note, trigger))
    return out


def main(argv: list[str]) -> int:
    overwrite = "--overwrite" in argv
    argv = [item for item in argv if item != "--overwrite"]
    if not argv:
        print(__doc__)
        return 1

    rows = _read(SHEET)
    by_idx = {str(row["idx"]): row for row in rows}

    total = applied = 0
    problems: list[str] = []
    for name in argv:
        path = Path(name)
        if not path.is_file():
            print(f"[!] 找不到 {path}")
            continue
        for idx, act, color, color2, level, note, trigger in parse_rows(path):
            total += 1
            row = by_idx.get(idx)
            if row is None:
                problems.append(f"没有第 {idx} 行")
                continue
            if str(row.get("act") or "").strip() and not overwrite:
                problems.append(f"第 {idx} 行已经标过（保留原样，不覆盖）")
                continue
            if act != "NONE" and act not in ACTS:
                problems.append(f"第 {idx} 行行为不认识：{act}")
                continue
            dominant, weights = split_colors(color)
            if not dominant:
                problems.append(f"第 {idx} 行色彩不认识：{color}")
                continue
            if color2 and color2 not in COLORS:
                problems.append(f"第 {idx} 行次色彩不认识：{color2}")
                continue
            if dominant == "平淡":
                level = ""
            elif level not in LEVELS:
                level = DEFAULT_LEVEL
            row["act"], row["color"], row["color2"] = act, dominant, color2
            row["level"], row["trigger"] = level, trigger
            row["note"] = note
            row["by"] = "ai"
            applied += 1

    _write(SHEET, rows)
    done = sum(1 for row in rows if str(row.get("act") or "").strip())
    print(f"读取 {total} 条，写入 {applied} 条；进度 {done}/{len(rows)}")
    if problems:
        print(f"\n有 {len(problems)} 条没写进去：")
        for item in problems[:20]:
            print(f"  - {item}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
