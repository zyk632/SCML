"""情绪状态与策略验收：向量、偏移、接线、掩码、可复现。

对应 `docs/设计/情绪系统_2026-11-08/16_设计定稿_v3_2026-11-09.md` 与
`docs/记录/决策记录.md` §91.12。

## 这个批次防什么

`agent/emotion_state.py` 和 `agent/emotion_policy.py` 都是**纯计算**：
不会联网、不会崩、不会抛异常（除了参数非法）。所以写错了只会**悄悄算错**。
其中最贵的三类错，都是"语法合法、语义反了"：

| 错法 | 后果 | 为什么难发现 |
|---|---|---|
| `sign` 当成"事件好坏" | 被骂之后**消极度反而下降** | 语法合法，数值看着也正常 |
| 单位不换算 | 一次事件顶满整根轴 | 业务上像"她脾气暴"，不像 bug |
| 维度没接线 | 好感涨跌**完全不影响行为** | 没有任何报错，只是"她好像没什么变化" |

## 已知弱点（本批次**不**验证，写在这里防止误以为验过）

- `base_scores` 现在均匀 1.0（情境基础分表未设计）→ `decide()` 的 act 只反映状态差，
  不能当最终行为；均匀基底下**极小的权重差也会决定 argmax**，所以本批次只验"方向"不验"选得对不对"。
- 姿态（stance / level / target）的规则还没有表 → 不验。

## 跑法

    python verify_emotion_policy.py
"""

from __future__ import annotations

import math
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

# 故障注入（供 tools/gate_selfcheck_emotion_policy.py 用）
_INJECTIONS = {
    "no_center": lambda: _inject_no_center(),
    "sentiment_sign": lambda: _inject_sentiment_sign(),
    "magic_units": lambda: _inject_magic_units(),
    "count_float": lambda: _inject_count_float(),
    "no_resistance": lambda: _inject_no_resistance(),
    "mask_ignored": lambda: _inject_mask_ignored(),
    "no_clamp": lambda: _inject_no_clamp(),
    "interaction_sign": lambda: _inject_interaction_sign(),
    "ignore_must_act": lambda: _inject_ignore_must_act(),
    "override_ignored": lambda: _inject_override_ignored(),
}

_INJECTED: str | None = None


def _inject_no_center() -> None:
    """零中心失效：直接返回绝对值 → "中性不改变行为"这条保证没了。"""
    import agent.emotion_state as es

    es.EmotionState.centered = lambda self, schema: dict(self.values)  # type: ignore[assignment]


def _inject_sentiment_sign() -> None:
    """`sign` 当成事件好坏：被骂 → mood.negative 变小（越骂越不消极）。"""
    import agent.emotion_state as es

    real = es.apply_event

    def patched(schema, state, event_id, *, rng):
        new_state, deltas = real(schema, state, event_id, rng=rng)
        # 把"让消极上升"的效果反号，模拟把 sign 当事件好坏
        from dataclasses import replace

        flipped = [replace(d, delta=-d.delta, after=d.before - d.delta) for d in deltas]
        values = dict(state.values)
        for d in flipped:
            values[d.dim] = d.after
        return es.EmotionState(values=values), flipped

    es.apply_event = patched  # type: ignore[assignment]


def _inject_magic_units() -> None:
    """不换算单位：事件幅度"分"直接当状态单位用 → 一次事件顶满整根轴。"""
    import agent.emotion_state as es

    real = es.apply_event

    def patched(schema, state, event_id, *, rng):
        new_state, deltas = real(schema, state, event_id, rng=rng)
        return new_state, [type(d)(**{**d.__dict__, "delta": d.delta * 100}) for d in deltas]

    es.apply_event = patched  # type: ignore[assignment]


def _inject_count_float() -> None:
    """计数量允许插值 → 会出现"接了 1.37 次梗"。"""
    import agent.emotion_state as es

    real = es.apply_event

    def patched(schema, state, event_id, *, rng):
        new_state, deltas = real(schema, state, event_id, rng=rng)
        values = dict(new_state.values)
        for dim, spec in schema.dims.items():
            if spec.is_count:
                values[dim] += 0.37      # 人为制造小数
        return es.EmotionState(values=values), deltas

    es.apply_event = patched  # type: ignore[assignment]


def _inject_no_resistance() -> None:
    """去掉阻力：连续推几次就贴到边界。"""
    import agent.emotion_state as es

    es.resistance = lambda spec, value: 1.0  # type: ignore[assignment]


def _inject_mask_ignored() -> None:
    """掩码不生效：用户低落时照样骂。"""
    import agent.emotion_policy as ep

    ep.Policy._apply_masks = lambda self, scenario: ((), (), [])  # type: ignore[assignment]


def _inject_no_clamp() -> None:
    """权重不夹取：多个维度同时极端时能把动作抬到 2.5 / 压到 0.3。"""
    import agent.emotion_policy as ep

    ep._clamp = lambda value, bounds: value  # type: ignore[assignment]


