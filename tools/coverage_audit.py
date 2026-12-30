"""动作覆盖审计：采样要标的轮次 + 统计标注结果（2026-11-06 第五版）。

## 三根轴：行为 × 色彩 × 强度

用户逐轮收敛出来的结论（2026-11-06）：

1. 那些标签不是原子，而是 **行为 × 情绪** 的组合（回答=回答+平淡、追问=提问+好奇、
   接梗=陈述+乐、贫嘴=骂+乐、怼回=骂+怒…）；
2. **"露情绪"和"谈自己"不是独立行为** —— 它们就是"陈述 + 某种情绪"；
3. **"收尾"必须从陈述里分出来**（"先这样，我去忙"和"我讲个看法"不是一回事）；
4. **"回答"要和"陈述"分开**（回答是被问之后的应答，陈述是自己起的话头）；
5. 情绪要**分程度**：轻度的喜是"有点高兴"，强的喜是"激动"。

所以标注填三个词：**行为 + 色彩 + 强度**（强度可省，默认"轻"）。

    行为 7：回答 / 陈述 / 提问 / 骂 / 拒绝 / 收尾 / 岔开
             · 岔开 = 不接这个话题、换一个（"哦对了，你那个……"）；
               机器人不能不说话，所以是"转移话题"，不是沉默
    色彩 11：平淡 / 喜 / 轻蔑 / 慰藉 / 怒 / 哀 / 惧 / 好奇 / 疑惑 / 害羞 / 过意不去
             · 过意不去 = 因为麻烦到对方/让对方操心而不好意思（不是被夸的害羞）
             · 轻蔑 = 觉得对方说法荒唐、看不起（"好笑"是行为不是色彩）
             · 慰藉 = 被安慰到/心里暖（旧伤被抚到）
             （"喜"和"乐"是同一个色彩：轻是"有点高兴"，强是"兴奋"）
    强度 3：轻 / 中 / 强（默认**轻**；平淡不分级）

## 用法

    # 1) 抽 200 轮
    python tools/coverage_audit.py sample --limit 200

    # 2) 标（一行一条）：<行号> <行为> <色彩> [强度] [备注]
    #    11 陈述 乐
    #    12 提问 好奇
    #    15 拒绝 惧 轻
    #    16 陈述 乐 强 这段说得很兴奋
    python tools/coverage_audit.py fill --lines 我的标注.txt

    # 3) 统计
    python tools/coverage_audit.py stats
"""

from __future__ import annotations

import argparse
import csv
import random
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# ---------------------------------------------------------------- 本体：从 schema 读
#
# 为什么不再写死：交接坑 #10 —— 文档和代码的常量会漂。
# 这里以前有一份 `ACTS/COLORS/LEVELS/ALIASES`，和 `schema_v3.yaml` 各自维护，
# 结果就是"炸毛"在代码里还在展开成 `害羞70怒30`，而文档里早就删了。
# 现在**唯一来源**是 `schema_v3.yaml`；本文件只做 id → label 的翻译。

from agent.emotion_state import Schema as _Schema  # noqa: E402

_SCHEMA_RAW = _Schema.load().raw


def _labels(block: str) -> list[str]:
    return [str(v["label"]) for v in _SCHEMA_RAW[block]["values"]]


ACTS = _labels("acts")
COLORS = _labels("stances")
LEVELS = _labels("intensities")          # 只有 轻/中（`强` 已 deferred，不进枚举）
DEFAULT_LEVEL = next(
    str(v["label"]) for v in _SCHEMA_RAW["intensities"]["values"]
    if v["id"] == str(_SCHEMA_RAW["intensities"]["default"])
)

