"""决策：向量进、输出向量出（schema_v3 的 `wiring` / `masks` / `constraints` 实现）。

## 它解决什么问题

把"状态向量"翻译成**这一轮怎么接**：选哪个行为、多长、什么不能做。

写法上刻意保留一个等价关系：

    Π(1 + sign·strength·d)  ≈  exp(Σ sign·strength·d)

也就是说**旧的"乘区"就是权重手填的线性头**。现在 v1 手填，P3 换成拟合权重，
结构不用改（决策记录 §91.12.3）。

## 边界（这一层不管什么）

- **不维护状态**（那是 `agent/emotion_state.py`）；
- **不决定姿态**：`stance / preface_act / level / target` 需要"情境 → 姿态"的表，
  那张表还没设计（现在只给出 `signals` 供上层用），所以本模块只决定 `act` 与 `verbosity`；
- **不生成文字**：输出是一份计划，注入提示词由调用方做。

## 两个必须记住的语义

1. `at` 永远是同一个方向的触发条件：**`value >= at` 才算触发**。
   `sign` 只决定"触发之后效果朝哪边"，不参与触发判断。
   不这么统一的话，`late_night`（sign=-1, at=0.5）会被读成"夜里反而不降档"。
2. **mask 与 gate 是两类东西**：
   - `mask`（`masks` 段执行）是"能不能做"，硬禁；
   - `gate`（接线表里的形状）是"许可"，不满足直接 0 权重。
   两者都不吃 `weight_clamp` —— 夹取只作用于"改味道"的连乘。

## 已知弱点

- **`base_scores` 现在是均匀的 1.0**，也就是"没有情境先验"。
  真正的情境基础分表（`situational_base_table`）还没设计，属于 `AI建议` 档；
  在它定下来之前，`decide()` 的结果只能反映状态的影响，不能当成最终行为。
- **`stance` 相关目标只产出 `signals`**（`stance_pref` 等），不参与打分 ——
  因为"情境 → 姿态"表不存在，硬编会把设计决策偷偷写进代码。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from agent.emotion_state import EmotionState, Schema, seeded_rng

# 权重允许的夹取范围（来自 schema `wiring.weight_clamp`）
_DEFAULT_CLAMP = (0.5, 1.5)


@dataclass(frozen=True)
class WireEntry:
    """一条接线：某个状态维度影响某个落点，带方向、形状、力度。"""

    dim: str
    targets: tuple[str, ...]
    sign: int
    shape: str
    strength: float
    at: float | None = None
    saturate_at: float | None = None


@dataclass(frozen=True)
class Interaction:
    """两个维度的交互项。

    形式 `factor *= 1 + w·d1·d2`。二阶差分 `f(+,+) − f(+,−) − f(−,+) + f(−,−)` 的符号
    就是 `w` 的符号：正 = 互补（1+1>2），负 = 替代（1+1<2）。

    **为什么由人定而不是学**：估一个二阶导数需要的样本量比主效应高一个量级，
    而现在 200 条里连"轻蔑/慰藉"都是 0 条。
    """

    id: str
    dims: tuple[str, str]
    w: float
    target: str


@dataclass(frozen=True)
class MaskRule:
    """一条掩码：某个标志亮起时，禁掉哪些行为 / 哪些风格。"""

    name: str
    forbid_acts: tuple[str, ...]
    forbid_style: tuple[str, ...]
    allow_acts: tuple[str, ...]
    require: str | None = None


@dataclass(frozen=True)
class SceneSpec:
    """一个场合（意图 × target）。

    `must_act` 是**可接受动作的集合**：打分只在集合内进行。
    所以"义务先于人格调制"是结构保证 —— 状态再极端也变不出集合外的动作。

    `status=stub` 的格子没有基础分，只有兜底（数据不够，先防被错误归并）。
    """

    id: str
    intent: str
    target: str
    status: str
    must_act: tuple[str, ...]
    base: dict[str, float]
    stance_default: str | None = None
    stance_upgrades: tuple[dict[str, str], ...] = ()
    gate_fallback: dict[str, str] | None = None
    fallback: dict[str, Any] | None = None


@dataclass
class Decision:
    """一份应答计划（不含文字）。"""

    act: str
    verbosity: str
    weights: dict[str, float]
    signals: dict[str, float]
    derived: dict[str, float]
    forbidden_acts: tuple[str, ...]
    forbidden_style: tuple[str, ...]
    scene: str | None = None
    stance: str | None = None
    level: str | None = None
    preface_act: str | None = None
    target: str | None = None
    applied: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scene": self.scene,
            "act": self.act,
            "preface_act": self.preface_act,
            "stance": self.stance,
            "level": self.level,
            "target": self.target,
            "verbosity": self.verbosity,
            "weights": {k: round(v, 4) for k, v in self.weights.items()},
            "signals": {k: round(v, 4) for k, v in self.signals.items()},
            "derived": {k: round(v, 4) for k, v in self.derived.items()},
            "forbidden_acts": list(self.forbidden_acts),
            "forbidden_style": list(self.forbidden_style),
            "notes": list(self.notes),
        }


@dataclass
class Policy:
    """装配好的策略：接线表 + 掩码 + 夹取范围。"""

    schema: Schema
    entries: tuple[WireEntry, ...]
    interactions: tuple[Interaction, ...]
    scenes: dict[str, SceneSpec]
    masks: dict[str, MaskRule]
    acts: tuple[str, ...]
    derived_names: tuple[str, ...]
    head_names: tuple[str, ...]
    semantic_names: tuple[str, ...]
    weight_clamp: tuple[float, float]
    default_strength: float

    @classmethod
    def from_schema(cls, schema: Schema) -> "Policy":
        raw = schema.raw
        wiring = raw["wiring"]
        entries: list[WireEntry] = []
        default_strength = float(wiring.get("default_strength", 0.4))
        for item in wiring["entries"]:
            targets = tuple(t.strip() for t in str(item["target"]).split(",") if t.strip())
            entries.append(
                WireEntry(
                    dim=str(item["dim"]),
                    targets=targets,
                    sign=int(item["sign"]),
                    shape=str(item["shape"]),
                    strength=float(item.get("strength", default_strength)),
                    at=None if item.get("at") is None else float(item["at"]),
                    saturate_at=None if item.get("saturate_at") is None else float(item["saturate_at"]),
                )
            )

        interactions: list[Interaction] = []
        for item in raw.get("interactions", {}).get("entries", []):
            dims = tuple(map(str, item["dims"]))
            interactions.append(
                Interaction(
                    id=str(item["id"]),
                    dims=(dims[0], dims[1]),
                    w=float(item["w"]),
                    target=str(item["target"]),
                )
            )

        masks: dict[str, MaskRule] = {}
        for name, cfg in raw.get("masks", {}).items():
            masks[str(name)] = MaskRule(
                name=str(name),
                forbid_acts=tuple(map(str, cfg.get("forbid_acts", []))),
                forbid_style=tuple(map(str, cfg.get("forbid_style", []))),
                allow_acts=tuple(map(str, cfg.get("allow_acts", []))),
                require=None if not cfg.get("require") else str(cfg["require"]),
            )

        scenes: dict[str, SceneSpec] = {}
        for cell in raw.get("scenes", {}).get("cells", []):
            stance_cfg = cell.get("stance") or {}
            scenes[str(cell["id"])] = SceneSpec(
                id=str(cell["id"]),
                intent=str(cell["intent"]),
                target=str(cell["target"]),
                status=str(cell.get("status", "full")),
                must_act=tuple(map(str, cell.get("must_act", []))),
                base={str(k): float(v) for k, v in (cell.get("base") or {}).items()},
                stance_default=None if not stance_cfg.get("default") else str(stance_cfg["default"]),
                stance_upgrades=tuple(
                    {"when": str(u["when"]), "to": str(u["to"])}
                    for u in (stance_cfg.get("upgrades") or [])
                ),
                gate_fallback=(
                    None if not stance_cfg.get("if_gate_closed")
                    else {
                        "gate": str(stance_cfg["if_gate_closed"]["gate"]),
                        "to": str(stance_cfg["if_gate_closed"]["to"]),
                    }
                ),
                fallback=cell.get("fallback"),
            )

        vocab = wiring.get("target_vocabulary", {})
        heads = tuple(map(str, vocab.get("heads", [])))
        derived = tuple(map(str, vocab.get("derived", [])))
        semantic = tuple(map(str, vocab.get("semantic", [])))
        clamp = tuple(float(x) for x in wiring.get("weight_clamp", _DEFAULT_CLAMP))

        return cls(
            schema=schema,
            entries=tuple(entries),
            interactions=tuple(interactions),
            scenes=scenes,
            masks=masks,
            acts=tuple(v["id"] for v in raw["acts"]["values"]),
            derived_names=derived,
            head_names=heads,
            semantic_names=semantic,
            weight_clamp=(clamp[0], clamp[1]),
            default_strength=default_strength,
        )

    # ------------------------------------------------------------------ 打分


    def _factor(self, entry: WireEntry, value: float, dev: float) -> float:
        """一条接线对某个落点的倍率。**统一约定：`value >= at` 才算触发。**"""
        spec = self.schema.dims[entry.dim]
        strength = entry.strength

        if entry.shape == "gate":
            at = entry.at if entry.at is not None else spec.baseline
            return 1.0 if value >= at else 0.0

        if entry.shape == "mask":
            # 理论上不该出现在接线表里（mask 由 masks 段执行），兼容但不推荐
            return 0.0 if value >= 1.0 else 1.0

        if entry.shape == "step":
            at = entry.at if entry.at is not None else spec.baseline
            if value < at:
                return 1.0
            return 1.0 + entry.sign * strength

        if entry.shape == "saturating":
            cap = entry.saturate_at
            if cap is None:
                return 1.0 + entry.sign * strength * dev
            # 超过 saturate_at 的部分不再增加效果（双向对称），
            # 这是给"好感很高时反而'不用损也能亲'"留的非单调余地
            cap_dev = abs(cap - spec.baseline) / spec.half_range
            dev_eff = max(-cap_dev, min(cap_dev, dev))
            return 1.0 + entry.sign * strength * dev_eff

        return 1.0 + entry.sign * strength * dev      # linear

    def score(
        self,
        state: EmotionState,
        *,
        use_noise: bool = False,
        noise_seed: tuple[object, ...] = ("no-noise",),
        include_gates: bool = True,
    ) -> tuple[dict[str, float], dict[str, float], dict[str, float], list[dict[str, Any]]]:
        """返回 (行为权重, 派生谓词权重, 语义信号, 逐条贡献明细)。

        三类落点分开，是因为它们的用法不同：
        - 行为权重 → argmax 选 act；
        - 派生谓词（贫嘴/干损）→ 要等姿态定了才有意义，先算出来给上层；
        - 语义信号（主动关心/语气偏好）→ 由上层决定怎么用，本层不猜。

        `include_gates=False` 只给**探针**用：闸门是 0/1，二维扫描时四角可能全落在
        许可之下 → 到处是 0，交互项就测不出来了。跳过闸门才能测到"软因子之间的二阶差分"。
        """
        centered = state.centered(self.schema)
        if use_noise:
            centered = _noisy(self.schema, centered, noise_seed)

        weights = {name: 1.0 for name in self.acts}
        derived = {name: 1.0 for name in self.derived_names}
        # 语义信号 + 输出头（verbosity 这类"头级"落点也走这里，不参与 act 打分）
        signals = {name: 1.0 for name in (*self.semantic_names, *self.head_names)}
        soft = {**weights, **derived, **signals}
        gates = {name: 1.0 for name in soft}
        applied: list[dict[str, Any]] = []

        for entry in self.entries:
            spec = self.schema.dims[entry.dim]
            value = state.values[entry.dim]
            dev = centered[entry.dim]
            factor = self._factor(entry, value, dev)
            for target in entry.targets:
                if target not in soft:
                    # 落到未知目标 → 不许静默吞掉（规范 §二.3）
                    raise KeyError(
                        f"接线 {entry.dim} 指向未知落点 {target!r}"
                        "（schema 的 target_vocabulary 里没有它）"
                    )
                if entry.shape == "gate":
                    # ★ 闸门单独累乘：它是 0/1 的许可，**不许被 weight_clamp 抬回去**。
                    #   踩过：闸门算出的 0 被夹到 0.5，于是"许可为 0 时还能贫嘴"。
                    gates[target] *= factor
                else:
                    soft[target] *= factor
                applied.append(
                    {
                        "dim": entry.dim,
                        "target": target,
                        "value": round(value, 4),
                        "dev": round(dev, 4),
                        "factor": round(factor, 4),
                        "shape": entry.shape,
                    }
                )

        # ---- 交互项：两个维度同时变化时，效果不等于各自之和 ----
        #   为什么必须单独一段：加性模型（linear head）表达不了交互，
        #   而"好感高的人吵完架更容易和好"这类设计**就是**交互。
        for inter in self.interactions:
            dev1 = centered[inter.dims[0]]
            dev2 = centered[inter.dims[1]]
            factor = 1.0 + inter.w * dev1 * dev2
            if inter.target not in soft:
                raise KeyError(
                    f"交互 {inter.id} 指向未知落点 {inter.target!r}"
                    "（schema 的 target_vocabulary 里没有它）"
                )
            soft[inter.target] *= factor
            applied.append(
                {
                    "dim": "+".join(inter.dims),
                    "target": inter.target,
                    "value": None,
                    "dev": round(dev1 * dev2, 4),
                    "factor": round(factor, 4),
                    "shape": "interaction",
                    "w": inter.w,
                }
            )

        def final(name: str) -> float:
            # 先夹"改味道"的连乘，再乘闸门：顺序不能反
            gated = gates[name] if include_gates else 1.0
            return _clamp(soft[name], self.weight_clamp) * gated

        weights = {name: final(name) for name in self.acts}
        derived = {name: final(name) for name in self.derived_names}
        signals_out = {name: final(name) for name in signals}
        return weights, derived, signals_out, applied

    # ------------------------------------------------------------------ 决策


    def decide(
        self,
        state: EmotionState,
        scenario: Mapping[str, bool] | None = None,
        *,
        scene: str | None = None,
        events: tuple[str, ...] = (),
        triggers: tuple[str, ...] = (),
        base_scores: Mapping[str, float] | None = None,
        use_noise: bool = False,
        noise_seed: tuple[object, ...] = ("no-noise",),
    ) -> Decision:
        """选一个行为 + 姿态 + 长度。

        - **给了 `scene`**：走真实路径 —— 先按场合取 `must_act` 集合，再在集合内用
          `基础分 × 状态权重` 选。集合外的动作**结构上选不到**。
        - **不给 `scene`**：旧路径（均匀基底、全部动作参与），只给探针和单元测试用。

        `events` 是这一轮发生的事件 id（如 `praised_sincerely`），用于姿态升级与添头；
        `triggers` 是命中的雷点 id（如 `harm_to_weaker`）。
        """
        scenario = dict(scenario or {})
        weights, derived, signals, _applied = self.score(
            state, use_noise=use_noise, noise_seed=noise_seed
        )
        forbidden_acts, forbidden_style, notes = self._apply_masks(scenario)

        if scene is None:
            return self._decide_uniform(
                weights, derived, signals, forbidden_acts, forbidden_style, notes, base_scores
            )

        spec = self.scenes.get(scene)
        if spec is None:
            raise KeyError(f"未定义的场合：{scene}（先写进 schema.cells，别在代码里临时造）")

        candidates = [a for a in spec.must_act if a not in forbidden_acts]
        if not candidates:
            raise RuntimeError(
                f"场合 {scene} 的可接受动作全被掩码禁掉了："
                f"must_act={list(spec.must_act)} forbidden={forbidden_acts}"
            )

        if spec.status == "stub":
            # stub 没有基础分：不评分，取集合里第一个可用的（并在 note 里说清楚）
            act = candidates[0]
            stance = (spec.fallback or {}).get("stance")
            notes.append(
                f"场合 {scene} 是 stub（数据不够）：不评分，直接取 {act}"
                f"；{(spec.fallback or {}).get('note', '')}"
            )
        else:
            scored: list[tuple[float, int, str]] = []
            for order, a in enumerate(spec.must_act):
                if a not in candidates or a not in spec.base:
                    continue
                scored.append((spec.base[a] * weights[a], order, a))
            if not scored:
                raise RuntimeError(f"场合 {scene} 的候选动作为空（base 与 must_act 对不上）")
            scored.sort(key=lambda t: (-t[0], t[1]))
            act = scored[0][2]
            if len(scored) > 1 and abs(scored[1][0] - scored[0][0]) < 1e-9:
                notes.append(f"场合 {scene}: argmax 并列（{act} / {scored[1][2]}），按 must_act 顺序取前者")
            stance = self._stance_for(spec, derived, events, triggers, notes)

        level = self._level_for(stance, spec.target, notes)
        preface = self._preface_for(act, events)
        if spec.status == "full":
            notes.append(f"场合 {scene}（{spec.intent} × {spec.target}）：候选 {list(spec.must_act)}")

        return Decision(
            act=act,
            verbosity="normal" if signals.get("verbosity", 1.0) >= 1.0 else "brief",
            weights=weights,
            signals=signals,
            derived=derived,
            forbidden_acts=forbidden_acts,
            forbidden_style=forbidden_style,
            scene=spec.id,
            stance=stance,
            level=level,
            preface_act=preface,
            target=spec.target,
            applied=_applied,
            notes=notes,
        )

    # ---- 姿态 / 强度 / 添头 ---------------------------------------------

    def _stance_for(
        self,
        spec: SceneSpec,
        derived: Mapping[str, float],
        events: tuple[str, ...],
        triggers: tuple[str, ...],
        notes: list[str],
    ) -> str | None:
        """姿态 = 默认 → 事件/雷点升级 → 闸门兜底。

        闸门兜底**不新造阈值**：用派生谓词的中性点 1.0。闸门输出非 0 即 1，
        所以"闸门关（权重变 0）→ 换一个不依赖许可的姿态"是可判定的，不需要拍数字。
        """
        if spec.status != "full" or spec.stance_default is None:
            return (spec.fallback or {}).get("stance")

        seen = set(events) | set(triggers)
        for up in spec.stance_upgrades:
            if up["when"] in seen:
                notes.append(f"姿态升级：命中 {up['when']} → {up['to']}")
                return up["to"]

        if spec.gate_fallback:
            gate = spec.gate_fallback["gate"]
            if derived.get(gate, 1.0) <= 0.0:
                notes.append(f"闸门 {gate} 关闭 → 姿态改成 {spec.gate_fallback['to']}")
                return spec.gate_fallback["to"]

        return spec.stance_default

    def _level_for(self, stance: str | None, target: str, notes: list[str]) -> str | None:
        """强度：平淡 → None；怒 → 一律轻；其余先取轻，再按 target 上限夹一次。

        ⚠️ **规则层现在不产出"中"**：数据里那 3 条"中"全是喜，而"什么时候该到中"
        没有判据。等 P2 有了样本再加 —— 别凭空拍一个"中"出来。
        下面按 target 上限夹的逻辑保留着，是为了以后产出"中"时能立刻生效。
        """
        if stance is None or stance == "plain":
            return None
        order = {"light": 0, "medium": 1}
        want = "light"                       # 怒也是轻：`constraints.anger_max_level`
        ceiling = str(
            self.schema.raw["constraints"]["level_ceiling_by_target"].get(target, "light")
        )
        if order[want] <= order.get(ceiling, 0):
            return want
        notes.append(f"强度 {want} 超过 target={target} 的上限 {ceiling}，夹回 {ceiling}")
        return ceiling

    def _preface_for(self, act: str, events: tuple[str, ...]) -> str | None:
        """傲娇的"先顶一句"：被夸/被逗/被关心时加一个"骂"的添头。

        ⚠️ 主行为**已经是骂**的时候不加添头 —— 否则就是"先骂一句再骂一句"。
        这个 bug 是端到端跑出来才看见的（`act=scold` 同时 `preface=scold`）。
        """
        if act == "scold":
            return None
        triggers = {"praised_sincerely", "teased_playfully", "cared_about"}
        return "scold" if any(e in triggers for e in events) else None

    def _decide_uniform(
        self,
        weights: dict[str, float],
        derived: dict[str, float],
        signals: dict[str, float],
        forbidden_acts: tuple[str, ...],
        forbidden_style: tuple[str, ...],
        notes: list[str],
        base_scores: Mapping[str, float] | None,
    ) -> Decision:
        """旧路径：不给场合时的均匀基底（只给探针/单元测试用）。"""
        base = dict(base_scores or {})
        notes.append("未指定场合：base_scores 为均匀 1.0，结果只反映状态影响（仅供探针）")
        candidates: list[tuple[float, int, str]] = []
        for order, act in enumerate(self.acts):
            if act in forbidden_acts:
                continue
            candidates.append((float(base.get(act, 1.0)) * weights[act], order, act))
        if not candidates:
            raise RuntimeError(
                f"所有行为都被掩码禁掉了：forbidden={forbidden_acts}"
            )
        candidates.sort(key=lambda item: (-item[0], item[1]))
        best_score, _order, best_act = candidates[0]
        if len(candidates) > 1 and abs(candidates[1][0] - best_score) < 1e-9:
            notes.append(f"argmax 有并列（{best_act} / {candidates[1][2]}），按 schema 顺序取前者")
        return Decision(
            act=best_act,
            verbosity="normal" if signals.get("verbosity", 1.0) >= 1.0 else "brief",
            weights=weights,
            signals=signals,
            derived=derived,
            forbidden_acts=forbidden_acts,
            forbidden_style=forbidden_style,
            notes=notes,
        )

    def _apply_masks(
        self, scenario: Mapping[str, bool]
    ) -> tuple[tuple[str, ...], tuple[str, ...], list[str]]:
        """把亮起的掩码标志翻译成"禁哪些行为 / 禁哪些风格"。"""
        acts: list[str] = []
        style: list[str] = []
        notes: list[str] = []
        for name, rule in self.masks.items():
            if not scenario.get(name):
                continue
            acts.extend(rule.forbid_acts)
            style.extend(rule.forbid_style)
            if rule.require:
                notes.append(f"掩码 {name} 要求：{rule.require}")
        # allow_acts 在掩码亮起时优先于 forbid（例如群聊里允许一起损第三方）
        allowed: set[str] = set()
        for name, rule in self.masks.items():
            if scenario.get(name):
                allowed.update(rule.allow_acts)
        final_acts = tuple(a for a in dict.fromkeys(acts) if a not in allowed)
        return final_acts, tuple(dict.fromkeys(style)), notes


# ---------------------------------------------------------------- 小工具


def _clamp(value: float, bounds: tuple[float, float]) -> float:
    low, high = bounds
    return max(low, min(high, value))


def _noisy(schema: Schema, centered: dict[str, float], seed: tuple[object, ...]) -> dict[str, float]:
    """给零中心输入加每轮噪声（mask 维度不加）。"""
    cfg = schema.raw["noise"]["per_turn"]
    sigma = float(cfg["sigma"])
    rng = seeded_rng(*seed)
    out: dict[str, float] = {}
    for dim_id, dev in centered.items():
        spec = schema.dims[dim_id]
        out[dim_id] = dev if spec.is_mask else dev + rng.gauss(0.0, sigma)
    return out
