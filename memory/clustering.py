"""跨会话聚类（T2.2）：把不同会话里语义相近的未巩固记录聚成簇。

## 为什么需要它

`segmenter.py` 只会把一个会话**内部**的消息按话题切段。
它发现不了"用户在 A 会话和 B 会话里反复遇到同一类问题"——
那正是"经验"最该沉淀的地方。

所以这里做的是：**跨会话**按 embedding 聚类，再交给巩固器按簇提取。

## 为什么先 Agglomerative

规格（`02_路线图.md` T2.2）明确写"先 Agglomerative"：
参数少、不需要预设簇数、对 200 条以内的未巩固材料足够稳。
如果环境里没有 scikit-learn，退化成**贪心质心聚类**——
不追求最优，只保证"没有 sklearn 也能跑"，并如实说明退化。

## 一个重要的边界

聚类**不等于**合并。簇只是"材料分组"，最终写不写卡、写几张，
仍由 `Consolidator` 的选择性巩固/提取器决定。这里绝不直接写 L2。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

import config
from embedding import cosine_similarity


@dataclass(slots=True)
class ClusterMaterial:
    """一个跨会话簇，接口与 `segmenter.Segment` 对齐，可直接喂给巩固器。"""

    index: int
    records: list[dict] = field(default_factory=list)
    # 簇内平均到质心的余弦距离（仅排查用；不影响是否巩固）
    distance: float = 0.0

    @property
    def size(self) -> int:
        return len(self.records)

    @property
    def first_timestamp(self) -> str | None:
        return self.records[0].get("timestamp") if self.records else None

    @property
    def last_timestamp(self) -> str | None:
        return self.records[-1].get("timestamp") if self.records else None

    def texts(self) -> list[str]:
        return [str(r.get("content") or "") for r in self.records]

    def ids(self) -> list[str]:
        return [str(r.get("id")) for r in self.records if r.get("id")]

    def session_ids(self) -> list[str]:
        return sorted({str(r.get("session_id") or "") for r in self.records})


def _normalize(vector: Sequence[float] | None) -> list[float]:
    if not vector:
        return []
    values = [float(v) for v in vector]
    norm = math.sqrt(sum(v * v for v in values))
    if norm <= 1e-12:
        return []
    return [v / norm for v in values]


def _chunks(items: list[Any], size: int) -> list[list[Any]]:
    if size <= 0:
        return [items]
    return [items[i:i + size] for i in range(0, len(items), size)]


def _greedy_labels(
    vectors: list[list[float]], threshold: float
) -> list[int]:
    """无 sklearn 时的退化路径：按顺序贪心归到最近的质心。"""
    centroids: list[list[float]] = []
    labels: list[int] = []
    for vector in vectors:
        best_index = -1
        best_similarity = -1.0
        for index, centroid in enumerate(centroids):
            similarity = cosine_similarity(vector, centroid)
            if similarity > best_similarity:
                best_similarity = similarity
                best_index = index
        if best_index >= 0 and best_similarity >= 1.0 - threshold:
            labels.append(best_index)
            # 更新质心（再归一化，避免长簇被条数带偏）
            merged = [
                (centroids[best_index][i] * 0.5 + vector[i] * 0.5)
                for i in range(len(vector))
            ]
            centroids[best_index] = _normalize(merged)
        else:
            labels.append(len(centroids))
            centroids.append(vector)
    return labels


def _sklearn_labels(
    vectors: list[list[float]], threshold: float
) -> list[int] | None:
    try:
        from sklearn.cluster import AgglomerativeClustering  # type: ignore
    except Exception:  # noqa: BLE001 —— 没装 sklearn 就走退化路径
        return None

    kwargs = dict(
        n_clusters=None,
        distance_threshold=threshold,
        linkage="average",
    )
    try:
        model = AgglomerativeClustering(metric="cosine", **kwargs)
    except TypeError:
        # 老版本 sklearn 用 affinity 而不是 metric
        try:
            model = AgglomerativeClustering(affinity="cosine", **kwargs)
        except TypeError:
            return None
    try:
        labels = model.fit_predict(vectors)
    except Exception:  # noqa: BLE001 —— 矩阵/版本问题不该让巩固整体失败
        return None
    return [int(v) for v in labels]


def cluster_records(
    records: Iterable[dict],
    embedder: Any,
    *,
    distance_threshold: float | None = None,
    min_records: int | None = None,
    min_sessions: int | None = None,
    max_records: int | None = None,
    backend: str = "auto",
) -> list[ClusterMaterial]:
    """按 embedding 聚类；返回**所有**簇（含单条），由调用方筛跨会话。

    `backend`：
      - `auto`：有 sklearn 用 Agglomerative，否则贪心；
      - `sklearn`：强制，失败就抛（测试用）；
      - `greedy`：强制贪心（测试/排查用）。
    """
    threshold = (
        config.CONSOLIDATE_CLUSTER_DISTANCE
        if distance_threshold is None else float(distance_threshold)
    )
    records = [
        r for r in records
        if str(r.get("content") or "").strip()
        and str(r.get("type") or "") != "seed"
    ]
    records.sort(key=lambda r: str(r.get("timestamp") or ""))

    vectors: list[list[float]] = []
    indexed: list[dict] = []
    vectorless: list[dict] = []
    for record in records:
        vector = _normalize(record.get("embedding"))
        if not vector and embedder is not None:
            try:
                vector = _normalize(embedder.embed(str(record.get("content") or "")))
            except Exception:  # noqa: BLE001
                vector = []
        if vector:
            vectors.append(vector)
            indexed.append(record)
        else:
            vectorless.append(record)

    groups: list[list[dict]] = []
    if vectors:
        labels: list[int] | None
        if backend == "greedy":
            labels = _greedy_labels(vectors, threshold)
        elif backend == "sklearn":
            labels = _sklearn_labels(vectors, threshold)
            if labels is None:
                raise RuntimeError("sklearn 聚类不可用")
        else:
            labels = _sklearn_labels(vectors, threshold)
            if labels is None:
                labels = _greedy_labels(vectors, threshold)

        buckets: dict[int, list[dict]] = {}
        for record, label in zip(indexed, labels):
            buckets.setdefault(label, []).append(record)
        groups.extend(buckets.values())

    for record in vectorless:
        groups.append([record])

    # 大簇切成小块，避免一个簇吞掉整库
    size_limit = (
        config.CONSOLIDATE_CLUSTER_MAX_RECORDS
        if max_records is None else int(max_records)
    )
    chunks: list[list[dict]] = []
    for group in groups:
        chunks.extend(_chunks(group, size_limit))

    chunks.sort(key=lambda group: str(group[0].get("timestamp") or ""))
    return [
        ClusterMaterial(index=index, records=group)
        for index, group in enumerate(chunks)
    ]


def cross_session_clusters(
    clusters: Iterable[ClusterMaterial],
    *,
    min_records: int | None = None,
    min_sessions: int | None = None,
) -> list[ClusterMaterial]:
    """只保留"至少 N 条、至少来自 M 个不同会话"的簇。"""
    need_records = (
        config.CONSOLIDATE_CLUSTER_MIN_RECORDS
        if min_records is None else int(min_records)
    )
    need_sessions = (
        config.CONSOLIDATE_CLUSTER_MIN_SESSIONS
        if min_sessions is None else int(min_sessions)
    )
    selected = []
    for cluster in clusters:
        sessions = {s for s in cluster.session_ids() if s}
        if cluster.size >= need_records and len(sessions) >= need_sessions:
            selected.append(cluster)
    return selected