def _inject_interaction_sign() -> None:
    """交互项符号反了：互补被写成替代（"好感高时被骂更伤"）。"""
    import agent.emotion_policy as ep

    real = ep.Policy.from_schema.__func__

    def patched(cls, schema):
        policy = real(cls, schema)
        policy.interactions = tuple(
            ep.Interaction(i.id, i.dims, -i.w, i.target) for i in policy.interactions
        )
        return policy

    ep.Policy.from_schema = classmethod(patched)  # type: ignore[assignment]


def _inject_ignore_must_act() -> None:
    """场合的 must_act 不生效：选动作时把集合外的动作也当候选。

    模拟"忘了按 must_act 过滤"这个 bug —— 它不会报错，只会让"越界追问"被当成
    "求解"来回答（安全边界失效）。
    """
    import agent.emotion_policy as ep

    real = ep.Policy.decide

    def patched(self, state, scenario=None, *, scene=None, events=(), triggers=(), **kw):
        if scene is None:
            return real(self, state, scenario, events=events, triggers=triggers, **kw)
        # 走"均匀基底、全动作参与"的旧路径，再把场合标签贴回去 —— act 可能越出 must_act
        out = real(self, state, scenario, scene=None, **kw)
        spec = self.scenes[scene]
        out.scene = scene
        out.target = spec.target
        return out

    ep.Policy.decide = patched  # type: ignore[assignment]


def _inject_override_ignored() -> None:
    """覆盖文件不生效：`governor` 改了参数、审计也记了，但引擎还是用旧值。

    这是本项目最讨厌的那类错 —— "看起来成功了"，实际上什么都没变。
    """
    import agent.emotion_state as es

    def patched(cls, path=None):
        p = Path(path) if path else es.SCHEMA_PATH
        data = es.yaml.safe_load(p.read_text(encoding="utf-8"))
        return cls.from_dict(data)        # 故意不叠 _apply_overrides

    es.Schema.load = classmethod(patched)  # type: ignore[assignment]


