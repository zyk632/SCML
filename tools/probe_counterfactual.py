"""反事实探针：固定其余维度、只扫一个维度，看方向对不对。

## 它解决什么问题

设计里说"好感越高越愿意贫嘴"，实现里可能根本没接上、或者接反了。
这两件事**都不会报错**——只会表现成"她好像没什么变化"或"脾气怪怪的"。

所以需要一个**不需要训练、不需要标注**就能查的手段：

    固定其余 9 维 → 只扫第 10 维（7 个点）→ 看受它影响的落点是否按 sign 单调

真实对话里永远拿不到这种样本（好感涨的时候心情也在变，多变量共变），
但状态向量是我们自己造的，可以严格单变量。

## 判据

- `sign=+1` 的落点必须**不下降**；`sign=-1` 必须**不上升**；
- 全程**一动不动** = 这条接线没生效（死线）；
- 方向反了 = 接错（最严重，肉眼很难发现）。

## 已知边界

- 只看**方向**，不看幅度是否合理（那是人工调的）；
- `banter` 是闸门控制的：扫别的维度时会先把许可打开，否则永远是 0（见 `_open_banter`）；
- 不验姿态（stance/level/target），那几张表还没设计。

## 跑法

    python tools/probe_counterfactual.py           # 人看
    python tools/probe_counterfactual.py --json    # 机器读
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

from agent.emotion_policy import Policy  # noqa: E402
from agent.emotion_state import EmotionState, Schema  # noqa: E402

STEPS = 7          # 每个维度扫几个点（7 个够看出单调/阶跃/饱和）
EPS = 1e-9


def _sweep(schema: Schema, policy: Policy, dim: str) -> dict[str, list[tuple[float, float]]]:
    """扫一个维度，返回 {落点: [(维度值, 落点权重), ...]}。"""
    spec = schema.dims[dim]
    targets: dict[str, list[tuple[float, float]]] = {}

    for i in range(STEPS):
        value = spec.low + (spec.high - spec.low) * i / (STEPS - 1)
        state = EmotionState.from_baseline(schema)
        # 扫的不是许可本身时，先把许可打开 —— 否则 banter 恒为 0，看不出这条线
        if dim != "banter_permission":
            state.values["banter_permission"] = schema.dims["banter_permission"].high
        state.values[dim] = value

        weights, derived, signals, _ = policy.score(state)
        for bucket in (weights, derived, signals):
            for name, factor in bucket.items():
                targets.setdefault(name, []).append((value, factor))
    return targets


def _verdict(sign: int, samples: list[tuple[float, float]]) -> tuple[str, str]:
    """返回 (结论, 说明)。结论 ∈ ok / flat / reversed / nonmonotone。

    说明里的箭头是**首值 → 末值**（不是 min → max）：
    用 min/max 会把"下降"写成 "0.6 → 1.4"，看着像上升，反而误导。
    """
    values = [f for _v, f in samples]
    head, tail = values[0], values[-1]
    lo, hi = min(values), max(values)
    if hi - lo < EPS:
        return "flat", f"全程 {lo:.3f} 不变"
    diffs = [b - a for a, b in zip(values, values[1:])]
    if sign > 0:
        if all(d >= -EPS for d in diffs):
            return "ok", f"{head:.3f} → {tail:.3f}（单调不降）"
        if all(d <= EPS for d in diffs):
            return "reversed", f"{head:.3f} → {tail:.3f}（方向反了）"
    else:
        if all(d <= EPS for d in diffs):
            return "ok", f"{head:.3f} → {tail:.3f}（单调不升）"
        if all(d >= -EPS for d in diffs):
            return "reversed", f"{head:.3f} → {tail:.3f}（方向反了）"
    return "nonmonotone", f"先升后降或跳变：{['%.3f' % v for v in values]}"


def _second_difference(policy: Policy, schema: Schema, inter, frac: float = 0.25) -> float:
    """二维扫描的四角二阶差分：`f(+,+) − f(+,−) − f(−,+) + f(−,−)`。

    为什么要 `include_gates=False`：闸门是 0/1，扫 `banter_permission` 时四角可能全在
    许可之下 → 到处是 0，交互项根本测不出来。跳过闸门才测得到"软因子之间的二阶差分"。

    ⚠️ 它测的是**总交互** = `w + A·B`（A、B 是两条主效应之积）。乘法连线自带一个交叉项，
    所以符号可能和 `w` 不一致 —— 那说明声明的 `w` 已经名不副实，值得报出来。
    """
    def weight(f1: float, f2: float) -> float:
        state = EmotionState.from_baseline(schema)
        for dim, f in zip(inter.dims, (f1, f2)):
            spec = schema.dims[dim]
            state.values[dim] = min(max(spec.baseline + f * spec.half_range, spec.low), spec.high)
        weights, derived, signals, _ = policy.score(state, include_gates=False)
        for bucket in (weights, derived, signals):
            if inter.target in bucket:
                return bucket[inter.target]
        raise KeyError(f"交互 {inter.id} 的落点 {inter.target} 不存在")

    a = frac
    return weight(a, a) - weight(a, -a) - weight(-a, a) + weight(-a, -a)


def main() -> int:
    as_json = "--json" in sys.argv
    schema = Schema.load()
    policy = Policy.from_schema(schema)

    rows: list[dict[str, object]] = []
    inter_rows: list[dict[str, object]] = []
    bad = 0

    for dim in schema.dim_ids:
        targets = _sweep(schema, policy, dim)
        # 只报"这个维度真正接到的落点"（按 wiring 过滤），别把没关系的落点也列出来
        wired = {t for e in policy.entries if e.dim == dim for t in e.targets}
        for entry in policy.entries:
            if entry.dim != dim:
                continue
            for target in entry.targets:
                samples = targets.get(target)
                if not samples:
                    continue
                kind, detail = _verdict(entry.sign, samples)
                if kind != "ok":
                    bad += 1
                rows.append(
                    {
                        "dim": dim,
                        "target": target,
                        "sign": entry.sign,
                        "shape": entry.shape,
                        "verdict": kind,
                        "detail": detail,
                    }
                )

    for inter in policy.interactions:
        second = _second_difference(policy, schema, inter)
        want_positive = inter.w > 0
        ok = abs(second) > EPS and (second > 0) == want_positive
        if not ok:
            bad += 1
        inter_rows.append(
            {
                "id": inter.id,
                "dims": list(inter.dims),
                "target": inter.target,
                "w": inter.w,
                "second_difference": round(second, 4),
                "verdict": "ok" if ok else "mismatch",
            }
        )

    if as_json:
        print(json.dumps(
            {"rows": rows, "interactions": inter_rows, "problems": bad},
            ensure_ascii=False, indent=2,
        ))
        return 1 if bad else 0

    print("反事实探针：固定其余维度、只扫一个维度，看方向与 schema 的 sign 是否一致\n")
    print(f"{'维度':<20}{'落点':<20}{'sign':>5} {'形状':<11}{'结论':<6}说明")
    print("-" * 96)
    for row in rows:
        flag = {"ok": "OK", "flat": "死线", "reversed": "★反向", "nonmonotone": "★不单调"}[
            str(row["verdict"])
        ]
        print(
            f"{row['dim']:<20}{row['target']:<20}{row['sign']:>+5} {row['shape']:<11}"
            f"{flag:<6}{row['detail']}"
        )

    print()
    if bad:
        print(f"✗ 有 {bad} 条方向不对 —— 要么规则没实现，要么这条接线本身是错的")

    # ---- 二维：交互项（输出之间不独立）----
    print("\n交互项（二维四角二阶差分）\n")
    print(f"{'交互':<28}{'落点':<12}{'w':>6}{'二阶差分':>10}  结论")
    print("-" * 78)
    for row in inter_rows:
        flag = "OK" if row["verdict"] == "ok" else "★符号不符"
        print(f"{row['id']:<28}{str(row['target']):<12}{float(row['w']):>+6.2f}"
              f"{float(row['second_difference']):>+10.4f}  {flag}")
    inter_bad = sum(1 for r in inter_rows if r["verdict"] != "ok")

    print()
    if not bad and not inter_bad:
        print(f"✓ {len(rows)} 条接线方向全部符合 sign；{len(inter_rows)} 条交互符号全部符合 w")
    else:
        print(f"✗ 接线问题 {bad} 条，交互问题 {inter_bad} 条")
    print(f"SCML-PROBE wired={len(rows)} interactions={len(inter_rows)} problems={bad + inter_bad}")
    return 1 if (bad or inter_bad) else 0


if __name__ == "__main__":
    sys.exit(main())
