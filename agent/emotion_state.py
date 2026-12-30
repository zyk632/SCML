"""情绪状态：**一个向量**，不是几个标量（schema_v3 的 `state_vector` 实现）。

## 它解决什么问题

把"今天爽不爽 / 堵不堵 / 跟这人熟不熟 / 喜不喜欢他"这些**会变**的量
收进一个长度固定、顺序固定的向量里，并且用**一条更新路径**处理所有维度：

    x ← clamp(x + sign·mag·resistance, low, high)

不这么写会怎样：以前每个量一套特例代码（心情一套、关系一套、边界一套），
加一个维度就要动三处，而且口径很快就不一致了。

## 边界（这一层不管什么）

- **不做决策**：这里只维护状态，选动作在 `agent/emotion_policy.py`；
- **不存储**：不碰 SQLite。持久化由调用方负责（`store/` 是唯一碰 SQL 的地方，规范 §二.2）；
- **不做 mask**：`user_distress` / `group_chat` 虽然也在向量里，但"能不能做"是策略层的事。

## 三个容易搞错的地方（都踩过）

1. **`sign` 是"这个数值增还是减"，不是"事件好坏"**。
   被骂 → `mood.negative` 要**变大**（+1）；同一事件对 `affinity` 才是 −1。
   把 sign 当成事件好坏，会让"被骂之后她反而没那么消极"——语义 bug，不报错。

2. **单位只在边界转一次**。事件幅度用"分"（0-100）写，状态用 `[0,1]` 存，
   `unit_scale=100` 只在算 delta 时除一次。混用会让一次事件顶满整根轴（实测 Δ/量程 250%~690%）。

3. **计数量不许插值**。`banter_permission` / `familiarity` 是**可数**的证据，
   随机化或加阻力会得出"接了 1.33 次梗"这种没法审计的数，所以它们：
   用 `degenerate`（单点整数）、不加阻力、最后取整。

## 已知弱点

- **正态是硬截断**，不是严格的截断正态：越界时直接夹到边界，会让边界附近概率偏大。
  为什么接受：重采样可能循环、也没法保证可复现；而幅度本来就有上限，边界偏大无害。
  代价要看得见——`Delta.clipped` 会把这件事记下来。
- **`seeded_rng` 用 sha256 而不是 `hash()`**：Python 的 `hash()` 每个进程加盐，
  用它做种子会让"同样的输入回放出不同的值"，那等于没有可复现性。
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schema_v3.yaml"

# 计数维度：整数证据，不插值、不加阻力（见模块 docstring 第 3 条）
_RISKIEST_HALF = 1e-9


# ---------------------------------------------------------------- schema 解析


@dataclass(frozen=True)
class DimSpec:
    """一个状态维度。范围与 baseline 只在 schema 的 `state_vector.dims` 定义一次。"""

    id: str
    low: float
    high: float
    baseline: float
    update: str
    owner: str
    has_noise: bool
    is_mask: bool
    is_count: bool

    @property
    def half_range(self) -> float:
        """基线到更远那一侧边界的距离。阻力按它归一化。"""
        return max(self.high - self.baseline, self.baseline - self.low, _RISKIEST_HALF)

    def normalize(self, value: float) -> float:
        """把绝对值换成相对基线的偏差，落在 [-1, 1]：`(x - b) / half`。

        为什么要归一化：不同维度量程不同（`banter_permission` 0~3、`mood` 0.1~0.9），
        策略层要按"偏离了多少"来加权，不能按绝对值。
        """
        return (value - self.baseline) / self.half_range


@dataclass(frozen=True)
class Magnitude:
    """一个幅度分布。

    `normal` 用 **sd 吃确定性**，而不是写死一个 sd：

        sd(c) = sd_at_one + (sd_at_zero - sd_at_one) * (1 - c)

    - `c=1` → `sd=sd_at_one`（很窄，几乎必然取到 mean）
    - `c=0` → `sd=sd_at_zero`（很散，可轻可重）
    - `sd_at_one→0` 时**退化为一个点** —— 所以"写死"是这条公式的极限，不是另一种分布。

    `certainty` 由**事件分类器**给（同一个事件，这次有多确定）。这样"被骂得很重"
    不需要单独一个事件 id，只要把 certainty 抬高，sd 就自动收窄。
    """

    distribution: str          # normal | degenerate
    mean: float = 0.0
    sd_at_one: float = 0.0
    sd_at_zero: float = 0.0
    trunc: tuple[float, float] = (0.0, 0.0)
    value: float = 0.0

    def sd_for(self, certainty: float) -> float:
        """确定性 → 标准差。clamp 到 [0,1]，超出范围不算错（分类器可能给 0.0x）。"""
        c = min(max(float(certainty), 0.0), 1.0)
        return self.sd_at_one + (self.sd_at_zero - self.sd_at_one) * (1.0 - c)

    def sample(self, rng: random.Random, certainty: float = 0.5) -> tuple[float, bool]:
        """抽一个幅度（单位：分，或计数）。返回 (值, 是否被截断)。"""
        if self.distribution == "degenerate":
            return self.value, False
        raw = rng.gauss(self.mean, self.sd_for(certainty))
        lo, hi = self.trunc
        if raw < lo:
            return lo, True
        if raw > hi:
            return hi, True
        return raw, False


@dataclass(frozen=True)
class Effect:
    """事件 → 某一个维度。方向 (sign) 挂在这里，不是挂在事件上。"""

    dim: str
    sign: int
    magnitude: Magnitude


@dataclass(frozen=True)
class EventSpec:
    id: str
    effects: tuple[Effect, ...]


@dataclass(frozen=True)
class Delta:
    """一次状态变动的台账记录（schema `governance.online_update_rules` 要求可回放）。"""

    event_id: str
    dim: str
    sign: int
    magnitude: float
    delta: float
    before: float
    after: float
    clipped: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "dim": self.dim,
            "sign": self.sign,
            "magnitude": self.magnitude,
            "delta": self.delta,
            "before": self.before,
            "after": self.after,
            "clipped": self.clipped,
        }


@dataclass
class Schema:
    """`schema_v3.yaml` 里跟状态有关的那几段。"""

    schema_version: str
    policy_version: str
    unit_scale: float
    dims: dict[str, DimSpec]
    events: dict[str, EventSpec]
    decay: dict[str, Any]
    display_scale: float
    certainty_default: float = 0.5
    raw: dict[str, Any] = field(repr=False, default_factory=dict)

    @classmethod
    def load(cls, path: Path | str | None = None) -> "Schema":
        path = Path(path) if path else SCHEMA_PATH
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data = _apply_overrides(data, _read_overrides())
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Schema":
        randomizable = data["state_vector"]["randomizability"]
        count_ids = set(map(str, randomizable.get("degenerate_allowed", [])))

        dims: dict[str, DimSpec] = {}
        for item in data["state_vector"]["dims"]:
            dim_id = str(item["id"])
            dims[dim_id] = DimSpec(
                id=dim_id,
                low=float(item["low"]),
                high=float(item["high"]),
                baseline=float(item["baseline"]),
                update=str(item["update"]),
                owner=str(item["owner"]),
                has_noise=bool(item.get("noise", False)),
                is_mask=bool(item.get("mask", False)),
                is_count=dim_id in count_ids,
            )

        events: dict[str, EventSpec] = {}
        for item in data["event_effects"]["events"]:
            effects = []
            for ent in item["dims"]:
                mag = ent["magnitude"]
                effects.append(
                    Effect(
                        dim=str(ent["dim"]),
                        sign=int(ent["sign"]),
                        magnitude=Magnitude(
                            distribution=str(mag["distribution"]),
                            mean=float(mag.get("mean", 0.0)),
                            sd_at_one=float(mag.get("sd_at_one", 0.0)),
                            sd_at_zero=float(mag.get("sd_at_zero", 0.0)),
                            trunc=tuple(float(x) for x in mag.get("trunc", (0.0, 0.0))),  # type: ignore[arg-type]
                            value=float(mag.get("value", 0.0)),
                        ),
                    )
                )
            events[str(item["id"])] = EventSpec(id=str(item["id"]), effects=tuple(effects))

        scoring = data.get("scoring", {})
        normal_cfg = (
            data.get("event_effects", {})
            .get("magnitude", {})
            .get("distributions", {})
            .get("normal", {})
        )
        return cls(
            schema_version=str(data["schema_version"]),
            policy_version=str(data["schema_version"]),   # 状态变动的台账要记它
            unit_scale=float(scoring.get("unit_scale", 100)),
            dims=dims,
            events=events,
            decay=dict(data["mood"]["decay"]),
            display_scale=float(scoring.get("display_scale", 100)),
            certainty_default=float(normal_cfg.get("certainty_default", 0.5)),
            raw=data,
        )

    # -- 便利访问 ---------------------------------------------------------

    @property
    def dim_ids(self) -> tuple[str, ...]:
        return tuple(self.dims)

    @property
    def count_dims(self) -> frozenset[str]:
        return frozenset(d for d, spec in self.dims.items() if spec.is_count)

    @property
    def mask_dims(self) -> frozenset[str]:
        return frozenset(d for d, spec in self.dims.items() if spec.is_mask)


# ---------------------------------------------------------------- 受管参数的覆盖
#
# 三个"改一次所有轮次都变"的参数（`wiring_strength` / `situational_base_table` /
# `trigger_weight`）**不能直接改 YAML**：YAML 带大量注释，机器回写会把注释弄没。
# 所以改动写进一份覆盖文件（`config.EMOTION_OVERRIDE_PATH`），在这里叠上去。
# 删掉覆盖文件 = 回到默认值 —— 这是"可回滚"最省事的实现。
#
# ⚠️ 覆盖只由 `store/config_governor.py` 的 `force_set_emotion` 写入（带冷却期与审计）。
#   这里只负责**读**，不做任何准入判断。


def _read_overrides() -> dict[str, Any]:
    """读覆盖文件。读不到/坏了就当空，并明确说一句（绝不静默影响行为）。"""
    try:
        import config
    except Exception:      # noqa: BLE001 —— 没有 config 时（比如单独跑本模块）就用默认值
        return {}
    path = getattr(config, "EMOTION_OVERRIDE_PATH", None)
    if not path:
        return {}
    path = Path(path)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"[!] 情绪参数覆盖文件读不出来，已忽略：{path}（{exc}）")
        return {}
    return data if isinstance(data, dict) else {}


def _apply_overrides(data: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """把覆盖叠到 schema 上。**覆盖后立刻自检**，否则就是"改了但没生效"的静默失败。"""
    if not overrides:
        return data

    if "wiring_strength" in overrides:
        data["wiring"]["default_strength"] = float(overrides["wiring_strength"])

    if "situational_base_table" in overrides:
        # 整格替换（不是合并）：换一张表就该是换，半合会让人猜"到底哪份生效"
        for cell in data["scenes"]["cells"]:
            replaced = overrides["situational_base_table"].get(str(cell["id"]))
            if replaced:
                cell["base"] = {str(k): float(v) for k, v in replaced.items()}
                missing = [a for a in cell["must_act"] if a not in cell["base"]]
                if missing:
                    # 覆盖把 must_act 里的动作挤没了 → 那个动作永远选不到
                    raise ValueError(
                        f"覆盖后场合 {cell['id']} 的 must_act 里 {missing} 没有基础分 —— "
                        "它们永远不会被选中（覆盖必须覆盖到 must_act 全集）"
                    )

    if "trigger_weight" in overrides:
        for trig in data["triggers"]["values"]:
            new_weight = overrides["trigger_weight"].get(str(trig["id"]))
            if new_weight is not None:
                trig["weight"] = new_weight

    return data


# ---------------------------------------------------------------- 随机源


def seeded_rng(*parts: object) -> random.Random:
    """按给定成分生成**可复现**的随机源。

    为什么不用 `hash()`：Python 的字符串 hash 每个进程加盐（`PYTHONHASHSEED`），
    同一个 (user, date) 换个进程就是另一个种子 —— "可回放"就成了一句空话。
    sha256 是稳定的。
    """
    payload = "|".join(str(p) for p in parts).encode("utf-8")
    digest = hashlib.sha256(payload).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


# ---------------------------------------------------------------- 状态


@dataclass
class EmotionState:
    """状态向量本身。`values` 的键必须与 schema 的 dim 一一对应。"""

    values: dict[str, float]

    @classmethod
    def from_baseline(cls, schema: Schema, overrides: dict[str, float] | None = None) -> "EmotionState":
        values = {dim_id: spec.baseline for dim_id, spec in schema.dims.items()}
        for key, val in (overrides or {}).items():
            if key not in values:
                raise KeyError(f"没有这个状态维度：{key}")
            values[key] = float(val)
        return cls(values=_clamp_all(schema, values))

    def copy(self) -> "EmotionState":
        return EmotionState(values=dict(self.values))

    def centered(self, schema: Schema) -> dict[str, float]:
        """零中心：喂给决策层的必须偏离量 `(x - b)`，全中性时全 0。

        这是"中性不改变行为"的唯一保证 —— 早期版本用 `0.5 + 0.5x` 当倍率，
        中性时得到 1.21，等于默认行为被悄悄改掉了（交接坑 #2）。
        """
        return {dim_id: spec.normalize(self.values[dim_id]) for dim_id, spec in schema.dims.items()}

    def display(self, schema: Schema) -> dict[str, float]:
        """给人看的 0-100。只在展示层用，不参与计算。"""
        return {dim_id: round(val * schema.display_scale, 1) for dim_id, val in self.values.items()}


def _clamp_all(schema: Schema, values: dict[str, float]) -> dict[str, float]:
    out: dict[str, float] = {}
    for dim_id, val in values.items():
        spec = schema.dims[dim_id]
        out[dim_id] = min(max(float(val), spec.low), spec.high)
    return out


def resistance(spec: DimSpec, value: float) -> float:
    """越接近边界越推不动，返回 [0, 1]。

    公式 `1 - |x - b| / half`：在基线处是 1（正常推动），到边界是 0（推不动）。
    为什么需要它：没有这道阻力，连续几次同类事件就能把一根轴推到顶，
    然后"心情"就变成一个几乎不变的常数了。
    """
    if spec.is_count:
        return 1.0   # 计数不插值，见模块 docstring
    return max(0.0, 1.0 - abs(value - spec.baseline) / spec.half_range)


def apply_event(
    schema: Schema,
    state: EmotionState,
    event_id: str,
    *,
    rng: random.Random,
    certainty: float | None = None,
) -> tuple[EmotionState, list[Delta]]:
    """施加一个事件，返回 (新状态, 台账)。**原地不改 state**。

    一个事件可以同时影响多个维度、方向可以相反（被骂：消极↑、好感↓）。

    `certainty ∈ [0,1]` 由事件分类器给：这次有多确定。它只**收窄/放宽取样分布**，
    不改变方向、不改变均值 —— 也就是"同一件事，这次会不会更肯定"。
    不给就用 schema 的 `certainty_default`（0.5，等价于旧的固定 sd）。
    """
    spec = schema.events.get(event_id)
    if spec is None:
        raise KeyError(f"未定义的事件：{event_id}（先写进 schema，别在代码里临时造）")

    c = schema.certainty_default if certainty is None else float(certainty)
    new_values = dict(state.values)
    deltas: list[Delta] = []

    for eff in spec.effects:
        dim = schema.dims.get(eff.dim)
        if dim is None:
            raise KeyError(f"事件 {event_id} 指向未知维度：{eff.dim}")

        before = new_values[eff.dim]
        raw_mag, clipped = eff.magnitude.sample(rng, c)

        if dim.is_count:
            # 计数：整数、不加阻力（否则会得到 1.33 次接梗）
            delta = eff.sign * raw_mag
            after = before + delta
        else:
            mag = raw_mag / schema.unit_scale      # 分 → 状态单位，只在这里除一次
            delta = eff.sign * mag * resistance(dim, before)
            after = before + delta

        clamped = min(max(after, dim.low), dim.high)
        if dim.is_count:
            clamped = float(round(clamped))
        hit_edge = abs(clamped - after) > 1e-12

        new_values[eff.dim] = clamped
        deltas.append(
            Delta(
                event_id=event_id,
                dim=eff.dim,
                sign=eff.sign,
                magnitude=raw_mag,
                delta=clamped - before,
                before=before,
                after=clamped,
                clipped=clipped or hit_edge,
            )
        )

    return EmotionState(values=new_values), deltas


def apply_decay(
    schema: Schema,
    state: EmotionState,
    *,
    turns: int = 0,
    hours: float = 0.0,
) -> EmotionState:
    """心情回正：`b + (x - b)·exp(-turns/τt)·exp(-hours/τh)`，超 7 天直接归基线。

    只作用于 `update == event_and_decay` 的维度（心情两根轴）。
    为什么只数用户消息：机器人自说自话不该把心情消化掉（决策记录 89.2）。
    """
    if turns < 0 or hours < 0:
        raise ValueError("turns / hours 不能为负")

    cfg = schema.decay
    turn_tau = float(cfg["turn_tau"])
    hour_tau = float(cfg["hour_tau"])
    reset_after = float(cfg["reset_after_hours"])

    values = dict(state.values)
    for dim_id, spec in schema.dims.items():
        if spec.update != "event_and_decay":
            continue
        if hours >= reset_after:
            values[dim_id] = spec.baseline
            continue
        factor = math.exp(-turns / turn_tau) * math.exp(-hours / hour_tau)
        values[dim_id] = spec.baseline + (values[dim_id] - spec.baseline) * factor
    return EmotionState(values=_clamp_all(schema, values))


def add_noise(
    schema: Schema,
    centered: dict[str, float],
    *,
    rng: random.Random,
) -> dict[str, float]:
    """每轮输入噪声 `ε ~ N(0, σ)`，加在**零中心后的输入**上。

    它是唯一"方向也随机"的地方，理由：它不是事件，是"今天的她有点不一样"。
    三条硬限制来自 schema：`sigma <= sigma_max`、只打破平局、**不许驱动 mask / must_act**。
    """
    cfg = schema.raw["noise"]["per_turn"]
    sigma = float(cfg["sigma"])
    sigma_max = float(cfg.get("sigma_max", sigma))
    if sigma > sigma_max:
        raise ValueError(f"噪声 sigma={sigma} 超过 sigma_max={sigma_max}（会变成随机性格）")

    out = {}
    for dim_id, dev in centered.items():
        spec = schema.dims[dim_id]
        if spec.is_mask:
            out[dim_id] = dev          # mask 不加噪声：那不是味道，是安全
            continue
        out[dim_id] = dev + rng.gauss(0.0, sigma)
    return out