# 别名：schema 里存的是 **id**，工具用的是**中文标签**，这里翻一次。
_ID2LABEL: dict[str, str] = {
    str(v["id"]): str(v["label"])
    for block in ("acts", "stances", "intensities")
    for v in _SCHEMA_RAW[block]["values"]
}
ALIASES: dict[str, tuple[str, str, str]] = {}
for _alias in _SCHEMA_RAW["aliases"].values():
    _level_id = _alias.get("level")
    ALIASES[str(_alias["label"])] = (
        _ID2LABEL[str(_alias["act"])],
        _ID2LABEL[str(_alias["stance"])],
        _ID2LABEL[str(_level_id)] if _level_id else "",
    )

FIELDS = ["idx", "trace_id", "time", "context", "user", "bot",
          "act", "color", "color2", "level", "note", "by", "trigger", "verbosity"]
# color  = 主姿态（11 选 1）
# color2 = 次姿态（可空；顺序即主次，不标百分比）
# verbosity = brief / normal —— 原行为轴里的 `短应` 迁到这里（2026-11-09）
# trigger = 雷点 id（如 harm_to_weaker）；空 = 没命中
# 注：weights 列已废弃（顺序代替权重），保留读兼容

# 更早的两版标签 → （行为, 色彩）。这是**历史迁移表**，不是本体常量，所以不从 schema 读。
LEGACY = {
    "R1": ("回答", "平淡"),
    "R2": ("提问", "好奇"),
    "R3": ("提问", "平淡"),
    "R4": ("陈述", "喜"),
    "R5": ("骂", "喜"),
    "R6": ("骂", "怒"),
    "R7": ("回答", "平淡"),
    "R8": ("短应", "平淡"),
    "R9": ("陈述", "哀"),      # 自嘲 → 陈述 + 哀（"谈自己"不再是独立行为）
    "R10": ("陈述", "喜"),
}

# 第二版里出现过、现在被合并掉的行为
MERGED_ACTS = {"谈自己": "陈述", "露情绪": "陈述"}


_COLOR_WEIGHT = re.compile(r"^([^\d:：+＋]+)(\d+)?$")


def split_colors(spec: str) -> tuple[str, str]:
    """把 "害羞+怒" / "害羞2怒1" / "害羞:60;怒:40" 解析成（主色, weights）。

    - 主色 = 第一个（标注约定：主导的写前面）；
    - weights 只有在**混合**时才填；单一情绪返回空串。
    """
    text = str(spec or "").strip()
    if not text:
        return "", ""

    pairs: list[tuple[str, float]] = []
    if ";" in text or "：" in text:
        for chunk in text.replace("；", ";").split(";"):
            if not chunk.strip():
                continue
            name, _, weight = chunk.replace("：", ":").partition(":")
            pairs.append((name.strip(), float(weight or 1)))
    elif "+" in text or "＋" in text:
        # "害羞+怒" / "害羞2+怒1"：先按加号切，每段再拆"名称+数字"
        for chunk in re.split(r"[+＋]", text):
            match = re.match(r"^([^\d]+?)(\d*)$", chunk.strip())
            if not match:
                continue
            name = match.group(1).strip()
            if name:
                pairs.append((name, float(match.group(2) or 1)))
    else:
        # "害羞2怒1"：没有加号，靠数字切分
        for name, weight in re.findall(r"([^\d:：;；]+)(\d*)", text):
            name = name.strip()
            if name:
                pairs.append((name, float(weight or 1)))

    pairs = [(name, weight) for name, weight in pairs if name in COLORS]
    if not pairs:
        return "", ""
    if len(pairs) == 1:
        return pairs[0][0], ""

    total = sum(weight for _name, weight in pairs) or 1.0
    pieces = []
    for name, weight in pairs:
        share = round(weight / total * 100)
        pieces.append(f"{name}:{share}")
    return pairs[0][0], ";".join(pieces)


def _tenants(root: Path) -> list[Path]:
    return sorted(p for p in root.glob("*/store.db") if p.is_file())


def _flat(text: str, limit: int = 300) -> str:
    clean = " / ".join(part.strip() for part in str(text or "").splitlines() if part.strip())
    return clean[:limit]


