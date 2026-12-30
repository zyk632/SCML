"""检索权重拟合实验：从"拍脑袋"到"有标签 + 分布 + 留出集"。

## 这个脚本回答三个问题

1. **现在的 0.5/0.3/0.2 是什么？**
   是 `ARCHITECTURE §6` 的规格常数，不是拟合出来的。

2. **能不能用逻辑回归学权重？**
   能，但前提是**有相关性标签**。本脚本第一部分用人造数据验证方法：
   已知真实权重，看看逻辑回归能不能学回来、排序指标是否真的更好。

3. **为什么不能拿 6 个场景直接调？**
   第二部分用 §39 的 6 个真实场景做"小样本审计"：
   只有几十行、还都是人造候选，逻辑回归系数会剧烈波动；
   这正是 §39.5 说"先扩样本、别改生产"的原因。

## 跑法

    python experiments/retrieval_weight_fit.py

⚠️ 默认**不调 LLM、不花钱**：纯 numpy/sklearn + 本地嵌入。
⚠️ 不写生产库；全部在 `experiments/weight_fit_data/`。

## 输出怎么读

- `coef_cos/coef_rec/coef_imp`：逻辑回归的系数，不是"百分比"；
- `AUC`：随机抽一条相关、一条不相关，相关那条分数更高的概率；
- `P@3`：每个 query 的前 3 条里，相关记忆占多少；
- `Hit@1`：第一条是不是相关；
- 对同一批 query 比 baseline / H2 / fitted，才有意义。
"""

from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

DATA = ROOT / "experiments" / "weight_fit_data"
DATA.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- 通用指标

def sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -50, 50)))


def auc_score(y_true: np.ndarray, score: np.ndarray) -> float:
    """AUC 的秩和公式（不依赖 sklearn 的版本差异）。"""
    order = np.argsort(score)
    ranks = np.empty_like(order, dtype=float)
    ranks[order] = np.arange(1, len(score) + 1)
    positives = y_true == 1
    n_pos = int(positives.sum())
    n_neg = len(y_true) - n_pos
    if n_pos == 0 or n_neg == 0:
        return 0.5
    return float((ranks[positives].sum() - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg))


def ranking_metrics(
    scores: np.ndarray, labels: np.ndarray, groups: np.ndarray, k: int = 3
) -> dict[str, float]:
    """按 query 分组算 P@k / Hit@1；不是把全库混在一起排。"""
    p_at_k: list[float] = []
    hit1: list[float] = []
    for group in np.unique(groups):
        mask = groups == group
        y = labels[mask]
        s = scores[mask]
        order = np.argsort(-s)
        top = y[order[:k]]
        p_at_k.append(float(top.mean()) if len(top) else 0.0)
        hit1.append(float(y[order[0]]) if len(order) else 0.0)
    return {
        f"P@{k}": float(np.mean(p_at_k)) if p_at_k else 0.0,
        "Hit@1": float(np.mean(hit1)) if hit1 else 0.0,
    }


# ---------------------------------------------------------------- 人造数据

@dataclass
class Synthetic:
    cos: np.ndarray
    rec: np.ndarray
    imp: np.ndarray
    type_id: np.ndarray
    query_id: np.ndarray
    y: np.ndarray


