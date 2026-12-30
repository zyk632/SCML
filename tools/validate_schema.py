"""校验 `schema_v3.yaml`：它是全项目唯一的本体定义，坏了所有东西一起坏。

## 为什么需要一个脚本，而不是"我看着没问题"

`schema_v3.yaml` 被这些地方读：标注工具（`tools/coverage_audit.py`）、
`tools/apply_labels.py`、控制台、文档表格、将来的 `agent/mood.py`、
`agent/acting.py`、训练脚本。**任何一处定义漂移，训练出来的标签就有一处是错的，
而且很难发现**（交接坑 #10 就是这个）。

所以这些检查必须机器做：

| 检查 | 不查会怎样 |
|---|---|
| id 唯一、别名只引用存在的 id | 别名静默失效，标注时"嘴硬"变成一个不认识的词 |
| 已删别名不许复活 | `炸毛` 一旦复活就会偷偷加 30% 怒（历史事故） |
| 别名不许带第二个色彩 | 同上，色彩的权重全靠 `preface_act`/`second_stance` 表达 |
| `preface_act` 允许/禁止不打架 | 一个行为既是添头又是实质动作 |
| 强度上限表覆盖所有 target | 漏一个 target 就等于没有上限 |
| `medium_allowed_stances` 全是真姿态 | 拼错一个 id，那条限制静默失效 |
| 各类 samples 合计 = 数据集行数 | 统计快照和 schema 漂开了 |
| 标注列包含所有必填字段 | 标出来的表喂不进训练 |

## 跑法

    .venv\\Scripts\\python.exe tools/validate_schema.py

退出码 0 = 全过；1 = 有错（错误逐条打印，不中断）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "schema_v3.yaml"


def _schema_path() -> Path:
    """默认校验仓库里的 schema；传参可校验任意副本。

    为什么留这个口子：要证明"这个校验器真的会红"，就得喂它一个坏文件
    （`tools/gate_selfcheck_schema.py` 用）。也方便 CI 校验备份副本。
    """
    if len(sys.argv) > 1:
        return Path(sys.argv[1])
    return SCHEMA

# 注入 prompt 的 schema 版本；换了必须 bump（否则旧标签会被当成新标签用）
EXPECTED_TOP_KEYS = {
    "schema_version", "updated_at", "persona_id", "status",
    "acts", "preface_act", "stances", "second_stance", "intensities",
    "verbosity", "targets", "constraints", "aliases", "removed_aliases",
    "deprecated", "data_cleanup", "mood", "relations", "governance", "triggers",
    "scoring", "state_vector", "event_effects", "noise", "masks", "derived",
    "decision_layer", "strategy_variables", "wiring", "interactions", "scenes", "persona_layers",
    "profile_item", "outputs", "label_columns", "inputs", "dataset",
}

# 标注表必须有的列（少一个，训练脚本就读不到那个字段）
REQUIRED_LABEL_COLUMNS = {
    "idx", "thread_id", "annotator", "schema_version",
    "context", "user", "act", "stance", "level", "target",
}

# 每个头必须能在 values 里找到同名字段
REQUIRED_HEAD_NAMES = {"act", "stance", "level"}


class Checker:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.notes: list[str] = []

    def check(self, ok: bool, msg: str) -> None:
        if not ok:
            self.errors.append(msg)

    def note(self, msg: str) -> None:
        self.notes.append(msg)


def _ids(block: dict) -> list[str]:
    return [str(item["id"]) for item in block["values"]]


def main() -> int:
    c = Checker()
    raw = _schema_path().read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    c.check(isinstance(data, dict), "顶层不是 mapping —— YAML 结构坏了")
    if not isinstance(data, dict):
        return _report(c)

    # ---------------- 顶层键 ----------------
    missing = EXPECTED_TOP_KEYS - set(data)
    extra = set(data) - EXPECTED_TOP_KEYS
    c.check(not missing, f"缺少顶层键：{sorted(missing)}")
    if extra:
        c.note(f"多出的顶层键（不报错，确认是不是漏登记）：{sorted(extra)}")

    act_ids = _ids(data["acts"])
    stance_ids = _ids(data["stances"])
    level_ids = _ids(data["intensities"])
    target_ids = [str(t) for t in data["targets"]["values"]]
    trigger_ids = [str(t["id"]) for t in data["triggers"]["values"]]

    # ---------------- id 唯一 ----------------
    for name, ids in (("acts", act_ids), ("stances", stance_ids), ("intensities", level_ids)):
        dup = {i for i in ids if ids.count(i) > 1}
        c.check(not dup, f"{name} 有重复 id：{sorted(dup)}")

    # ---------------- 别名 ----------------
    defer_ids = {str(item["id"]) for item in data["intensities"].get("deferred", [])}
    for key, alias in data["aliases"].items():
        label = alias.get("label", key)
        c.check(alias.get("act") in act_ids,
                f"别名「{label}」的 act={alias.get('act')!r} 不在 acts 里")
        c.check(alias.get("stance") in stance_ids,
                f"别名「{label}」的 stance={alias.get('stance')!r} 不在 stances 里")
        c.check(alias.get("level") in level_ids,
                f"别名「{label}」的 level={alias.get('level')!r} 不在 intensities 里")
        # 别名不许注入不在合法集合里的第二个色彩
        c.check("stances" not in alias and "second_stance" not in alias,
                f"别名「{label}」带了第二个色彩字段 —— 别名只允许一个完整组合")

    # 已删别名不许以任何形式复活
    removed = {str(item["label"]) for item in data.get("removed_aliases", [])}
    revived = removed & {str(a.get("label", k)) for k, a in data["aliases"].items()}
    c.check(not revived, f"已删别名被复活：{sorted(revived)}（炸毛/羞怒/傲娇 会偷偷加怒）")

    # ---------------- 添头 ----------------
    pre = data["preface_act"]
    overlap = {str(v) for v in pre["values"]} & {str(v) for v in pre.get("forbidden", [])}
    c.check(not overlap, f"preface_act 的允许与禁止集合有交集：{sorted(overlap)}")
    for v in pre["values"]:
        c.check(v in act_ids, f"preface_act 的值 {v!r} 不是合法 act id")

    # ---------------- 强度 ----------------
    forbidden_levels = defer_ids | {"强"}
    for alias in data["aliases"].values():
        c.check(alias.get("level") not in forbidden_levels,
                f"别名「{alias.get('label')}」用了已禁用的强度 {alias.get('level')!r}")

    ceil = data["constraints"]["level_ceiling_by_target"]
    c.check(set(map(str, ceil)) == set(target_ids),
            f"level_ceiling_by_target 没覆盖所有 target：缺 {sorted(set(target_ids) - set(map(str, ceil)))}，"
            f"多 {sorted(set(map(str, ceil)) - set(target_ids))}")
    for t, lv in ceil.items():
        c.check(lv in level_ids, f"level_ceiling_by_target[{t}]={lv!r} 不是合法强度")
    c.check(data["constraints"].get("anger_max_level") in level_ids,
            "anger_max_level 不是合法强度")

    allowed_medium = data["constraints"]["medium_allowed_stances"]
    for s in allowed_medium:
        c.check(s in stance_ids, f"medium_allowed_stances 里的 {s!r} 不是合法 stance id")

    # 平淡不带强度
    c.check(data["constraints"].get("plain_has_no_level") is True,
            "plain_has_no_level 必须为 true（'轻度平淡'没有意义）")
    plain_id = next((v["id"] for v in data["stances"]["values"] if v["label"] == "平淡"), None)
    c.check(plain_id is not None, "stances 里找不到「平淡」")
    if plain_id:
        c.check(data["intensities"].get("nullable_when", {}).get("stance") == plain_id,
                f"intensities.nullable_when.stance 应指向平淡的 id（{plain_id}）")

    # 早期事故：0.5+0.5x 让中性变成 1.21。现在是零中心，但"中性不改变行为"这条不能丢
    c.check(float(data["constraints"]["neutral_effect"]) == 0.0,
            "neutral_effect 必须是 0.0（全中性时该维度贡献为 0）")
    c.check(data["constraints"].get("base_zero_means") == "mask",
            "base_zero_means 必须是 mask（0 分 = 这轮不允许，不是'乘没了'）")

    # ---------------- target ----------------
    c.check(data["targets"].get("required") is True, "targets.required 必须为 true")

    # ---------------- 打分：零中心与"一个变量只进一层" ----------------
    sc = data.get("scoring", {})
    c.check(sc.get("neutral_point") == "per_variable_baseline",
            "scoring.neutral_point 必须是 per_variable_baseline"
            "（统一 0.5/60 会让尺度不对称，且心情没有理由以 60 为中性）")
    c.check(data["constraints"].get("zero_center_at_baseline") is True,
            "constraints.zero_center_at_baseline 必须为 true —— 全中性时输入向量必须是 0")
    c.check(float(data["constraints"].get("neutral_effect", 1)) == 0.0,
            "constraints.neutral_effect 必须是 0.0（旧的'倍率=1'已废，改成'贡献=0'）")
    c.check(bool(sc.get("layer_rule") or data.get("strategy_variables", {}).get("layer_rule")),
            "layer_rule 缺失（同一变量只许进一层）")
    c.check(float(sc.get("unit_scale", 0)) > 0,
            "scoring.unit_scale 必须 > 0（事件幅度用'分'写，加载时 ÷unit_scale）")
    # 旧的倍率段必须已经删掉：留着它会有两套打分逻辑并存
    c.check("multipliers" not in data,
            "旧的 multipliers（连乘倍率）段必须删除 —— 它已被 state_vector + decision_layer 取代")
    c.check("multiplier_form" not in data["constraints"],
            "constraints.multiplier_form 必须删除 —— 1+k(x-b) 是线性头的一阶展开，不再单独成立")

    # ---------------- 状态向量：每维参数齐全、baseline 自洽 ----------------
    sv = data.get("state_vector", {})
    dims = {str(d["id"]): d for d in sv.get("dims", [])}
    c.check(bool(dims), "state_vector.dims 不能为空")
    c.check("baseline" in str(sv.get("centering", "")),
            "state_vector.centering 必须写成 'x - baseline'")
    for did, d in dims.items():
        for field_name in ("low", "high", "baseline", "update", "owner"):
            c.check(field_name in d, f"状态维度 {did} 缺 {field_name}")
        if all(k in d for k in ("low", "high", "baseline")):
            c.check(float(d["low"]) <= float(d["baseline"]) <= float(d["high"]),
                    f"状态维度 {did} 的 baseline={d['baseline']} 不在 [{d['low']}, {d['high']}] 内")
    valid_owners = {"ai_adaptive", "derived"}
    for did, d in dims.items():
        c.check(d.get("owner") in valid_owners,
                f"状态维度 {did} 的 owner={d.get('owner')!r} 非法（人格类参数不许进状态向量）")

    # baseline 在两处声明时必须一致（relations/mood 保留语义参数，baseline 归 state_vector）
    for did, d in dims.items():
        src = None
        if did.startswith("mood."):
            src = data["mood"]["axes"].get(did.split(".", 1)[1], {})
        else:
            src = data["relations"].get(did, {})
        if isinstance(src, dict) and "baseline" in src:
            c.check(float(src["baseline"]) == float(d["baseline"]),
                    f"{did} 的 baseline 在两处不一致："
                    f"state_vector={d['baseline']} vs 原段={src['baseline']}（会漂）")

    # mask 维度必须与 masks 段对得上
    mask_dims = {did for did, d in dims.items() if d.get("mask")}
    c.check(mask_dims == set(data.get("masks", {})),
            f"state_vector 里的 mask 维度 {sorted(mask_dims)} 与 masks 段 {sorted(data.get('masks', {}))} 不一致")

    # ---------------- 偏移：sign 挂"事件×维度"，幅度走分布 ----------------
    ee = data.get("event_effects", {})
    c.check(bool(ee), "缺少 event_effects 段（偏移的产生规则）")
    unit_scale = float(data.get("scoring", {}).get("unit_scale", 100))
    max_ratio = float(data.get("scoring", {}).get("sanity", {}).get("max_delta_over_span", 0.5))
    if ee:
        c.check("sign" in str(ee.get("formula", "")),
                "event_effects.formula 必须体现 Δ = sign × 幅度 × 阻力")
        sem = str(ee.get("direction", {}).get("semantics", ""))
        c.check("数值" in sem and "好坏" in sem,
                "direction.semantics 必须说明 sign 表示'数值增减'、不是'事件好坏'"
                "（收口审查抓到的 bug：当成事件好坏 → 被骂后消极度反而下降）")
        forbidden = set(map(str, ee.get("direction", {}).get("must_not", [])))
        c.check("random_sign" in forbidden,
                "event_effects.direction.must_not 必须包含 random_sign —— 方向只能由可观察事件决定")
        vals = ee.get("direction", {}).get("values")
        c.check(vals in ([1, -1], ["+1", "-1"]),
                f"event_effects.direction.values 必须是 [+1, -1]，实际 {vals}")
        c.check(ee.get("unit_authoring") == "points",
                "event_effects.unit_authoring 必须是 points（幅度用'分'写，加载时 ÷unit_scale）")

        rnd = data.get("state_vector", {}).get("randomizability", {})
        count_dims = set(map(str, rnd.get("degenerate_allowed", [])))

        for ev in ee.get("events", []):
            eid = ev.get("id")
            c.check("sign" not in ev,
                    f"事件 {eid} 顶层不许有 sign —— sign 必须挂在'事件×维度'上"
                    "（同一事件对不同维度方向可能相反：被骂 → 消极↑、好感↓）")
            entries = ev.get("dims") or []
            c.check(bool(entries), f"事件 {eid} 没有任何目标维度")
            for ent in entries:
                dim = ent.get("dim")
                c.check(dim in dims, f"事件 {eid} 指向不存在的状态维度 {dim!r}")
                c.check(ent.get("sign") in (1, -1, "+1", "-1"),
                        f"事件 {eid}→{dim} 的 sign={ent.get('sign')!r} 非法（不能随机、不能为 0）")
                mag = ent.get("magnitude", {})
                c.check(isinstance(mag, dict), f"事件 {eid}→{dim} 缺 magnitude")
                dist = mag.get("distribution")
                c.check(dist in ("normal", "degenerate"),
                        f"事件 {eid}→{dim} 的 distribution 必须是 normal 或 degenerate，"
                        f"实际 {dist!r}（uniform 已废弃）")
                is_count = dim in count_dims
                if is_count:
                    c.check(dist == "degenerate",
                            f"事件 {eid}→计数量 {dim}：必须用 degenerate，实际 {dist!r}")
                    val = mag.get("value")
                    c.check(isinstance(val, int),
                            f"事件 {eid}→{dim} 的计数 value 必须是整数，实际 {val!r}")
                else:
                    c.check(dist in ("normal", "degenerate"),
                            f"事件 {eid}→连续量 {dim}：只允许 normal 或 degenerate，实际 {dist!r}")
                if dist == "normal":
                    for field_name in ("mean", "sd_at_one", "sd_at_zero", "trunc"):
                        c.check(field_name in mag, f"事件 {eid}→{dim} 的正态分布缺 {field_name}")
                    if all(k in mag for k in ("mean", "sd_at_one", "sd_at_zero", "trunc")):
                        lo, hi = float(mag["trunc"][0]), float(mag["trunc"][1])
                        c.check(lo < float(mag["mean"]) < hi,
                                f"事件 {eid}→{dim} 的 mean={mag['mean']} 不在截断区间 [{lo}, {hi}]")
                        c.check(0.0 <= float(mag["sd_at_one"]) <= float(mag["sd_at_zero"]),
                                f"事件 {eid}→{dim} 的 sd 区间非法："
                                f"sd_at_one={mag['sd_at_one']} sd_at_zero={mag['sd_at_zero']}"
                                "（必须 0 <= sd_at_one <= sd_at_zero）")
                    delta = float(mag.get("mean", 0))
                else:
                    delta = float(mag.get("value", 0))
                    c.check(delta > 0, f"事件 {eid}→{dim} 的 value 必须为正数，实际 {delta}")
                # 量级检查：换算成状态单位后，单次事件不许推过半根轴
                # （计数量是离散的，一次"别闹"扣 2/3 是设计意图，不套这条）
                if not is_count:
                    dm = dims.get(dim, {})
                    span = float(dm.get("high", 1)) - float(dm.get("low", 0))
                    if span > 0:
                        ratio = (delta / unit_scale) / span
                        c.check(ratio <= max_ratio,
                                f"事件 {eid}→{dim}：单次幅度 {delta / unit_scale:.3f} 占量程 "
                                f"{span:.2f} 的 {ratio:.0%}，超过上限 {max_ratio:.0%}"
                                " —— 一次事件不该顶满整根轴（收口审查抓到的单位混用）")

    # ---------------- 随机化的边界：冻结 / mask / 派生都不许随机 ----------------
    rnd = data.get("state_vector", {}).get("randomizability", {})
    c.check(bool(rnd), "state_vector.randomizability 缺失")
    if rnd:
        frozen_ids = {str(f["id"]) for f in rnd.get("frozen", [])}
        never_ids = {str(f["id"]) for f in rnd.get("never_random", [])}
        # 人格/基础分不许出现在向量里（它们没有"状态"，只有设定）
        c.check(not (frozen_ids & set(dims)),
                f"冻结参数不许出现在 state_vector 里：{sorted(frozen_ids & set(dims))}")
        # mask / 派生维度必须被明确列为"不随机"
        must_never = {did for did, d in dims.items()
                      if d.get("mask") or d.get("owner") == "derived"}
        c.check(must_never <= never_ids,
                f"mask/派生维度必须列进 never_random：{sorted(must_never - never_ids)}")
        # never_random 里的每一条都必须给出理由
        for item in rnd.get("never_random", []):
            c.check(bool(item.get("why")), f"never_random 里的 {item.get('id')} 缺理由")
        # 退化分布只允许用在计数量上
        deg = set(map(str, rnd.get("degenerate_allowed", [])))
        c.check(deg <= set(dims), f"degenerate_allowed 里有不存在的维度：{sorted(deg - set(dims))}")

    # ---------------- 噪声：seeded、可回放、不许决定"能不能" ----------------
    nt = data.get("noise", {}).get("per_turn", {})
    c.check(bool(nt), "noise.per_turn 缺失")
    if nt:
        c.check(bool(nt.get("seed")), "每轮噪声必须声明 seed（否则回放对不上）")
        c.check(nt.get("ledger") == "required", "噪声值必须进台账")
        must_not = set(map(str, nt.get("must_not_drive", [])))
        c.check({"mask", "must_act"} <= must_not,
                f"噪声不许决定 mask / must_act，当前声明 {sorted(must_not)}")
        # 噪声是唯一允许方向也随机的地方，必须显式声明，且不能大到盖过权重
        c.check(nt.get("symmetric_by_design") is True,
                "噪声必须显式声明 symmetric_by_design: true（它是事件之外的唯一对称随机）")
        c.check(nt.get("tie_break_only") is True,
                "噪声必须声明 tie_break_only: true（只许在平局附近生效）")
        c.check(float(nt.get("sigma", 1)) <= float(nt.get("sigma_max", 0)),
                f"噪声 sigma={nt.get('sigma')} 超过 sigma_max={nt.get('sigma_max')} —— 会变成随机性格")

    # ---------------- 决策层：向量进、向量出 ----------------
    dl = data.get("decision_layer", {})
    c.check(dl.get("form") == "linear_head_over_centered_state",
            "decision_layer.form 必须是 linear_head_over_centered_state")
    c.check(bool(dl.get("inputs")), "decision_layer.inputs 不能为空")
    outs = set(map(str, dl.get("outputs", [])))
    trainable_heads = set(map(str, dl.get("trainable", [])))
    c.check(trainable_heads <= outs,
            f"decision_layer.trainable 里有不存在的输出头：{sorted(trainable_heads - outs)}")
    # 输入段必须与 inputs.structured 说同一套（收口审查：两处列了不同东西）
    c.check(list(dl.get("inputs") or []) == list(data["inputs"].get("structured") or []),
            f"decision_layer.inputs {dl.get('inputs')} 与 inputs.structured "
            f"{data['inputs'].get('structured')} 不是同一套 —— 写代码时不知道按哪个建特征")

    # ---------------- 好感漏桶：数值必须自洽（"几次回复就能回正"） ----------------
    #
    # 数值只有两处：范围在 state_vector，方向与幅度在 event_effects。
    # 这里验的是**关系**：一天漏多少、一次涨多少、几次能打平 —— 而不是再存一份数字。
    aff = data["relations"].get("affinity", {})
    if aff:
        c.check("drain" not in aff and "floor" not in aff,
                "affinity 里不许再定义 drain/floor —— 数值归 event_effects / state_vector，"
                "两处定义必然漂")
        dim_aff = dims.get("affinity", {})
        low = float(dim_aff.get("low", 0)) * float(aff.get("display_scale", 100))
        high = float(dim_aff.get("high", 1)) * float(aff.get("display_scale", 100))
        pv = float(aff["baseline"]) * float(aff.get("display_scale", 100))
        c.check(low < pv < high,
                f"affinity 起点 {pv} 必须在 [{low}, {high}] 内（来自 state_vector）")
        drift_ev = next((e for e in ee.get("events", []) if e.get("id") == "daily_drift"), None)

        def _aff(ev: dict) -> dict | None:
            for ent in ev.get("dims") or []:
                if ent.get("dim") == "affinity":
                    return ent
            return None

        drift = _aff(drift_ev) if drift_ev else None
        # 只取"正态分布"的正面事件来算平均值：
        # 有人把分布写错时，前面 per-dim 检查已经报错了，
        # 这里要能跑完并**把那条错误报出来**，而不是自己崩掉（崩了等于没报）
        pos = [ent for ent in (_aff(e) for e in ee.get("events", []))
               if ent and ent.get("sign") in (1, "+1")
               and ent.get("magnitude", {}).get("distribution") == "normal"]
        c.check(drift is not None, "event_effects 里缺 daily_drift 对 affinity 的作用")
        c.check(bool(pos), "event_effects 里没有任何给 affinity 加分的正面事件")
        if drift and pos and drift.get("magnitude", {}).get("distribution") == "normal":
            d_mean = float(drift["magnitude"]["mean"])
            g_mean = sum(float(ent["magnitude"]["mean"]) for ent in pos) / len(pos)
            c.check(g_mean * 2 >= d_mean,
                    f"2 次互动（{g_mean * 2:.1f}）盖不住每天漏的 {d_mean:.1f} —— 回不来")
            cap_events = int(aff.get("daily_cap_events", 0))
            c.check(g_mean * cap_events > d_mean,
                    f"每日上限 {cap_events} 次也涨不过每天漏的 {d_mean:.1f}")
            c.check(g_mean * cap_events <= 15,
                    f"每日净增上限 {g_mean * cap_events:.1f} > 15 → 一天就能刷满，"
                    "daily_cap 形同虚设")
        c.check(bool(aff.get("negative_events_require_explicit")),
                "掉好感必须有明确证据（涨价门槛低、掉价门槛高）")

    # ---------------- 掩码：必须真的禁掉点什么，且指向真实动作 ----------------
    for name, m in data.get("masks", {}).items():
        c.check(bool(m.get("forbid_acts") or m.get("forbid_style")),
                f"mask {name} 什么都没禁 —— 等于没加")
        for a in m.get("forbid_acts") or []:
            c.check(a in act_ids, f"mask {name} 的 forbid_acts 里有非法 act id：{a!r}")
        for a in m.get("allow_acts") or []:
            c.check(a in act_ids, f"mask {name} 的 allow_acts 里有非法 act id：{a!r}")

    # ---------------- 派生谓词：被引用前必须已定义 ----------------
    drv = set(map(str, data.get("derived", {})))
    for name, m in data.get("masks", {}).items():
        for ref in m.get("forbid_derived") or []:
            c.check(ref in drv, f"mask {name} 引用了未定义的派生谓词：{ref!r}")

    # ---------------- 变量清单：每个都必须归层 ----------------
    layers = {"mask", "weight", "feature", "none"}
    for item in data.get("strategy_variables", {}).get("inventory", []):
        c.check(item.get("layer") in layers,
                f"策略变量 {item.get('id')} 的 layer={item.get('layer')!r} 非法"
                f"（只允许 mask/weight/feature/none；'multiplier' 已废弃）")
        c.check("p0" in item, f"策略变量 {item.get('id')} 缺 p0 标记")

    # ---------------- 接线表：不许有"死变量" ----------------
    wr = data.get("wiring", {})
    c.check(bool(wr), "缺少 wiring 段（状态维度 → 输出 的接线表）")
    if wr:
        # 落点词表：允许的 target 必须显式登记（防止再出现 engage_willingness 这种没落点的名字）
        vocab = wr.get("target_vocabulary", {})
        allowed_targets = set()
        for group, items in vocab.items():
            if group == "note":      # 说明字段不是词表
                continue
            allowed_targets |= set(map(str, items))
        # act 的具体值（scold/deflect/...）自动允许：只在 acts 段定义一次，不在这里重复
        allowed_targets |= set(act_ids)
        c.check(bool(allowed_targets), "wiring.target_vocabulary 不能为空")
        shapes = set(map(str, wr.get("shapes", [])))
        c.check(bool(shapes), "wiring.shapes 不能为空")

        entries = wr.get("entries") or []
        c.check(bool(entries), "wiring.entries 不能为空")
        wired_dims = set()
        for i, ent in enumerate(entries):
            dim = ent.get("dim")
            c.check(dim in dims, f"wiring 第 {i+1} 条的 dim={dim!r} 不是合法状态维度")
            wired_dims.add(str(dim))
            c.check(ent.get("sign") in (1, -1, "+1", "-1"),
                    f"wiring {dim} 的 sign={ent.get('sign')!r} 非法（只能是 +1 / -1）")
            shape = ent.get("shape")
            c.check(shape in shapes, f"wiring {dim} 的 shape={shape!r} 不在 {sorted(shapes)} 里")
            if shape in ("step", "gate"):
                c.check("at" in ent, f"wiring {dim} 的 {shape} 形状必须给 at 阈值")
            if shape == "saturating":
                c.check("saturate_at" in ent, f"wiring {dim} 的 saturating 形状必须给 saturate_at")
            # target 可能是逗号分隔的多个落点
            for t in str(ent.get("target", "")).split(","):
                t = t.strip()
                c.check(t in allowed_targets,
                        f"wiring {dim} 的 target={t!r} 不在 target_vocabulary 里"
                        "（落点必须显式登记，否则就是没有落点的权重）")

        # ★ 死变量检查：每个状态维度至少接一条线
        #   mask 维度算"已接线"——它的执行处是 masks 段（forbid_acts / forbid_style），
        #   不在 wiring 里重复列，否则两处定义会漂
        wired_dims |= set(map(str, data.get("masks", {})))
        dead = set(dims) - wired_dims
        c.check(not dead,
                f"这些状态维度声明了但没接线（死变量，涨跌不影响任何行为）：{sorted(dead)}")
        c.check(float(wr.get("default_strength", 0)) > 0,
                "wiring.default_strength 必须 > 0（方向之外还得有力度）")
        for i, ent in enumerate(entries):
            if "strength" in ent:
                c.check(0 < float(ent["strength"]) <= 1.0,
                        f"wiring 第 {i+1} 条的 strength 必须在 (0, 1] 内")
        c.check("mask 维度由 masks 段执行" in str(wr.get("duplicate_note", "")),
                "wiring.duplicate_note 必须说明 mask 不在接线表里重复定义")

        # 探针与对比训练只能引用接线表里的方向
        probe = wr.get("probe", {})
        c.check("单调" in str(probe.get("method", "")),
                "wiring.probe.method 必须说明'按 sign 检查单调'")
        ct = wr.get("contrastive_training", {})
        if ct:
            c.check(ct.get("needs_labels") is False,
                    "对比训练必须声明 needs_labels: false（它只用方向假设，不用 y）")
            c.check(ct.get("direction_source") == "wiring",
                    "对比训练的方向必须来自 wiring，不许另立一套")
            # 三重循环：换的是采样，不是损失
            loops = ct.get("sampling", {}).get("loops", {})
            c.check(loops.get("outer") == "dimension"
                    and loops.get("middle") == "context"
                    and loops.get("inner") == "output_head",
                    "sampling.loops 必须是 outer=dimension / middle=context / inner=output_head")
            c.check(ct.get("sampling", {}).get("context_source") == "real_state_distribution",
                    "★★ 中层的背景必须从真实状态分布采样 —— 用网格会在'不可能的组合'上训单调性")
            c.check(ct.get("sampling", {}).get("head_scope") == "wiring_connected",
                    "内层只约束 wiring 里连通的 head（affinity→banter 不该顺带约束 refuse）")
            # ★ 安全不变量：gate 不许被对比损失抹平
            step = ct.get("step_policy", {})
            c.check(step.get("gate") == "preserve",
                    "★★★ step_policy.gate 必须是 preserve —— "
                    "对比损失抹平闸门 = 安全边界失效（'用户说别闹之后还能贫嘴'）")
            c.check(step.get("step") == "smooth",
                    "step_policy.step 应为 smooth（阈值附近不该判若两人）")

    # ---------------- 交互项：输出不独立，加性模型表达不了 ----------------
    it = data.get("interactions", {})
    c.check(bool(it), "缺少 interactions 段（输出之间不独立，光靠加性表达不了）")
    if it:
        c.check("d1_norm" in str(it.get("formula", "")),
                "interactions.formula 必须写成 factor *= 1 + w * d1_norm * d2_norm")
        c.check(bool(it.get("why_hand_written")),
                "interactions.why_hand_written 缺失 —— 要说明为什么交互由人定而不是学出来")
        # 落点词表（与 wiring 共用；act 的具体值自动允许）
        ivocab = data.get("wiring", {}).get("target_vocabulary", {})
        itargets: set[str] = set(act_ids)
        for group, items in ivocab.items():
            if group == "note":
                continue
            itargets |= set(map(str, items))
        seen_pairs: set[frozenset[str]] = set()
        for ent in it.get("entries", []):
            eid = ent.get("id")
            pair = list(ent.get("dims") or [])
            c.check(len(pair) == 2, f"交互 {eid} 必须正好两个维度，实际 {pair}")
            for dim in pair:
                c.check(dim in dims, f"交互 {eid} 引用了不存在的维度 {dim!r}")
            c.check(len(set(pair)) == len(pair), f"交互 {eid} 的两个维度不能相同")
            key = frozenset(pair)
            c.check(key not in seen_pairs, f"交互 {eid} 与前面某条是同一对维度（重复）")
            seen_pairs.add(key)
            w = ent.get("w")
            c.check(isinstance(w, (int, float)) and float(w) != 0.0,
                    f"交互 {eid} 的 w={w!r} 非法（0 等于没加，非数字不行）")
            c.check(abs(float(w)) <= 0.5,
                    f"交互 {eid} 的 |w|={abs(float(w))} 太大 —— 交互不该盖过主效应")
            c.check(str(ent.get("target")) in itargets,
                    f"交互 {eid} 的 target={ent.get('target')!r} 不在 target_vocabulary 里")
            c.check(bool(ent.get("why")),
                    f"交互 {eid} 缺 why —— 每条交互都必须能说出理由（它不由数据学）")

    # ---------------- 人格分层：backbone 复用 / head 换掉 ----------------
    pl = data.get("persona_layers", {})
    c.check(bool(pl), "缺少 persona_layers 段（傲娇是底座，别人格在它上面微调）")
    if pl:
        backbone = list(map(str, pl.get("backbone", [])))
        head = list(map(str, pl.get("head", [])))
        c.check(bool(backbone) and bool(head), "persona_layers 的 backbone / head 都不能为空")
        c.check(not (set(backbone) & set(head)),
                f"同一个字段不能既在 backbone 又在 head：{sorted(set(backbone) & set(head))}")
        cols = set(map(str, data["label_columns"]))
        c.check(set(backbone) <= cols,
                f"backbone 里的字段不在标注列里：{sorted(set(backbone) - cols)}")
        c.check(set(head) <= cols,
                f"head 里的字段不在标注列里：{sorted(set(head) - cols)}")
        # 情境理解必须落在 backbone：intent / target / must_act 一个都不能少
        for must in ("intent", "target", "must_act", "context"):
            c.check(must in backbone,
                    f"{must!r} 必须在 backbone（它回答'用户想干什么'，换人格也不变）")
        # 换角色要重写的配置段必须真的存在
        # 注意：`persona_k` 这类是**参数名**（住在 governance 的名单里），不是段名，
        # 所以除了顶层段还要认一遍治理名单。
        known_params = set()
        for group in ("ai_advice", "ai_adaptive"):
            known_params |= set(map(str, data.get("governance", {}).get(group, {}).get("params", [])))

        def _exists(path: str) -> bool:
            root = str(path).split(".")[0].split("[")[0]
            return root in data or root in known_params

        for path in pl.get("persona_specific_config", []):
            c.check(_exists(path), f"persona_specific_config 里的 {path!r} 既不是段也不是治理参数")
        for path in pl.get("persona_agnostic_config", []):
            c.check(_exists(path), f"persona_agnostic_config 里的 {path!r} 既不是段也不是治理参数")
        # 安全边界必须人格无关：万一有人把 masks 挪进 head，这里会红
        c.check("masks" in list(map(str, pl.get("persona_agnostic_config", []))),
                "masks（安全边界）必须在 persona_agnostic_config 里 —— 换人格不能换安全规则")

    # ---------------- 场合：这一轮是什么场面 ----------------
    sn = data.get("scenes", {})
    c.check(bool(sn), "缺少 scenes 段（场合：意图 × target）")
    if sn:
        intents = sn.get("intents", {})
        c.check(bool(intents), "scenes.intents 不能为空")
        c.check("意图管" in str(sn.get("rule", "")),
                "scenes.rule 必须说明'意图管任务、target 管立场'这两件事各管什么")
        cells = sn.get("cells") or []
        c.check(bool(cells), "scenes.cells 不能为空")
        seen_ids: set[str] = set()
        seen_pairs: set[tuple[str, str]] = set()
        n_full = n_stub = 0
        total_numbers = 0
        for cell in cells:
            cid = str(cell.get("id"))
            c.check(cid not in seen_ids, f"场合 id 重复：{cid}")
            seen_ids.add(cid)
            intent = str(cell.get("intent"))
            target = str(cell.get("target"))
            c.check(intent in intents, f"场合 {cid} 的 intent={intent!r} 不在 intents 里")
            c.check(target in target_ids, f"场合 {cid} 的 target={target!r} 不在 targets 里")
            pair = (intent, target)
            c.check(pair not in seen_pairs, f"场合 {cid} 与前面某格是同一个 (意图, target) 组合")
            seen_pairs.add(pair)

            status = cell.get("status")
            c.check(status in ("full", "stub"), f"场合 {cid} 的 status={status!r} 非法")
            must = cell.get("must_act") or []
            c.check(bool(must), f"场合 {cid} 缺 must_act（可接受动作集合）")
            for a in must:
                c.check(str(a) in act_ids, f"场合 {cid} 的 must_act 里有非法 act：{a!r}")

            if status == "full":
                n_full += 1
                base = cell.get("base") or {}
                c.check(bool(base), f"full 场合 {cid} 缺 base（基础分）")
                for a, v in base.items():
                    c.check(str(a) in act_ids, f"场合 {cid} 的 base 里有非法 act：{a!r}")
                    c.check(str(a) in {str(x) for x in must},
                            f"场合 {cid} 的 base 给了 {a!r} 分，但它不在 must_act 集合里"
                            "（集合外的动作根本不会被选，给了分是废参数）")
                    c.check(float(v) > 0, f"场合 {cid} 的 base[{a}]={v} 必须 > 0")
                    total_numbers += 1
                # must_act 里的每个动作都该有 base，否则那个动作永远选不到
                missing = [str(a) for a in must if str(a) not in {str(k) for k in base}]
                c.check(not missing,
                        f"场合 {cid} 的 must_act 里 {missing} 没有 base —— 它们永远不会被选中")
                stance_cfg = cell.get("stance") or {}
                c.check(str(stance_cfg.get("default")) in stance_ids,
                        f"场合 {cid} 的 stance.default 不是合法姿态")
                for up in stance_cfg.get("upgrades", []) or []:
                    c.check(str(up.get("to")) in stance_ids,
                            f"场合 {cid} 的升级目标 {up.get('to')!r} 不是合法姿态")
                    # 升级条件可以来自三种东西：雷点 / 掩码标志 / 事件
                    # ⚠️ 字段名不能叫 `on`：YAML 1.1 会把它解析成布尔 True（Norway problem）
                    when = str(up.get("when"))
                    sources = set(trigger_ids) | set(map(str, data.get("masks", {}))) | set(
                        str(e["id"]) for e in data["event_effects"]["events"]
                    )
                    c.check(when in sources,
                            f"场合 {cid} 的升级条件 {when!r} 既不是雷点、也不是掩码标志、也不是事件")
            else:
                n_stub += 1
                fb = cell.get("fallback") or {}
                c.check(bool(fb.get("note")),
                        f"stub 场合 {cid} 必须写 fallback.note（说明为什么先不填基础分）")
                c.check(str(fb.get("stance")) in stance_ids,
                        f"stub 场合 {cid} 的 fallback.stance 不是合法姿态")
        c.check(n_stub > 0, "至少要有一个 stub 场合（数据不够的格子先登记，防被错误归并）")
        c.note(f"场合：full {n_full} 格 / stub {n_stub} 格 / 基础分数字 {total_numbers} 个")
        # 基础分表的规模要可控：填满 7×7 就是 49 个没人能验证的数
        c.check(total_numbers <= 30,
                f"基础分填了 {total_numbers} 个数字，超过 30 —— "
                "该用'主 + 次 1~2 个，其余 0'，不是全填")

    # ---------------- 治理：人格/全局参数不许在线自动改 ----------------
    gov = data.get("governance")
    c.check(isinstance(gov, dict), "缺少 governance 段")
    if isinstance(gov, dict):
        advice = set(map(str, gov.get("ai_advice", {}).get("params", [])))
        adaptive = set(map(str, gov.get("ai_adaptive", {}).get("params", [])))
        # 这三样一改就影响所有轮次，且改坏了不报错 —— 必须留人工授权
        must_be_advice = {"situational_base_table", "persona_k", "trigger_weight"}
        c.check(must_be_advice <= advice,
                f"这些必须归 ai_advice（人格/全局参数，在线改等于无声错误）：{sorted(must_be_advice - advice)}")
        c.check(not (advice & adaptive),
                f"同一参数同时出现在 ai_advice 和 ai_adaptive：{sorted(advice & adaptive)}")
        # 快变量必须可在线更新，否则"心情/好感影响回答"落不了地
        must_be_adaptive = {"familiarity", "banter_permission", "recent_warmth",
                            "affinity", "mood.positive", "mood.negative"}
        c.check(must_be_adaptive <= adaptive,
                f"这些应归 ai_adaptive：{sorted(must_be_adaptive - adaptive)}")
        # 关系量必须与 schema 的 relations 对得上（改名忘了同步会静默失效）
        rel_keys = set(data["relations"])
        for p in adaptive:
            head = p.split(".")[0]
            c.check(head in rel_keys or head == "mood",
                    f"ai_adaptive 里的 {p!r} 在 relations/mood 里找不到（改名忘了同步？）")
        # 防刷与可回滚不能缺
        rules = gov.get("online_update_rules", {})
        need_fields = {"event_id", "target", "effect", "old_state", "new_state", "policy_version"}
        got = set(map(str, rules.get("event_ledger_fields", [])))
        c.check(need_fields <= got, f"事件台账缺字段：{sorted(need_fields - got)}")
        c.check(rules.get("dedupe_by") == "event_id", "在线更新必须按 event_id 去重（防刷）")
        c.check("rollback" in rules, "缺少回滚方式（删事件后要能重算）")

    # ---------------- 雷点 ----------------
    scope_ok = {"user", "third_party", "both"}
    kind_ok = {"score", "boundary"}
    for trig in data["triggers"]["values"]:
        tid = trig.get("id")
        c.check(trig.get("kind") in kind_ok, f"雷点 {tid} 的 kind={trig.get('kind')!r} 非法")
        c.check(trig.get("target_scope") in scope_ok,
                f"雷点 {tid} 的 target_scope={trig.get('target_scope')!r} 非法")
        if trig.get("user_allowed") is False:
            c.check(trig.get("target_scope") in ("third_party", "both"),
                    f"雷点 {tid} 禁用于用户，但 target_scope 是 {trig.get('target_scope')!r}")

    # ---------------- 输出头 ----------------
    heads = {h["name"]: h for h in data["outputs"]["heads"]}
    c.check(REQUIRED_HEAD_NAMES <= set(heads),
            f"缺少必需输出头：{sorted(REQUIRED_HEAD_NAMES - set(heads))}")
    expect_size = {"act": len(act_ids), "stance": len(stance_ids), "level": len(level_ids),
                   "preface_act": len(act_ids), "second_stance": len(stance_ids),
                   "target": len(target_ids)}
    for name, size in expect_size.items():
        if name in heads:
            c.check(heads[name]["size"] == size,
                    f"输出头 {name} 的 size={heads[name]['size']}，但本体有 {size} 个取值")
    # 强档不能出现在任何输出头里
    c.check(heads.get("level", {}).get("size") == 2, "level 头必须是 2 类（强是 deferred）")

    # ---------------- 标注列 ----------------
    cols = {str(x) for x in data["label_columns"]}
    c.check(REQUIRED_LABEL_COLUMNS <= cols,
            f"标注列缺少必需字段：{sorted(REQUIRED_LABEL_COLUMNS - cols)}")
    c.check("preface_act" in cols, "标注列缺 preface_act（先损后答没地方放）")
    c.check("second_stance" in cols, "标注列缺 second_stance")
    c.check("machine_guess" in cols and "edited" in cols and "prefilled" in cols,
            "预填机标必须同时存 machine_guess / edited / prefilled，否则锚定无法测量")

    # ---------------- 样本数自洽 ----------------
    #
    # acts 的 samples 合计**不等于** total：`短应`（8）和 `NONE`（4）已经不在行为轴里，
    # 这 12 行要么迁移（verbosity=brief）要么重判。所以按 `deprecated` 里的行数扣掉。
    # 直接写 188 也可以，但那样"为什么少 12 行"就没人记得了。
    total = data["dataset"]["total"]
    act_residual = sum(int(d.get("rows", 0)) for d in data.get("deprecated", [])
                       if d.get("axis") == "act")
    if data.get("data_cleanup", {}).get("status") == "done":
        # 清理完成后，`短应`/`NONE` 应该一条都不剩（都迁移到 verbosity / 重判了）
        c.check(act_residual == 0,
                f"清理完成后 deprecated 的残留行数应为 0，实际 {act_residual}"
                "（还有残留说明数据没清干净）")
    else:
        c.check(act_residual > 0, "deprecated 里应记录 短应/NONE 的行数（act 轴共 12 行）")
    s = sum(int(v.get("samples", 0)) for v in data["acts"]["values"])
    c.check(s == total - act_residual,
            f"acts 的 samples 合计 {s} ≠ {total} - {act_residual}（短应/NONE 残留）")

    for name in ("stances",):
        s = sum(int(v.get("samples", 0)) for v in data[name]["values"])
        c.check(s == total, f"{name} 的 samples 合计 {s} ≠ dataset.total {total}")

    for name in ("acts", "stances"):
        for v in data[name]["values"]:
            want = int(v.get("samples", 0)) >= 5
            c.check(bool(v.get("evaluable")) == want,
                    f"{name}「{v.get('label')}」samples={v.get('samples')} 但 evaluable={v.get('evaluable')}"
                    f"（规则：samples>=5 ⇔ evaluable）")

    lv_total = sum(int(v.get("samples", 0)) for v in data["intensities"]["values"])
    plain = next((int(v.get("samples", 0)) for v in data["stances"]["values"] if v["label"] == "平淡"), 0)
    c.check(lv_total == total - plain,
            f"强度 samples 合计 {lv_total} ≠ 非平淡行数 {total - plain}（平淡不带强度）")

    # ---------------- 清洗清单与实测一致 ----------------
    #
    # 2026-11-09 之后 `data_cleanup.status == done`：那 12 行已经处理完了。
    # 所以这里验的是"清理后的自洽"（usable == total），而不是"还欠多少行"。
    cu = data["data_cleanup"]
    if cu.get("status") == "done":
        c.check(set(cu.get("dropped_rows", [])) == {34, 55, 176},
                f"dropped_rows 应记 [34,55,176]，实际 {cu.get('dropped_rows')}")
        c.check(str(cu.get("relabeled", {}).get(10, "")).startswith("NONE"),
                "relabeled 应记录 idx 10 由 NONE 重判")
        c.check(int(cu.get("rejudged_short_reply", 0)) == 8,
                f"rejudged_short_reply 应为 8，实际 {cu.get('rejudged_short_reply')}")
        c.check(int(data["dataset"]["usable"]) == int(data["dataset"]["total"]),
                f"清理完成后 usable({data['dataset']['usable']}) 应等于 total({data['dataset']['total']})")
    else:
        c.check(set(cu["drop_rows"]) == {34, 55, 176},
                f"drop_rows 应为 [34,55,176]，实际 {cu['drop_rows']}")
        c.check(total - len(cu["drop_rows"]) - len(cu["relabel_rows"]) == data["dataset"]["usable"],
                f"usable 应为 {total} - {len(cu['drop_rows'])} - {len(cu['relabel_rows'])}")

    # ---------------- 数据漂移：schema 的样本数必须等于标注表的实际行数 ----------------
    #
    # 这是"常量会漂"的最后一道防线：改了数据忘了改 schema（或反过来）时，
    # 所有统计、指标、报告都会静默地用错分母。
    tsv = ROOT / "data" / "audit" / "coverage_200.tsv"
    if tsv.is_file():
        with tsv.open(encoding="utf-8-sig") as fh:
            n_rows = sum(1 for _ in fh) - 1          # 减表头
        c.check(n_rows == int(data["dataset"]["total"]),
                f"标注表有 {n_rows} 行，但 schema.dataset.total={data['dataset']['total']}"
                " —— 数据或 schema 有一边忘了同步")
        c.note(f"标注表实际 {n_rows} 行，与 schema 一致")
    else:
        c.note(f"没找到标注表 {tsv}，跳过数据漂移检查")

    return _report(c)


def _report(c: Checker) -> int:
    for n in c.notes:
        print(f"[注意] {n}")
    if c.errors:
        print(f"\n✗ 校验失败：{len(c.errors)} 条\n")
        for e in c.errors:
            print(f"  - {e}")
        return 1
    print(f"\n✓ schema_v3.yaml 校验通过（{len(c.notes)} 条注意）")
    return 0


if __name__ == "__main__":
    # 校验器**不许崩**：崩了同样是退出码 1，但没告诉人哪里坏了 —— 那等于没校验。
    # 所以把异常接住，用退出码 2 区分"schema 有问题"和"校验器自己有问题"。
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        import traceback

        print("\n✗ 校验器自身异常（不是 schema 的结论，请先修校验器）\n")
        traceback.print_exc()
        print(f"\n{type(exc).__name__}: {exc}")
        sys.exit(2)