def _turns(db: Path) -> list[dict]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, content, type, timestamp FROM memories ORDER BY timestamp"
        ).fetchall()
    finally:
        conn.close()

    out: list[dict] = []
    window: list[dict] = []
    for row in rows:
        item = {"id": row["id"], "content": row["content"] or "",
                "type": row["type"], "at": row["timestamp"] or ""}
        if item["type"] == "assistant_msg" and out and out[-1].get("pending"):
            out[-1]["bot"] = item["content"]
            out[-1]["pending"] = False
        if item["type"] == "user_msg":
            context = " / ".join(
                ("用户:" if r["type"] == "user_msg" else "机器人:") + " ".join(r["content"].split())[:60]
                for r in window[-2:]
            )
            out.append({"trace_id": item["id"], "time": item["at"],
                        "context": context, "user": " ".join(item["content"].split()),
                        "bot": "", "pending": True})
        window.append(item)
    return [row for row in out if row.get("bot")]


def cmd_sample(args) -> int:
    root = Path(args.data_dir)
    dbs = _tenants(root)
    if args.tenant:
        dbs = [db for db in dbs if db.parent.name == args.tenant]
    if not dbs:
        print(f"没有找到会话库：{root}")
        return 1

    pool: list[dict] = []
    for db in dbs:
        for turn in _turns(db):
            turn["tenant"] = db.parent.name
            pool.append(turn)
    pool = [t for t in pool if len(t["user"].strip()) >= 4]
    if not pool:
        print("没有可采样的轮次")
        return 1

    rng = random.Random(args.seed)
    rng.shuffle(pool)
    picked = pool[: args.limit]

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, delimiter="\t")
        writer.writeheader()
        for index, turn in enumerate(picked, start=1):
            writer.writerow({
                "idx": index, "trace_id": turn["trace_id"], "time": turn["time"],
                "context": _flat(turn["context"]), "user": _flat(turn["user"]),
                "bot": _flat(turn["bot"]), "act": "", "color": "", "level": "",
                "note": "", "by": "",
            })
    print(f"已生成 {len(picked)} 行 → {out}")
    print("填法：<行号> <行为> <色彩> [强度] [备注]")
    print(f"  行为：{' / '.join(ACTS)}")
    print(f"  色彩：{' / '.join(COLORS)}")
    print(f"  强度：{' / '.join(LEVELS)}（可省，默认轻；平淡不填）")
    print(f"  速记：{' / '.join(ALIASES)}（自动展开成 行为+色彩+强度）")
    print("  都不对就填 NONE，并在备注写朋友会怎么接")
    return 0


def _read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))
    for row in rows:
        for key in FIELDS:
            row.setdefault(key, "")
    return rows