def make_synthetic(n_queries: int = 180, per_query: int = 8, seed: int = 42) -> Synthetic:
    """造"每个 query 一组候选"的数据，标签由已知逻辑模型生成。

    ⚠️ 这是**方法验证**，不是现实分布。它的作用是：
    已知真实权重时，逻辑回归能不能学回来；而不是证明现实里也是这个权重。
    """
    rng = np.random.default_rng(seed)
    type_names = np.array(["chat", "fact", "preference", "task"])
    # 类型先验：一半是闲聊（现实里聊天记录大多如此）
    type_probs = np.array([0.50, 0.25, 0.15, 0.10])
    rows = []
    for q in range(n_queries):
        # 每个 query 先决定"这一组里大概几条相关"，避免全 0/全 1
        n_rel = int(rng.integers(1, max(2, per_query // 2)))
        rel_flags = np.array([1] * n_rel + [0] * (per_query - n_rel))
        rng.shuffle(rel_flags)
        for rel in rel_flags:
            if rel:
                cos = rng.beta(5, 2)
                # 相关的也可能是旧的（这正是要救的场景），但整体偏旧
                hours = rng.exponential(120)
                importance = rng.beta(4, 2)
                type_id = int(rng.choice(4, p=[0.25, 0.45, 0.20, 0.10]))
            else:
                cos = rng.beta(2, 4)
                hours = rng.exponential(2)       # 噪音大多很新
                importance = rng.beta(2, 5)
                type_id = int(rng.choice(4, p=type_probs))
            rec = math.exp(-math.log(2) * hours / 24.0)
            rows.append((cos, rec, importance, type_id, q, int(rel)))

    arr = np.array(rows, dtype=float)
    cos, rec, imp = arr[:, 0], arr[:, 1], arr[:, 2]
    type_id = arr[:, 3].astype(int)
    query_id = arr[:, 4].astype(int)

    # 真实生成模型（我们故意让 cos 占主导，近因只占一点）
    # 类型也有影响：fact/preference 更值得提，chat 不太值得。
    type_effect = np.array([-0.45, 0.35, 0.25, 0.15])[type_id]
    true_logit = (
        -1.8
        + 3.2 * (cos - 0.5)
        + 0.6 * (rec - 0.5)
        + 0.9 * (imp - 0.5)
        + type_effect
    )
    prob = sigmoid(true_logit)
    y = (rng.random(len(prob)) < prob).astype(int)
    return Synthetic(cos, rec, imp, type_id, query_id, y)


# ---------------------------------------------------------------- 真实 6 场景（小样本审计）

def real_scenarios() -> tuple[np.ndarray, np.ndarray, np.ndarray, list[str]]:
    """用 §39 的 6 个场景造一个**小样本**表：特征来自真实嵌入。

    只有 6 个 query、约 40 个候选；它不足以拟合稳定权重，
    但足够展示"小样本拟合会怎么飘"。
    """
    from embedding import get_embedder

    # 延迟导入：避免实验一开始就加载模型
    import experiments.retrieval_ranking_experiment as exp  # type: ignore

    embedder = get_embedder()
    rows = []
    labels = []
    groups = []
    names = []
    for g, scenario in enumerate(exp.SCENARIOS):
        qvec = embedder.embed(scenario.query)
        for memory in scenario.memories:
            vec = embedder.embed(memory.content)
            sim = float(np.dot(qvec, vec) / (
                np.linalg.norm(qvec) * np.linalg.norm(vec) + 1e-12
            ))
            # 24h 半衰期：0.5 ** days
            rec = float(0.5 ** float(memory.days_ago))
            imp = float(memory.importance ** 2)
            rows.append([sim, rec, imp])
            labels.append(1 if memory.is_target else 0)
            groups.append(g)
        names.append(scenario.name)
    return np.array(rows), np.array(labels), np.array(groups), names


# ---------------------------------------------------------------- 拟合与评估

def fit_logistic(
    X: np.ndarray, y: np.ndarray, groups: np.ndarray, train_groups: set[int]
) -> tuple[object, object, np.ndarray]:
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    train = np.isin(groups, list(train_groups))
    scaler = StandardScaler().fit(X[train])
    model = LogisticRegression(max_iter=2000, C=1.0)
    model.fit(scaler.transform(X[train]), y[train])
    return model, scaler, train


def coef_table(model, scaler, names: list[str]) -> dict[str, float]:
    # 标准化系数 → 换算回原始特征尺度，才能和 0.5/0.3/0.2 比
    raw = model.coef_[0] / scaler.scale_
    return {name: float(value) for name, value in zip(names, raw)}


def evaluate(
    X: np.ndarray, y: np.ndarray, groups: np.ndarray, test_groups: set[int]
) -> dict[str, dict[str, float]]:
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    train = np.isin(groups, list(set(groups) - test_groups))
    test = np.isin(groups, list(test_groups))
    scaler = StandardScaler().fit(X[train])
    model = LogisticRegression(max_iter=2000, C=1.0).fit(
        scaler.transform(X[train]), y[train]
    )
    fitted = model.decision_function(scaler.transform(X[test]))

    cos, rec, imp = X[test, 0], X[test, 1], X[test, 2]
    scores = {
        "baseline 0.5/0.3/0.2": 0.5 * cos + 0.3 * rec + 0.2 * imp,
        "H2 cos×(0.9+0.1rec)+0.1imp": cos * (0.9 + 0.1 * rec) + 0.1 * imp,
        "pure cos": cos,
        "fitted logistic": fitted,
    }
    out = {}
    for name, score in scores.items():
        metrics = ranking_metrics(score, y[test], groups[test], k=3)
        metrics["AUC"] = auc_score(y[test], score)
        out[name] = metrics
    return out


def real_pilot(limit_queries: int = 12, candidates_per_query: int = 10) -> dict:
    """小规模真实数据试点：用 LLM 当相关性标注员。

    ⚠️ 这不是"真值"：标注员也是模型，会有噪声；它只用来演示流程，
    不能拿它拟合出的系数直接改生产。
    """
    from datetime import datetime, timezone

    from embedding import get_embedder
    from llm import get_client
    from store.log_store import LogStore

    now = datetime.now(timezone.utc)
    log = LogStore(ROOT / "data" / "users" / "default" / "store.db")
    rows = [
        r for r in log.query_recent(limit=200)
        if str(r.get("type")) == "user_msg" and str(r.get("content") or "").strip()
    ]
    rows.sort(key=lambda r: str(r.get("timestamp") or ""))
    if len(rows) < 6:
        return {"error": f"真实库里的 user_msg 太少：{len(rows)} 条"}

    embedder = get_embedder()
    llm = get_client()
    vectors = {
        str(r.get("id")): embedder.embed(str(r.get("content")))
        for r in rows
    }
    # 均匀挑 query，避免全挤在最后一段
    step = max(1, len(rows) // limit_queries)
    queries = rows[::step][:limit_queries]

    X, y, groups, details = [], [], [], []
    for group, query in enumerate(queries):
        ts = str(query.get("timestamp") or "")
        prior = [r for r in rows if str(r.get("timestamp") or "") < ts]
        if len(prior) < 4:
            continue
        qv = vectors[str(query.get("id"))]
        scored = []
        for record in prior:
            rv = vectors[str(record.get("id"))]
            sim = float(np.dot(qv, rv) / (
                np.linalg.norm(qv) * np.linalg.norm(rv) + 1e-12
            ))
            scored.append((sim, record))
        scored.sort(key=lambda pair: -pair[0])
        picked = scored[: max(4, candidates_per_query - 2)]
        # 再随机补两条，避免只看"cos 最高"的一段
        rest = scored[len(picked):]
        if rest:
            extra = np.random.default_rng(42 + group).choice(
                len(rest), size=min(2, len(rest)), replace=False
            )
            picked += [rest[int(i)] for i in extra]
        for sim, record in picked:
            prompt = (
                f"用户问题：{query.get('content')}\n"
                f"候选记忆：{record.get('content')}\n"
                "这条候选记忆对回答这个问题有帮助吗？只回答 0 或 1。"
            )
            answer = llm.complete(
                prompt, system="你是检索标注员。只回答 0 或 1，不要解释。"
            )
            label = 1 if "1" in answer[:3] else 0
            try:
                stamp = datetime.fromisoformat(str(record.get("timestamp")))
                hours = max(0.0, (now - stamp).total_seconds() / 3600.0)
            except Exception:
                hours = 0.0
            rec = float(0.5 ** (hours / 24.0))
            imp = float(float(record.get("importance") or 0.0) ** 2)
            same = 1.0 if record.get("session_id") == query.get("session_id") else 0.0
            X.append([sim, rec, imp, same])
            y.append(label)
            groups.append(group)
            details.append({
                "query": str(query.get("content"))[:50],
                "memory": str(record.get("content"))[:50],
                "cos": round(sim, 3),
                "label": label,
            })

    if len(X) < 30 or len(set(y)) < 2:
        return {"error": f"有效标注太少或只有一类：rows={len(X)} labels={set(y)}"}

    Xa = np.array(X, dtype=float)
    ya = np.array(y)
    ga = np.array(groups)
    names4 = ["cos", "recency", "importance", "same_session"]
    model, scaler, _ = fit_logistic(Xa, ya, ga, set(ga.tolist()))
    coefs = coef_table(model, scaler, names4)
    auc = auc_score(ya, model.decision_function(scaler.transform(Xa)))
    pos_rate = float(ya.mean())
    return {
        "rows": len(ya),
        "queries": len(set(ga.tolist())),
        "positive_rate": pos_rate,
        "coef": coefs,
        "auc_in_sample": auc,
        "samples": details[:6],
    }



def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="检索权重拟合实验")
    parser.add_argument(
        "--real", action="store_true",
        help="额外跑小规模真实数据试点（会调用 LLM 标注，约 100 次）",
    )
    args = parser.parse_args()
    out = []
    data = make_synthetic()
    X = np.column_stack([data.cos, data.rec, data.imp])
    names = ["cos", "recency", "importance"]
    query_ids = sorted(set(data.query_id.tolist()))
    rng = np.random.default_rng(7)
    rng.shuffle(query_ids)
    cut = int(len(query_ids) * 0.8)
    train_groups = set(query_ids[:cut])
    test_groups = set(query_ids[cut:])

    out.append("===== A. 人造数据：已知真实权重，看能不能学回来 =====")
    out.append(f"query 数={len(query_ids)}，候选数={len(data.y)}，相关率={data.y.mean():.1%}")
    model, scaler, _ = fit_logistic(X, data.y, data.query_id, train_groups)
    coefs = coef_table(model, scaler, names)
    out.append(f"学到的原始尺度系数：{coefs}")
    out.append("真实生成系数（只含 cos/rec/imp，不含类型）：cos=3.2, rec=0.6, imp=0.9")
    out.append("注意：系数是 log-odds 贡献，不是 0~1 的百分比，也不要求和为 1。")

    results = evaluate(X, data.y, data.query_id, test_groups)
    out.append("\n| 打分方式 | AUC | P@3 | Hit@1 |")
    out.append("|---|---:|---:|---:|")
    for name, metrics in results.items():
        out.append(
            f"| {name} | {metrics['AUC']:.3f} | {metrics['P@3']:.3f} | "
            f"{metrics['Hit@1']:.3f} |"
        )

    out.append("\n===== B. 真实 6 场景小样本审计（不是用来定权重） =====")
    Xr, yr, gr, gnames = real_scenarios()
    out.append(f"query 数={len(gnames)}，候选数={len(yr)}，相关数={int(yr.sum())}")
    # 留一场景：每个场景轮流当测试集，看系数怎么飘
    coef_rows = []
    for g in sorted(set(gr.tolist())):
        train = set(gr.tolist()) - {g}
        model_r, scaler_r, _ = fit_logistic(Xr, yr, gr, train)
        coef_rows.append(coef_table(model_r, scaler_r, names))
    out.append("留一场景的系数（cos / rec / imp）：")
    for g, coef in zip(sorted(set(gr.tolist())), coef_rows):
        out.append(
            f"  留出 {gnames[g]}：{coef['cos']:.2f} / {coef['recency']:.2f} / "
            f"{coef['importance']:.2f}"
        )
    out.append("→ 系数正负/大小都飘，说明 6 个场景/几十行不够；这正是不能直接上生产的原因。")

    if args.real:
        out.append("\n===== B2. 真实数据小试点（LLM 标注，约 100 条） =====")
        pilot = real_pilot()
        if "error" in pilot:
            out.append(f"跳过：{pilot['error']}")
        else:
            out.append(
                f"query={pilot['queries']}，标注行={pilot['rows']}，"
                f"相关率={pilot['positive_rate']:.1%}，"
                f"样本内 AUC={pilot['auc_in_sample']:.3f}"
            )
            out.append(f"系数（原始尺度）：{pilot['coef']}")
            out.append("注意：这是 LLM 标注的噪声标签 + 小样本，只能看方向，不能当定论。")
            for sample in pilot["samples"]:
                out.append(
                    f"  q={sample['query']} | m={sample['memory']} | "
                    f"cos={sample['cos']} label={sample['label']}"
                )

    out.append("\n===== C. 结论 =====")
    out.append("1. 逻辑回归能学权重，但必须有**相关性标签**；")
    out.append("2. 学到的系数是 log-odds，不是百分比；")
    out.append("3. 小样本（几十行）只能看方向，不能定参数；")
    out.append("4. 真正要改生产，至少几百个 query、按 query 划分训练/测试，")
    out.append("   并比较 P@k / NDCG，而不是只看 AUC。")

    report = "\n".join(out)
    (DATA / "weight_fit_report.txt").write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