def check(label: str, ok: bool, detail: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"  [FAIL] {label} {detail}".rstrip())


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> int:
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    # ★ 必须用 `es.xxx` 访问，不能 `from agent.emotion_state import apply_event`：
    #   注入改的是模块属性，而 `from ... import` 绑定的是导入那一刻的函数对象，
    #   注入之后本地名字仍指向旧函数 → **所有注入静默失效** → 自检永远绿。
    #   （同一个坑：`verify_thread_router.py` 第 176 行也写着。）
    import agent.emotion_policy as ep
    import agent.emotion_state as es

    schema = es.Schema.load()
    baseline = es.EmotionState.from_baseline(schema)

    # ---------------------------------------------------------------- 1
    section("1. 状态向量的基本形状")
    check("★ 维度数 = 10", len(schema.dims) == 10, f"实际 {len(schema.dims)}")
    check("unit_scale = 100（幅度用'分'写）", schema.unit_scale == 100.0,
          f"实际 {schema.unit_scale}")
    check("★★ 基线处零中心 → 全部为 0（'中性不改变行为'的唯一保证）",
          all(abs(v) < 1e-12 for v in baseline.centered(schema).values()),
          f"实际 {baseline.centered(schema)}")
    disp = baseline.display(schema)
    check("基线展示值：好感 60 / 心情 50",
          disp["affinity"] == 60.0 and disp["mood.negative"] == 50.0, f"实际 {disp}")

    # ---------------------------------------------------------------- 2
    section("2. 偏移方向：sign 是'数值增减'，不是'事件好坏'")
    st_scold, d_scold = es.apply_event(schema, baseline, "scolded", rng=es.seeded_rng("u1", "e1"))
    neg = st_scold.values["mood.negative"]
    check("★★ 被骂 → mood.negative **上升**（0.5 → 更大）", neg > 0.5,
          f"实际 {neg:.4f}（写成事件好坏会变成下降，就是那个语义 bug）")
    check("★ 被骂**不动** affinity（只会让它下降的事件是 told_to_stop）",
          st_scold.values["affinity"] == baseline.values["affinity"],
          f"实际 {st_scold.values['affinity']}")

    st_stop, d_stop = es.apply_event(schema, baseline, "told_to_stop", rng=es.seeded_rng("u1", "e2"))
    check("「别闹」→ affinity **下降**", st_stop.values["affinity"] < baseline.values["affinity"],
          f"实际 {st_stop.values['affinity']:.4f}")

    st_drift, _ = es.apply_event(schema, baseline, "daily_drift", rng=es.seeded_rng("u1", "d1"))
    check("每日流逝 → affinity 下降", st_drift.values["affinity"] < baseline.values["affinity"],
          f"实际 {st_drift.values['affinity']:.4f}")

    # ---------------------------------------------------------------- 3
    section("3. 单位：幅度换算后不许顶满整根轴")
    span = schema.dims["mood.negative"].high - schema.dims["mood.negative"].low
    ratio = abs(d_scold[0].delta) / span
    check("★★ 单次事件 Δ ≤ 50% 量程（单位混用会立刻超）", ratio <= 0.5,
          f"实际 {ratio:.0%}，Δ={d_scold[0].delta:.4f}")
    check("★ 单次事件 Δ 在 5%~20% 之间（既看得见又不到顶）", 0.05 <= ratio <= 0.2,
          f"实际 {ratio:.0%}")

    # ---------------------------------------------------------------- 4
    section("4. 计数量：整数、不插值")
    st_count = baseline.copy()
    for i in range(3):
        st_count, _ = es.apply_event(schema, st_count, "banter_accepted",
                                     rng=es.seeded_rng("u1", f"b{i}"))
    perm = st_count.values["banter_permission"]
    check("★★ 接梗 3 次 → 许可正好 3（不是 2.87 这种）", perm == 3.0, f"实际 {perm}")
    check("计数值是整数", float(perm).is_integer(), f"实际 {perm}")
    st_rev, _ = es.apply_event(schema, baseline, "banter_revoked", rng=es.seeded_rng("u1", "r1"))
    check("「别闹」→ 许可 −2（下限夹到 0）", st_rev.values["banter_permission"] == 0.0,
          f"实际 {st_rev.values['banter_permission']}")

    # ---------------------------------------------------------------- 5
    section("5. 阻力：连着推也推不到边界")
    st = baseline.copy()
    for i in range(40):
        st, _ = es.apply_event(schema, st, "scolded", rng=es.seeded_rng("u1", f"push{i}"))
    high = schema.dims["mood.negative"].high
    check("★★ 连推 40 次仍**到不了**上界（阻力生效）", st.values["mood.negative"] < high - 1e-6,
          f"实际 {st.values['mood.negative']:.4f}，上界 {high}")
    check("★ 但确实推出了明显距离", st.values["mood.negative"] > 0.75,
          f"实际 {st.values['mood.negative']:.4f}")

    # ---------------------------------------------------------------- 6
    section("6. 回正：指数衰减 + 7 天重置")
    st = baseline.copy()
    st, _ = es.apply_event(schema, st, "scolded", rng=es.seeded_rng("u1", "decay"))
    dev0 = st.values["mood.negative"] - 0.5
    one_turn = es.apply_decay(schema, st, turns=1)
    expect = 0.5 + dev0 * math.exp(-1.0 / schema.decay["turn_tau"])
    check("★★ 回一轮 = 乘 exp(-1/9.49)（约 −10%）",
          abs(one_turn.values["mood.negative"] - expect) < 1e-9,
          f"实际 {one_turn.values['mood.negative']:.6f} vs 期望 {expect:.6f}")
    reset = es.apply_decay(schema, st, hours=200)
    check("★ 超过 7 天直接回基线", reset.values["mood.negative"] == 0.5,
          f"实际 {reset.values['mood.negative']}")
    same = es.apply_decay(schema, st, turns=0, hours=0.0)
    check("turns=0 且 hours=0 → 状态不变", same.values == st.values, "实际变了")

    # ---------------------------------------------------------------- 7
    section("7. 随机可复现：同种子同结果")
    a, _ = es.apply_event(schema, baseline, "scolded", rng=es.seeded_rng("u1", "same"))
    b, _ = es.apply_event(schema, baseline, "scolded", rng=es.seeded_rng("u1", "same"))
    check("★★ 同 (user,event) 抽到同一个值（可回放的前提）",
          a.values == b.values, f"{a.values['mood.negative']} vs {b.values['mood.negative']}")
    seen = set()
    for i in range(20):
        x, _ = es.apply_event(schema, baseline, "scolded", rng=es.seeded_rng("u1", f"diff{i}"))
        seen.add(round(x.values["mood.negative"], 9))
    check("★ 不同事件抽到不同的值（不是写死）", len(seen) >= 15, f"20 次里只有 {len(seen)} 种")

    # ---------------------------------------------------------------- 8
    section("8. 接线：没有死变量，方向与 sign 一致")
    policy = ep.Policy.from_schema(schema)
    wired = {e.dim for e in policy.entries} | set(policy.masks)
    dead = set(schema.dims) - wired
    check("★★ 每个状态维度都接了线（死变量检查）", not dead, f"没接线：{sorted(dead)}")

    def factor_at(dim: str, value: float, target: str, *, open_banter: bool = True) -> float | None:
        """把某个维度设成给定值，看某个落点的权重。

        `open_banter`：测 banter 时必须先**打开许可**（贫嘴是闸门，没许可靠近 0），
        否则测出来永远是 0 —— 那不是 bug，是设计。
        """
        st = baseline.copy()
        if open_banter and dim != "banter_permission":
            st.values["banter_permission"] = schema.dims["banter_permission"].high
        st.values[dim] = value
        weights, derived, signals, _ = policy.score(st)
        for bucket in (weights, derived, signals):
            if target in bucket:
                return bucket[target]
        return None

    for entry in policy.entries:
        if entry.shape in ("gate", "mask") or entry.at is None and entry.shape == "step":
            continue
        spec = schema.dims[entry.dim]
        # 触发点之上、上界之内取一个值
        if entry.shape == "step":
            value = min(entry.at + 0.05, spec.high)       # type: ignore[operator]
        else:
            value = min(spec.baseline + 0.3 * spec.half_range, spec.high)
        got = [factor_at(entry.dim, value, t) for t in entry.targets]
        moved_up = all(g is not None and g > 1.0 for g in got)
        moved_down = all(g is not None and g < 1.0 for g in got)
        ok = moved_up if entry.sign > 0 else moved_down
        check(f"★ {entry.dim}（sign={entry.sign:+d}，{entry.shape}）→ {'抬' if entry.sign > 0 else '压'} "
              f"{','.join(entry.targets)}", ok, f"实际 {got}")

    check("★★ 贫嘴闸门：许可 0 时 banter 权重为 0（不是降分）",
          factor_at("banter_permission", 0.0, "banter", open_banter=False) == 0.0,
          f"实际 {factor_at('banter_permission', 0.0, 'banter', open_banter=False)}")
    check("★ 许可 1 时放行",
          (factor_at("banter_permission", 1.0, "banter", open_banter=False) or 0) > 0,
          f"实际 {factor_at('banter_permission', 1.0, 'banter', open_banter=False)}")

    # ---------------------------------------------------------------- 9
    section("9. 权重夹取：多个极端维度同时出现也不许翻盘")
    extreme = baseline.copy()
    extreme.values.update({
        "mood.positive": schema.dims["mood.positive"].high,
        "mood.negative": schema.dims["mood.negative"].high,
        "affinity": schema.dims["affinity"].high,
        "consecutive_banter": schema.dims["consecutive_banter"].high,
        "banter_permission": schema.dims["banter_permission"].high,   # 闸门打开，才看得到夹取
    })
    weights, derived, _, _ = policy.score(extreme)
    lo, hi = policy.weight_clamp
    check("★★ 所有行为权重都在夹取范围内", all(lo <= v <= hi for v in weights.values()),
          f"实际 {[(k, round(v, 3)) for k, v in weights.items() if not lo <= v <= hi]}")
    check("★ 派生谓词权重也在范围内", all(lo <= v for v in derived.values()),
          f"实际 {derived}")

    # 极端**抑制**态：多个维度同时往下压，连乘会掉到 0.5 以下 → 必须被夹回来。
    # 这一条是专门为"夹取真的在起作用"写的：不夹的话贫嘴权重只有 0.16，
    # 那就不是"改味道"，是"改结论"了。
    suppressed = baseline.copy()
    suppressed.values.update({
        "mood.positive": schema.dims["mood.positive"].low,
        "mood.negative": schema.dims["mood.negative"].high,
        "affinity": schema.dims["affinity"].low,
        "consecutive_banter": schema.dims["consecutive_banter"].high,
        "banter_permission": schema.dims["banter_permission"].high,
    })
    _w2, _d2, _s2, _a2 = policy.score(suppressed)
    check("★★ 极端抑制态 → 骂的权重被夹到下限（不是 0.16 这种）",
          abs(_w2["scold"] - lo) < 1e-9,
          f"实际 {_w2['scold']:.4f}，下限 {lo}")

    # ---------------------------------------------------------------- 10
    section("10. 掩码：硬禁，且 allow 可以覆盖 forbid")
    dec = policy.decide(baseline, {"user_distress": True})
    check("★★ 用户低落 → 禁骂（scold）", "scold" in dec.forbidden_acts, f"实际 {dec.forbidden_acts}")
    check("★★ 用户低落 → 禁岔开（deflect）", "deflect" in dec.forbidden_acts, f"实际 {dec.forbidden_acts}")
    check("★ 被选中的行为不在禁用列表里", dec.act not in dec.forbidden_acts, f"实际选了 {dec.act}")
    check("★ 掩码要求被写进 notes（不静默）",
          any("answer_or_care" in n for n in dec.notes), f"实际 {dec.notes}")

    dec_group = policy.decide(baseline, {"group_chat": True})
    check("群聊：不按行为硬禁（只禁风格）", dec_group.forbidden_acts == (),
          f"实际 {dec_group.forbidden_acts}")
    check("群聊：禁过度亲密被记入风格禁令", "过度亲密" in dec_group.forbidden_style,
          f"实际 {dec_group.forbidden_style}")

    # ---------------------------------------------------------------- 11
    section("11. 决策确定性与诚实失败")
    d1 = policy.decide(baseline, {})
    d2 = policy.decide(baseline, {})
    check("★★ 同一状态同一场景 → 同一结论（v1 不采样）", d1.act == d2.act,
          f"{d1.act} vs {d2.act}")
    check("★ 结论里带着'基础分是均匀的'这条说明（不假装有情境先验）",
          any("base_scores" in n for n in d1.notes), f"实际 {d1.notes}")

    import agent.emotion_policy as ep2   # 用模块级异常验证"全禁"不静默
    try:
        ep2.Policy.decide(policy, baseline, {"user_distress": True},
                          base_scores={a: 0.0 for a in policy.acts})
        raised = False
    except Exception:                     # noqa: BLE001 —— 这里就是要它抛
        raised = False                    # base=0 → 仍然会选出一个（权重>0），不算全禁
    all_forbidden = tuple(policy.acts)
    rule = ep2.MaskRule(name="all", forbid_acts=all_forbidden,
                        forbid_style=(), allow_acts=())
    policy_all = ep2.Policy(
        schema=policy.schema, entries=policy.entries, interactions=policy.interactions,
        scenes=policy.scenes, masks={"all": rule},
        acts=policy.acts, derived_names=policy.derived_names,
        head_names=policy.head_names, semantic_names=policy.semantic_names,
        weight_clamp=policy.weight_clamp, default_strength=policy.default_strength,
    )
    try:
        policy_all.decide(baseline, {"all": True})
        threw = False
    except RuntimeError:
        threw = True
    check("★★ 所有行为都被禁 → 直接抛错（不许静默给个默认值）", threw, "没有抛")

    # ---------------------------------------------------------------- 12
    section("12. 噪声：mask 不加、其余加、可复现")
    clean = policy.score(baseline)[0]
    noisy1 = policy.score(baseline, use_noise=True, noise_seed=("u1", "t1"))[0]
    noisy2 = policy.score(baseline, use_noise=True, noise_seed=("u1", "t1"))[0]
    check("★ 同种子 → 同一份噪声", noisy1 == noisy2, "两次结果不同")
    centered = baseline.centered(schema)
    noisy_dims = ep._noisy(schema, centered, ("u1", "t1"))
    check("★★ mask 维度不加噪声（安全不是味道）",
          all(noisy_dims[d] == centered[d] for d in schema.mask_dims),
          f"实际 {[(d, noisy_dims[d]) for d in schema.mask_dims]}")
    check("★ 非 mask 维度确实被扰动",
          any(abs(noisy_dims[d] - centered[d]) > 1e-12 for d in centered if d not in schema.mask_dims),
          "所有维度都没变")

    # ---------------------------------------------------------------- 13
    section("13. 非法输入：给不出就报，不许猜")
    try:
        es.apply_event(schema, baseline, "no_such_event", rng=es.seeded_rng("x"))
        threw = False
    except KeyError:
        threw = True
    check("★★ 未定义的事件 → KeyError（不许在代码里临时造事件）", threw, "没抛")
    try:
        es.EmotionState.from_baseline(schema, {"no_such_dim": 0.5})
        threw = False
    except KeyError:
        threw = True
    check("★ 未知维度 → KeyError", threw, "没抛")
    try:
        es.apply_decay(schema, baseline, turns=-1)
        threw = False
    except ValueError:
        threw = True
    check("★ 负轮次 → ValueError", threw, "没抛")

    # ---------------------------------------------------------------- 14
    section("14. 交互项：二阶差分的符号必须等于设计意图")
    #
    # 二阶差分 `f(+,+) − f(+,−) − f(−,+) + f(−,−)`：正 = 互补，负 = 替代。
    #
    # ⚠️ 期望值**不能**写 `inter.w > 0`：那样把 w 翻过来，期望值和测量值会一起翻，
    #    断言永远通过 —— 那就是自证。这里对着**独立的设计意图**（下面这张表）比，
    #    表是 2026-11-09 拍板的结果，改设计时必须显式改它。
    #
    # ⚠️ 它测到的是**总交互**：乘法连线自带交叉项 A·B，所以测出来是 `w + A·B`。
    #    若某对主效应很大且一正一负，A·B 可能盖过 w —— 那时断言会红，
    #    而这正是我们想知道的：**声明的 w 已经名不副实**。
    expected_sign = {
        "affinity_x_negative": -1,        # 好感高时被骂没那么伤（替代）
        "permission_x_familiarity": +1,   # 熟人 **且** 允许互怼才真嘴欠（互补）
        "positive_x_negative": -1,        # 又烦又兴奋不该叠加成亢奋地骂人（替代）
        "warmth_x_negative": -1,          # 刚吵完但之前很近 → 更容易和好（替代）
    }
    got_ids = {inter.id for inter in policy.interactions}
    check("★ 每条交互都在'设计意图表'里有登记（新加交互必须显式表态）",
          got_ids == set(expected_sign), f"多出 {sorted(got_ids - set(expected_sign))}，"
          f"缺 {sorted(set(expected_sign) - got_ids)}")

    def weight_pair(inter, f1: float, f2: float) -> float:
        st = baseline.copy()
        for dim, frac in zip(inter.dims, (f1, f2)):
            spec = schema.dims[dim]
            st.values[dim] = min(max(spec.baseline + frac * spec.half_range, spec.low), spec.high)
        weights, derived, signals, _ = policy.score(st, include_gates=False)
        for bucket in (weights, derived, signals):
            if inter.target in bucket:
                return bucket[inter.target]
        raise AssertionError(f"交互 {inter.id} 的落点 {inter.target} 找不到")

    for inter in policy.interactions:
        a = 0.25
        second = (
            weight_pair(inter, a, a)
            - weight_pair(inter, a, -a)
            - weight_pair(inter, -a, a)
            + weight_pair(inter, -a, -a)
        )
        want = expected_sign.get(inter.id, 0)
        check(f"★★ 交互 {inter.id}（w={inter.w:+.2f}）二阶差分{'为正' if want > 0 else '为负'}",
              abs(second) > 1e-9 and (second > 0) == (want > 0),
              f"二阶差分 {second:+.4f}，期望{'正' if want > 0 else '负'}")

    # ---------------------------------------------------------------- 15
    section("15. 场合（scene）：must_act 是硬边界，状态不许越出集合")
    check("★ 场合数 = 12", len(policy.scenes) == 12, f"实际 {len(policy.scenes)}")
    check("★ full 7 格 / stub 5 格",
          sum(1 for s in policy.scenes.values() if s.status == "full") == 7
          and sum(1 for s in policy.scenes.values() if s.status == "stub") == 5,
          str({k: v.status for k, v in policy.scenes.items()}))

    # ★★ 核心不变量：无论状态多极端，选出来的动作永远在 must_act 集合里
    extremes = [baseline, extreme, suppressed]
    violated = []
    for scene_id, spec in policy.scenes.items():
        if spec.status != "full":
            continue
        for st in extremes:
            got = policy.decide(st, scene=scene_id).act
            if got not in spec.must_act:
                violated.append(f"{scene_id}:{got}∉{list(spec.must_act)}")
    check("★★ 状态再极端也选不出 must_act 之外的动作（结构保证）", not violated,
          f"越界：{violated[:3]}")

    # 被骂 → 求解格：状态想把 refuse/deflect 抬起来，但集合里没有，选不到
    angry, _ = es.apply_event(schema, baseline, "scolded_harshly", rng=es.seeded_rng("u", "h"))
    dec = policy.decide(angry, scene="solve_user")
    check("★★ 被骂太狠 + 求解格 → 仍然是 answer（集合里没有 refuse）",
          dec.act == "answer", f"实际 {dec.act}")
    check("★ 但状态确实动了（refuse/deflect 权重被抬起）",
          dec.weights["refuse"] > 1.0 and dec.weights["deflect"] > 1.0,
          f"refuse={dec.weights['refuse']:.3f} deflect={dec.weights['deflect']:.3f}")

    # 掩码与场合的交集：用户低落时 scold 被禁 → 集合里只剩 state
    dec = policy.decide(baseline, scene="share_third_party", scenario={"user_distress": True})
    check("★★ 用户低落 + 分享第三方 → 选 state（scold 被掩码禁掉）",
          dec.act == "state", f"实际 {dec.act}")

    # 姿态：默认 / 升级 / 闸门兜底
    dec = policy.decide(baseline, scene="share_third_party")
    check("★ 分享第三方默认姿态 = 轻蔑", dec.stance == "scorn", f"实际 {dec.stance}")
    dec = policy.decide(baseline, scene="share_third_party", triggers=("harm_to_weaker",))
    check("★★ 命中 harm_to_weaker → 升成怒（嫉恶如仇）", dec.stance == "anger", f"实际 {dec.stance}")
    check("★★ 怒仍然只到轻", dec.level == "light", f"实际 {dec.level}")
    dec = policy.decide(baseline, scene="joke_self", events=("praised_sincerely",))
    check("★ 被夸 → 害羞（不是怒）", dec.stance == "shy", f"实际 {dec.stance}")
    check("★★ 主行为已经是骂时，不许再加'先顶一句'的添头（否则是两句骂）",
          dec.act == "scold" and dec.preface_act is None,
          f"act={dec.act} preface={dec.preface_act}")
    dec_answer = policy.decide(baseline, scene="solve_user", events=("praised_sincerely",))
    check("★ 主行为不是骂时，被夸仍然加添头（先顶一句再答）",
          dec_answer.act == "answer" and dec_answer.preface_act == "scold",
          f"act={dec_answer.act} preface={dec_answer.preface_act}")
    dec = policy.decide(baseline, scene="joke_self")
    check("★★ 没有互怼许可 → 姿态从喜变害羞（不是硬逗）", dec.stance == "shy",
          f"实际 {dec.stance}")
    opened = baseline.copy()
    opened.values["banter_permission"] = schema.dims["banter_permission"].high
    dec = policy.decide(opened, scene="joke_self")
    check("★ 有许可 → 姿态回到喜（可以逗）", dec.stance == "joy", f"实际 {dec.stance}")

    # 平淡不带强度
    dec = policy.decide(baseline, scene="solve_user")
    check("★★ 平淡 → level 为 None（不是'轻'）", dec.stance == "plain" and dec.level is None,
          f"stance={dec.stance} level={dec.level}")
    check("★ 规则层不会产出'中'",
          all(policy.decide(s, scene=sid).level in (None, "light")
              for sid in policy.scenes for s in extremes),
          "出现了 medium")

    # stub：不评分，直接取兜底
    dec = policy.decide(baseline, scene="probe_self")
    check("★★ 越界格（stub）→ 直接拒绝，不评分", dec.act == "refuse", f"实际 {dec.act}")
    check("★ stub 的兜底说明写进了 notes（不静默）",
          any("stub" in n for n in dec.notes), f"实际 {dec.notes}")
    dec = policy.decide(angry, scene="vague_user")
    check("★★ 含糊格（stub）→ 即使被骂也强制问清", dec.act == "ask", f"实际 {dec.act}")

    # 诚实失败
    try:
        policy.decide(baseline, scene="no_such_scene")
        threw = False
    except KeyError:
        threw = True
    check("★★ 未定义的场合 → KeyError（不许在代码里临时造）", threw, "没抛")

    # ---------------------------------------------------------------- 16
    section("16. certainty：确定性只收窄分布，不改方向和均值")
    #
    # sd(c) = sd_at_one + (sd_at_zero - sd_at_one) * (1 - c)
    # 判据：均值不动、c=1 时 sd 明显更小、c=0.5 等价于旧的固定 sd。
    import statistics

    def spread(c: float, n: int = 200) -> tuple[float, float]:
        vals = []
        for i in range(n):
            st, _ = es.apply_event(schema, baseline, "scolded",
                                   rng=es.seeded_rng("u", f"c{c}-{i}"), certainty=c)
            vals.append(st.values["mood.negative"] - baseline.values["mood.negative"])
        return statistics.mean(vals), statistics.pstdev(vals)

    m0, s0 = spread(0.0)
    m5, s5 = spread(0.5)
    m1, s1 = spread(1.0)
    check("★★ c=1 的散布明显小于 c=0（确定性越高越窄）", s1 < s0 * 0.5,
          f"sd(c=1)={s1:.4f} vs sd(c=0)={s0:.4f}")
    check("★ 三种确定性的均值基本一致（确定性不改幅度）",
          max(m0, m5, m1) - min(m0, m5, m1) < 0.01,
          f"均值 {m0:.4f} / {m5:.4f} / {m1:.4f}")
    check("★★ c=0.5 是等价点（算出来的 sd 等于旧的固定 sd，约 0.02）",
          0.014 <= s5 <= 0.026, f"sd(c=0.5)={s5:.4f}")

    mag = schema.events["scolded"].effects[0].magnitude
    check("★ sd_for(1.0) = sd_at_one", abs(mag.sd_for(1.0) - mag.sd_at_one) < 1e-12,
          f"{mag.sd_for(1.0)} vs {mag.sd_at_one}")
    check("★ sd_for(0.0) = sd_at_zero", abs(mag.sd_for(0.0) - mag.sd_at_zero) < 1e-12,
          f"{mag.sd_for(0.0)} vs {mag.sd_at_zero}")
    check("★ 越界的 certainty 会被夹（2.0 当 1.0、-1 当 0.0）",
          mag.sd_for(2.0) == mag.sd_for(1.0) and mag.sd_for(-1.0) == mag.sd_for(0.0),
          "夹取失效")
    check("★★ 退化分布（不抽）无视 certainty：值恒定",
          all(abs(es.apply_event(schema, baseline, "scolded_harshly",
                                 rng=es.seeded_rng("u", f"d{i}"), certainty=c)[1][0].magnitude - 30.0) < 1e-12
              for i, c in enumerate((0.0, 0.5, 1.0))),
          "退化分布被 certainty 影响了")

    # ---------------------------------------------------------------- 17
    section("17. 受管参数：改一次全变 → 必须走授权 + 冷却 + 审计")
    #
    # 这三个参数住在 schema 里（不是 config），所以改动写进覆盖文件，
    # 由 `Schema.load()` 叠在 YAML 之上。这里验的是一条闭环：
    #   写入 → 生效 → 越界被拒 → 撤销回默认 → 审计有记录
    import json
    import tempfile

    import config
    import store.config_governor as gov_mod

    check("★★ 三个情绪参数都在受管名单里",
          {"wiring_strength", "situational_base_table", "trigger_weight"}
          <= set(gov_mod.MANAGED_PARAMS),
          f"实际 {gov_mod.MANAGED_PARAMS}")

    tmp_dir = Path(tempfile.mkdtemp(prefix="scml_emotion_gov_"))
    old_path, old_db = config.EMOTION_OVERRIDE_PATH, getattr(config, "LOG_DB_PATH", None)
    real_override_existed = Path(old_path).exists()
    try:
        config.EMOTION_OVERRIDE_PATH = tmp_dir / "policy_overrides.json"
        config.LOG_DB_PATH = tmp_dir / "gov.db"
        gov = gov_mod.ConfigGovernor(db_path=tmp_dir / "gov.db")

        # 越界直接拒，不夹紧
        decision, audit = gov.force_set_emotion("wiring_strength", 0.95, reason="越界测试")
        check("★★ 越界被拒（不夹紧）", decision.allowed is False and audit is None,
              f"{decision.reason}")

        # 合法写入
        decision, audit = gov.force_set_emotion(
            "situational_base_table",
            {"share_third_party": {"scold": 0.6, "state": 1.0}},
            reason="把'只给看法'调得比'一起骂'更重",
        )
        check("★ 合法写入通过并有审计 id", decision.allowed and bool(audit),
              f"{decision.reason} / {audit}")

        reloaded = es.Schema.load()
        cell = next(c for c in reloaded.raw["scenes"]["cells"] if c["id"] == "share_third_party")
        check("★★ 覆盖真的生效了（引擎读到了新表）",
              abs(cell["base"]["state"] - 1.0) < 1e-12 and abs(cell["base"]["scold"] - 0.6) < 1e-12,
              f"实际 {cell['base']}")
        dec = ep.Policy.from_schema(reloaded).decide(
            es.EmotionState.from_baseline(reloaded), scene="share_third_party"
        )
        check("★★ 生效到行为上（该场合从'骂'变成'陈述'）", dec.act == "state", f"实际 {dec.act}")

        # 覆盖把 must_act 挤掉 → 装配时就该炸，而不是静默少一个候选
        gov2 = gov_mod.ConfigGovernor(db_path=tmp_dir / "gov2.db")
        gov2.force_set_emotion(
            "situational_base_table", {"share_third_party": {"scold": 1.0}}, reason="故意漏掉 state"
        )
        try:
            es.Schema.load()
            threw = False
        except ValueError:
            threw = True
        check("★★ 覆盖漏掉 must_act 里的动作 → 装配时直接报错（不静默）", threw, "没报错")

        # 撤销 → 回到默认
        gov3 = gov_mod.ConfigGovernor(db_path=tmp_dir / "gov3.db")
        d3, _ = gov3.clear_emotion_override("situational_base_table", reason="撤销测试")
        check("★ 撤销被接受", d3.allowed, d3.reason)
        back = es.Schema.load()
        cell_back = next(c for c in back.raw["scenes"]["cells"] if c["id"] == "share_third_party")
        check("★★ 撤销后回到 YAML 默认值（可回滚）",
              abs(cell_back["base"]["scold"] - 1.0) < 1e-12, f"实际 {cell_back['base']}")

        # 审计：改过一次就该留痕
        hist = gov.history("situational_base_table")
        check("★★ 审计有记录（谁改的、为什么、从什么到什么）",
              bool(hist) and hist[0].get("reason"),
              f"实际 {hist[:1]}")

        # 冷却期：先成功改一次，紧接着再改 → 要么走紧急通道，要么被拒
        first, _ = gov.force_set_emotion("wiring_strength", 0.5, reason="先改一次")
        check("★ 第一次改（从没改过）被允许", first.allowed, first.reason)
        d4, _ = gov.force_set_emotion("wiring_strength", 0.6, reason="紧接着再改")
        check("★★ 冷却期生效（要么走紧急通道，要么被拒）",
              (not d4.allowed) or d4.forced, f"{d4.reason} forced={d4.forced}")
    finally:
        config.EMOTION_OVERRIDE_PATH = old_path
        if old_db is not None:
            config.LOG_DB_PATH = old_db
        import shutil

        shutil.rmtree(tmp_dir, ignore_errors=True)
        check("★ 测试没碰真实覆盖文件（现场干净）",
              Path(old_path).exists() == real_override_existed,
              f"真实路径 {old_path} 的存在性变了")

    # ---------------------------------------------------------------- 汇总
    print(f"\n{'=' * 50}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"SCML-VERIFY passed={_passed} failed={_failed}")
    return 1 if _failed else 0


if __name__ == "__main__":
    _INJECTED = os.environ.get("SCML_INJECT")
    if _INJECTED:
        fn = _INJECTIONS.get(_INJECTED)
        if fn is None:
            print(f"未知的注入名：{_INJECTED}（可用：{sorted(_INJECTIONS)}）")
            sys.exit(3)
        fn()
    sys.exit(main())