def _parse_line(line: str) -> tuple[str, str, str, str, str, str, str] | None:
    """`<行号> <行为> [主色彩] [次色彩] [强度] [雷] [备注]`。

    返回（序号, 行为, 主色彩, 次色彩, 强度, 备注, 雷标记）。
    """
    text = str(line or "").strip()
    if not text or text.startswith("#"):
        return None
    parts = text.split(maxsplit=6)
    if len(parts) < 2:
        return None
    idx = parts[0]
    act = parts[1].strip()
    rest = parts[2:]

    upper = act.upper()
    if upper in LEGACY:
        mapped_act, mapped_color = LEGACY[upper]
        return idx, mapped_act, mapped_color, "", DEFAULT_LEVEL, " ".join(rest).strip(), ""
    if upper == "NONE":
        return idx, "NONE", "", "", "", " ".join(rest).strip(), ""

    if act.isdigit():
        number = int(act)
        if not 1 <= number <= len(ACTS):
            return None
        act = ACTS[number - 1]

    act = MERGED_ACTS.get(act, act)
    if act in ALIASES:
        mapped_act, mapped_color, mapped_level = ALIASES[act]
        return idx, mapped_act, mapped_color, "", mapped_level, " ".join(rest).strip(), ""

    if act not in ACTS:
        return None

    colors: list[str] = []
    while rest and len(colors) < 2:
        token = rest[0]
        if token == "乐":                 # 旧写法
            token = "喜"
            rest[0] = token
        if token in COLORS:
            colors.append(rest.pop(0))
        elif token.isdigit() and 1 <= int(token) <= len(COLORS):
            colors.append(COLORS[int(rest.pop(0)) - 1])
        elif split_colors(token)[0]:      # 混合写法（旧）
            spec = rest.pop(0)
            for piece in split_colors(spec)[1].split(";"):
                name = piece.split(":")[0]
                if name and len(colors) < 2:
                    colors.append(name)
        else:
            break

    level, trigger = DEFAULT_LEVEL, ""
    if rest and rest[0] in LEVELS:
        level = rest.pop(0)
    elif rest and rest[0].isdigit() and 1 <= int(rest[0]) <= len(LEVELS):
        level = LEVELS[int(rest.pop(0)) - 1]
    if rest and rest[0] in {"雷", "踩雷", "trigger"}:
        rest.pop(0)
        trigger = "1"

    color = colors[0] if colors else ""
    color2 = colors[1] if len(colors) > 1 else ""
    if color == "平淡":
        level = ""
    return idx, act, color, color2, level, " ".join(rest).strip(), trigger


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, delimiter="\t")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in FIELDS})


def cmd_fill(args) -> int:
    sheet = Path(args.sheet)
    if not sheet.is_file():
        print(f"找不到待标表：{sheet}")
        return 1
    raw = sys.stdin.read() if args.lines in {"", "-"} else Path(args.lines).read_text(encoding="utf-8")

    rows = _read(sheet)
    by_idx = {str(row["idx"]): row for row in rows}
    filled = 0
    for line in raw.splitlines():
        parsed = _parse_line(line)
        if not parsed:
            if line.strip():
                print(f"[!] 看不懂这行（已跳过）：{line.strip()[:60]}")
            continue
        idx, act, color, color2, level, note, trigger = parsed
        row = by_idx.get(idx)
        if row is None:
            print(f"[!] 没有第 {idx} 行（已跳过）")
            continue
        row["act"], row["color"], row["color2"] = act, color, color2
        row["level"], row["trigger"] = level, trigger
        row["by"] = "human"
        if note:
            row["note"] = note
        filled += 1

    _write(sheet, rows)
    total, done = len(rows), sum(1 for row in rows if str(row.get("act") or "").strip())
    print(f"写入 {filled} 行；现在进度 {done}/{total}")
    return 0


def cmd_stats(args) -> int:
    path = Path(args.sheet)
    if not path.is_file():
        print(f"找不到待标表：{path}")
        return 1
    rows = _read(path)
    labeled = [r for r in rows if str(r.get("act") or "").strip()]
    if not labeled:
        print(f"表里共 {len(rows)} 行，但还没有标任何一行")
        return 1

    acts: Counter[str] = Counter()
    colors: Counter[str] = Counter()
    levels: Counter[str] = Counter()
    combos: Counter[str] = Counter()
    notes: list[str] = []
    tags: Counter[str] = Counter()
    unmapped = 0

    for row in labeled:
        act = str(row["act"]).strip()
        color = str(row.get("color") or "").strip() or COLORS[0]
        level = str(row.get("level") or "").strip() or DEFAULT_LEVEL
        note = str(row.get("note") or "").strip()
        if note:
            notes.append(note)
            for tag in re.findall(r"[【\[]([^】\]]{1,12})[】\]]", note):
                tags[tag] += 1
        if act == "NONE":
            unmapped += 1
            continue
        if act not in ACTS:
            print(f"[!] 第 {row['idx']} 行行为不认识：{act}（已略过）")
            continue
        if color not in COLORS:
            print(f"[!] 第 {row['idx']} 行色彩不认识：{color}（按平淡算）")
            color = COLORS[0]
        if color == "平淡":
            level = ""
        elif level not in LEVELS:
            level = DEFAULT_LEVEL
        acts[act] += 1
        colors[color] += 1
        if level:
            levels[level] += 1
        suffix = f"·{level}" if level else ""
        combos[f"{act}+{color}{suffix}"] += 1

    total = len(labeled)
    print(f"已标 {total} 行 / 共 {len(rows)} 行")
    print(f"覆盖：{1 - unmapped / total:.0%}（其中 {unmapped} 行「都不对」）")

    def bars(counter: Counter[str], names: list[str], title: str) -> None:
        print(f"\n{title}")
        for name in names:
            count = counter.get(name, 0)
            print(f"  {name:<5} {count:>4}  {'█' * min(30, count)}")

    bars(acts, ACTS, "行为分布：")
    bars(colors, COLORS, "色彩分布：")
    bars(levels, LEVELS, "强度分布（只统计有色情绪；平淡不分级）：")

    mixed = [r for r in labeled if str(r.get("weights") or "").strip()]
    if mixed:
        print(f"\n混合情绪：{len(mixed)} 条（{len(mixed) / total:.0%}）")
        for row in mixed[:8]:
            print(f'  {row["idx"]:>4} {row["weights"]}')

    print("\n组合 Top 8：")
    for combo, count in combos.most_common(8):
        print(f"  {combo:<14} {count}")

    missing_act = [name for name in ACTS if acts.get(name, 0) == 0]
    missing_color = [name for name in COLORS if colors.get(name, 0) == 0]
    if missing_act:
        print(f"\n没出现的行为：{'、'.join(missing_act)} —— 标到 50 条再看是否该合并")
    if missing_color:
        print(f"没出现的色彩：{'、'.join(missing_color)} —— 同上")

    if tags:
        print("\n备注里的【标签】（现有组合覆盖不到的）：")
        for tag, count in tags.most_common(15):
            print(f"  【{tag}】× {count}")

    if notes:
        print("\n备注原文（前 20 条）：")
        for note in notes[:20]:
            print(f"  - {note}")

    if 1 - unmapped / total < 0.90:
        print("\n结论：覆盖不足（<90%），行为/色彩需要扩。先看备注把缺的归类。")
    else:
        print("\n结论：覆盖够用（≥90%）。看上面有没有从不出现的行为/色彩，考虑合并。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="动作覆盖审计（行为 × 色彩 × 强度）")
    parser.add_argument("--data-dir", default=str(Path(__file__).resolve().parent.parent / "data" / "users"))
    sub = parser.add_subparsers(dest="cmd", required=True)

    sample = sub.add_parser("sample", help="采样生成待标表")
    sample.add_argument("--limit", type=int, default=200)
    sample.add_argument("--tenant", default="")
    sample.add_argument("--seed", type=int, default=42)
    sample.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "data" / "audit" / "coverage_200.tsv"))

    fill = sub.add_parser("fill", help="把 <行号> <行为> <色彩> [强度] [备注] 写进表里")
    fill.add_argument("--sheet", default=str(Path(__file__).resolve().parent.parent / "data" / "audit" / "coverage_200.tsv"))
    fill.add_argument("--lines", default="-", help="文件路径；默认从标准输入读")

    stats = sub.add_parser("stats", help="统计标好的表")
    stats.add_argument("--sheet", default=str(Path(__file__).resolve().parent.parent / "data" / "audit" / "coverage_200.tsv"))

    args = parser.parse_args(argv)
    if args.cmd == "sample":
        return cmd_sample(args)
    if args.cmd == "fill":
        return cmd_fill(args)
    return cmd_stats(args)


if __name__ == "__main__":
    sys.exit(main())
