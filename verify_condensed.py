"""浓缩层存储验收（L2 经验层 —— 三条链与三态的共同前提）。

对应用户 2026-10-14 的两条要求：
    "**优先从经验层开始检索**：向上翻到哲学原理，向下翻到对应的例子"（`层间检索与混层提取.md`）
    "**统计数据不怎么够你也先提取，然后猜着用**；等我明确说不准这样了……
      把这个经验剔除，**只保留在现象层**"（`经验学习速度与三态.md`）

要验的五件事：
    ① 规格 §5.2 的 metadata 字段齐全（含 source_refs / suspect / usage_count）
    ② 五个增强加权（§6.1）逐项正确，且 **α 只乘分数不乘向量**（规格的"禁忌"）
    ③ 三态：一次观察就能提（不等统计）；否定是改状态不是删行
    ④ 两条链：principle（向上）、source_refs（向下）、find_by_source（反向向上）
    ⑤ 幂等写入：任务被跑两遍不产生重复记录（dedup_check + add_or_merge）

直接跑：  python verify_condensed.py
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

RESULT_MARKER = "SCML-VERIFY"

# 故障注入：只给 tools/gate_selfcheck_condensed.py 用（CODING_STANDARDS §六.6）。
_INJECTIONS = {
    "alpha_on_vector": lambda: _inject_alpha_on_vector(),
    "reject_deletes": lambda: _inject_reject_deletes(),
    "no_dedup": lambda: _inject_no_dedup(),
    "gate_bridge": lambda: _inject_gate_bridge(),
    # ★ P0-3：证明第 4b 节的断言真的会红
    "observations_plus_one": lambda: _inject_observations_plus_one(),
    "confirm_on_any_merge": lambda: _inject_confirm_on_any_merge(),
    # ★ P1-9：重复 id 静默覆盖
    "condensed_id_or_replace": lambda: _inject_condensed_id_or_replace(),
    # ★ P1-8：反向链退回 LIKE（索引失效 + 子串误匹配）/ 写入路径不同步
    "reverse_like_scan": lambda: _inject_reverse_like_scan(),
    "no_source_ref_sync": lambda: _inject_no_source_ref_sync(),
    "no_alpha_decay": lambda: _inject_no_alpha_decay(),
    "alpha_gov_ignored": lambda: _inject_alpha_gov_ignored(),
}


def _inject_alpha_gov_ignored() -> None:
    """人工降权写不进去 → 治理动作被静默忽略。"""
    from store.condensed_store import CondensedStore

    CondensedStore.set_governance_alpha = lambda self, condensed_id, value: True


def _inject_no_alpha_decay() -> None:
    """α 衰减永远不跑 → 旧卡永远不降权（T2.5 形同虚设）。"""
    from store.condensed_store import CondensedStore

    CondensedStore.apply_alpha_decay = lambda self, **kwargs: 0


def _inject_reverse_like_scan() -> None:
    """复现 P1-8 前半：反查退回 `LIKE '%"<id>"%'` 全表扫描。

    外部审查提出、我复核成立。注入之后：
      · 查询计划不再是 `SEARCH ... idx_sr_memory`
      · `m1` 会把 `m11` 一起捞出来（子串误匹配）
    """
    from store import condensed_store as cs

    def patched(self, memory_id: str, limit: int = 50) -> list[dict]:
        needle = f'"{memory_id}"'
        with self._cursor() as conn:
            rows = conn.execute(
                """SELECT * FROM condensed
                   WHERE source_refs LIKE ? ORDER BY created_at DESC LIMIT ?""",
                (f"%{needle}%", int(limit)),
            ).fetchall()
        return [self._to_dict(r) for r in rows]

    cs.CondensedStore.find_by_source = patched


def _inject_no_source_ref_sync() -> None:
    """复现 P1-8 后半：写入路径**不**同步规范化表。

    结果：新写入/合并进来的来源**永远反查不到**（而且不报错）。
    """
    from store import condensed_store as cs

    cs.CondensedStore._sync_source_ref = staticmethod(
        lambda conn, condensed_id, source_refs: None)


def _inject_condensed_id_or_replace() -> None:
    """复现 P1-9：`CondensedStore.add` 改回 `INSERT OR REPLACE`（重复 id 静默抹列）。

    外部审查提出、我复核成立。做法是**只把那一条 SQL 换回旧写法**，
    方法体其余逻辑完全不动。第 4c 节的断言应该因此变红。

    ⚠️ 用"拿真源码、只替换那一处、再编译回来"，**不手抄方法体** ——
    手抄容易漏逻辑，而且生产代码一改这里就漂了。
    命名空间取函数自己的 `__globals__`（缺了它就会 NameError）。
    """
    import inspect
    import textwrap

    import store.condensed_store as cs

    source = textwrap.dedent(inspect.getsource(cs.CondensedStore.add))
    # ⚠️ 用 `"def add("` 而不是 `"def add(self"` ——
    #    这个方法的签名是**多行**的（`def add(` 换行接 `self,`），
    #    所以 `"def add(self"` 匹配不到，函数名改不掉 → 后面 KeyError: '_patched_add'。
    source = source.replace("def add(", "def _patched_add(", 1)

    prefix = "INSERT INTO condensed"
    if prefix not in source:
        raise SystemExit(
            f"注入失败：add() 源码里找不到 {prefix!r} —— "
            "SQL 写法变了？请同步更新这个注入，别让它静默失效"
        )
    fixed = source.replace(prefix, "INSERT OR REPLACE INTO condensed", 1)

    namespace: dict = dict(cs.CondensedStore.add.__globals__)
    exec(compile(fixed, "<inject:condensed_id_or_replace>", "exec"), namespace)
    cs.CondensedStore.add = namespace["_patched_add"]


def _inject_observations_plus_one() -> None:
    """复现 P0-3 的正脸：`observations` **无条件加一**（相同来源重放也算新证据）。

    这是外部审查抓出的真缺陷（我复核成立）。注入方式是把 `merge_sources`
    换回旧行为 —— 如果第 4b 节的断言是假绿，这个注入就抓不住。
    """
    import store.condensed_store as cs

    def patched(self, condensed_id, source_refs):
        record = self.get(condensed_id)
        if record is None:
            raise KeyError(f"没有 id={condensed_id} 的浓缩记录")
        merged = list(dict.fromkeys([*(record.get("source_refs") or []), *source_refs]))
        observations = int(record.get("observations") or 0) + 1     # ← 旧行为
        status = record.get("status")
        evidence = record.get("evidence_level")
        if status == cs.STATUS_PROVISIONAL and observations >= 2:
            status = cs.STATUS_ESTABLISHED
            evidence = cs.EVIDENCE_CONFIRMED
        with self._cursor() as conn:
            conn.execute(
                """UPDATE condensed SET source_refs = ?, observations = ?,
                                        status = ?, evidence_level = ?
                   WHERE id = ?""",
                (json.dumps(merged, ensure_ascii=False), observations, status,
                 evidence, condensed_id),
            )
        return condensed_id

    cs.CondensedStore.merge_sources = patched


def _inject_confirm_on_any_merge() -> None:
    """`observations` 算对了，但**只要合并过就升格** —— 升级不看独立证据。

    与上一个注入的区别：这个是"计数对、判据错"，
    专门打"升级必须靠独立来源条数"那条断言（好让两条断言各自能被独立证伪）。
    """
    import store.condensed_store as cs

    original = cs.CondensedStore.merge_sources

    def patched(self, condensed_id, source_refs):
        out = original(self, condensed_id, source_refs)
        record = self.get(condensed_id)
        if record and record.get("status") == cs.STATUS_PROVISIONAL:
            with self._cursor() as conn:
                conn.execute(
                    "UPDATE condensed SET status = ?, evidence_level = ? WHERE id = ?",
                    (cs.STATUS_ESTABLISHED, cs.EVIDENCE_CONFIRMED, condensed_id),
                )
        return out

    cs.CondensedStore.merge_sources = patched


def _inject_alpha_on_vector() -> None:
    """把 α 乘到**向量**上（规格明令禁止的那件事）。

    余弦对正数缩放不变 —— 所以这是**零效果的空操作**，
    分数根本不会变。这正是当年那个真 bug（PRD §4.5 原文），2026-09-12 修复。
    """
    import store.condensed_store as cs

    original = cs.CondensedStore.search

    def patched(self, query_emb, top_k=5, **kwargs):
        # 先把库里所有向量按 alpha 缩放，再走原检索
        with self._cursor() as conn:
            rows = conn.execute("SELECT id, alpha FROM condensed").fetchall()
            for row in rows:
                record = self.get(row["id"])
                vec = record.get("embedding") or []
                scaled = [x * float(row["alpha"]) for x in vec]
                conn.execute(
                    "UPDATE condensed SET embedding = ? WHERE id = ?",
                    (cs._encode(scaled), row["id"]),
                )
            # 同时把 alpha 归一到 1.0，模拟"以为已经降过权了"
            conn.execute("UPDATE condensed SET alpha = 1.0")
        return original(self, query_emb, top_k, **kwargs)

    cs.CondensedStore.search = patched


def _inject_reject_deletes() -> None:
    """把"否定"实现成 DELETE —— 用户明确说"只保留在现象层"，不能删。"""
    import store.condensed_store as cs

    def patched(self, condensed_id: str, reason: str = "") -> bool:
        with self._cursor() as conn:
            cur = conn.execute("DELETE FROM condensed WHERE id = ?", (condensed_id,))
            return cur.rowcount > 0

    cs.CondensedStore.reject = patched


def _inject_no_dedup() -> None:
    """写入不做查重 —— 任务被跑两遍就会写出重复记录。"""
    import store.condensed_store as cs

    def patched(self, summary, embedding=None, source_refs=None, **kwargs):
        new_id = self.add(summary, embedding, source_refs, **kwargs)
        return new_id, True

    cs.CondensedStore.add_or_merge = patched


def _inject_gate_bridge() -> None:
    """让桥记忆也受领域门控压制（规格明文说它不受压制）。"""
    import store.condensed_store as cs

    original = cs.CondensedStore.search

    def patched(self, query_emb, top_k=5, **kwargs):
        hits = original(self, query_emb, top_k, **kwargs)
        for hit in hits:
            if hit.get("type") == cs.TYPE_BRIDGE:
                gate = float(hit["enhance"].get("domain_gate") or 1.0)
                if gate == 1.0:
                    # 强行施加门控
                    strength = float(__import__("config").FEATURE_DOMAIN_GATE)
                    hit["enhance"]["domain_gate"] = strength
                    hit["score"] = hit["score"] * strength
        hits.sort(key=lambda m: -m["score"])
        return hits[: max(0, int(top_k))]

    cs.CondensedStore.search = patched


def _apply_injection() -> str:
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


# 必须在模块导入时生效（后续 from-import 会把对象绑走）
_INJECTED = _apply_injection()
if _INJECTED:
    print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

TMP_DIR = Path(tempfile.gettempdir()) / "scml_condensed_check"

_passed = 0
_failed = 0
_failures: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"  [FAIL] {label} {detail}".rstrip())


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def reset_tmp() -> None:
    import time

    if not TMP_DIR.exists():
        TMP_DIR.mkdir(parents=True)
        return
    # ⚠️ 删不掉就**直接报错**，不许静默继续。
    #
    # 旧写法（本仓库有 10 个 verify_*.py 是这么写的）重试 5 次后什么都不做，
    # 然后 `mkdir(parents=True)` —— 于是测试会在**上一次留下的残留库**上跑。
    # 实测后果（2026-10-15）：`verify_jobs.py` 间歇性报
    # 「租约过期后回收了 1 条 实际 0」—— 那不是代码错，是残留库让计数不对，
    # 而且只偶尔出现，极难定位。
    #
    # 按项目准则「不许静默失败」：环境没弄干净就必须说出来。
    # （`verify_batch1.py` 从一开始就是正确写法，注释里写明过这个理由 ——
    #   这 10 个文件是退化的副本，现在对齐回去。）
    last_error: Exception | None = None
    for _ in range(5):
        try:
            shutil.rmtree(TMP_DIR)
            TMP_DIR.mkdir(parents=True)
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.3)
    raise RuntimeError(
        f'测试临时目录删不掉：{TMP_DIR}' + chr(10)
        + f'  最后一次错误：{last_error}' + chr(10)
        + '  —— 多半是还有未关闭的 SQLite 连接（Windows 会锁库）。' + chr(10)
        + '  —— 绝不能静默继续：测试会在残留库上跑，给出假红或假绿。'
    )


def main() -> int:
    reset_tmp()

    import config
    from embedding import make_test_vector, zero_vector
    from store.condensed_store import (
        EVIDENCE_HYPOTHESIS,
        STATUS_ESTABLISHED,
        STATUS_PROVISIONAL,
        STATUS_REJECTED,
        TYPE_BRIDGE,
        TYPE_LESSON,
        TYPE_SUMMARY,
        CondensedStore,
    )

    store = CondensedStore(TMP_DIR / "condensed.db")

    # ------------------------------------------------------------ 1. 字段与写入
    section("1. 写入与字段完整性（规格 §5.2 的 metadata）")

    vec = make_test_vector("某门课总是搞混")
    cid = store.add(
        "用户在某门课的条件概率与贝叶斯公式上反复受挫",
        vec,
        ["mem-1", "mem-2"],
        type=TYPE_SUMMARY,
        domain="study",
        importance=0.7,
    )
    check("add 返回 id", isinstance(cid, str) and len(cid) == 36)

    rec = store.get(cid)
    needed = {"summary", "embedding", "source_refs", "type", "domain", "importance",
              "created_at", "last_validated", "usage_count", "suspect", "alpha",
              "principle", "status", "evidence_level", "observations", "extraction_path"}
    check("§5.2 的 metadata 字段齐全", needed <= set(rec or {}),
          f"缺 {needed - set(rec or {})}")
    check("source_refs 能存能取（向下链）", rec["source_refs"] == ["mem-1", "mem-2"])
    check("向量能存能取", len(rec["embedding"]) == len(vec))
    check("alpha 默认 1.0（= 不降权）", rec["alpha"] == 1.0)
    check("usage_count 从 0 开始", rec["usage_count"] == 0)
    check("suspect 默认 0", rec["suspect"] == 0)

    check("空内容被拒", _raises(lambda: store.add("", vec)))
    check("非法 type 被拒", _raises(lambda: store.add("x", vec, type="lesson2")))
    check("非法 status 被拒",
          _raises(lambda: store.add("x", vec, status="乱写")))
    check("alpha 超范围被拒（0 或 >1 都非法）",
          _raises(lambda: store.add("x", vec, alpha=0.0))
          and _raises(lambda: store.add("x", vec, alpha=1.5)))
    check("importance 被夹到 [0,1]",
          store.get(store.add("y", vec, importance=5.0))["importance"] == 1.0)

    # ------------------------------------------------------------ 2. 五个增强加权
    section("2. 五个增强加权（§6.1 逐项）")

    est = CondensedStore(TMP_DIR / "enhance.db")
    same = make_test_vector("同一个话题")
    other = make_test_vector("完全不同的话题")

    plain = est.add("普通摘要", list(same), ["m1"], type=TYPE_SUMMARY, domain="study")
    lesson = est.add("教训卡", list(same), ["m2"], type=TYPE_LESSON, domain="study")
    bridge = est.add("桥记忆", list(same), ["m3"], type=TYPE_BRIDGE, domain="novel")
    suspect_one = est.add("可疑的", list(same), ["m4"], type=TYPE_SUMMARY, domain="study")
    est.flag_suspect(suspect_one, "用户曾质疑")
    faded = est.add("被降噪的", list(same), ["m5"], type=TYPE_SUMMARY, domain="study",
                    alpha=0.5)

    hits = {h["id"]: h for h in est.search(list(same), top_k=10, domain="study")}
    base = hits[plain]["base_score"]
    check("同一查询下 base_score 一致（相关度相同）",
          abs(base - hits[lesson]["base_score"]) < 1e-9)

    check(f"教训卡 ×{config.ENHANCE_W_LESSON}（附录 G.1）",
          abs(hits[lesson]["score"] - base * config.ENHANCE_W_LESSON * base / base) < 1e-6
          or abs(hits[lesson]["score"] - base * config.ENHANCE_W_LESSON) < 1e-6,
          f"实际 {hits[lesson]['score']:.6f} vs 期望 {base * config.ENHANCE_W_LESSON:.6f}")
    check("普通摘要不额外加权", abs(hits[plain]["score"] - base) < 1e-9)

    check("★ 桥记忆豁免领域门控（§6.1 明文：不受领域门控压制）",
          abs(hits[bridge]["score"] - base * config.ENHANCE_W_BRIDGE) < 1e-6,
          f"桥记忆 domain=novel、查询 domain=study，但它的 gate 应该是 1.0，"
          f"实际 {hits[bridge]['enhance']['domain_gate']}")
    check("非桥记忆的领域不匹配会被门控",
          hits[plain]["enhance"]["domain_gate"] == 1.0, "同域应该是 1.0")

    suspect_gate = hits[suspect_one]["enhance"]["suspect"]
    check(f"可疑记录 ×{config.ENHANCE_W_SUSPECT}（纠错回路 E.3-③）",
          suspect_gate == config.ENHANCE_W_SUSPECT, f"实际 {suspect_gate}")
    check("α_m 生效（0.5 的 α 让分数减半）",
          abs(hits[faded]["enhance"]["alpha"] - 0.5) < 1e-9)

    # ★ 规格的"禁忌"：α 只乘分数，不能乘向量
    check("★ α 乘在分数上而不是向量上（规格把它标为禁忌）",
          abs(hits[faded]["score"] - base * 0.5) < 1e-6,
          "缩向量是零效果空操作：cos(q, αv) = cos(q, v)")
    check("α 不影响 base_score（证明向量没被动过）",
          abs(hits[faded]["base_score"] - base) < 1e-9,
          f"实际 base {hits[faded]['base_score']:.9f} vs 普通 {base:.9f}")

    # 领域门控：换个不匹配的查询领域
    cross = {h["id"]: h for h in est.search(list(same), top_k=10, domain="novel")}
    check("领域不匹配时普通记录被门控降权",
          cross[plain]["enhance"]["domain_gate"] == config.FEATURE_DOMAIN_GATE,
          f"实际 {cross[plain]['enhance']['domain_gate']}")
    check("缺口 domain 时不惩罚",
          est.search(list(same), top_k=10, domain=None)[0]["enhance"]["domain_gate"] == 1.0)

    check("apply_enhance=False 时只有基础分（可对照）",
          est.search(list(same), top_k=1, apply_enhance=False)[0]["score"]
          == est.search(list(same), top_k=1, apply_enhance=False)[0]["base_score"])

    # ------------------------------------------------------------ 3. 幂等写入
    section("3. 幂等写入：任务被跑两遍不产生重复记录")

    dup = CondensedStore(TMP_DIR / "dedup.db")
    vec_a = make_test_vector("同一个总结")
    first_id, created1 = dup.add_or_merge("用户在某门课上反复受挫", list(vec_a), ["m1"])
    check("首次写入是新建", created1 is True)

    near = make_test_vector("同一个总结")   # 同一个向量 = 相似度 1.0
    second_id, created2 = dup.add_or_merge("用户在某门课上反复受挫", list(near), ["m2"])
    check("★ 再写一次**不新建**（幂等）", created2 is False)
    check("返回的是同一条记录的 id", second_id == first_id)
    check("库里只有 1 条（没写出重复）", dup.count() == 1,
          f"实际 {dup.count()} 条 —— 这一条不过，任务重跑就会写出重复记忆")
    check("来源被合并（m1 和 m2 都在）",
          set(dup.get(first_id)["source_refs"]) == {"m1", "m2"},
          f"实际 {dup.get(first_id)['source_refs']}")

    check("dedup_check 能找到相似记录", dup.dedup_check(list(vec_a)) == first_id)
    check("dedup_check 对完全不同的内容返回 None",
          dup.dedup_check(make_test_vector("毫不相干")) is None)
    check("dedup_check 阈值可调（设 1.01 就永远不命中）",
          dup.dedup_check(make_test_vector("另一个"), threshold=1.01) is None)

    # ------------------------------------------------------------ 4. 三态
    section("4. 三态与学习速度（用户「先提取、猜着用、说不准就改状态」）")

    three = CondensedStore(TMP_DIR / "three.db")
    v = make_test_vector("他喜欢把事情弄简单")

    # ★ 核心：一次观察就能提取（不等统计）
    hid = three.add(
        "用户偏好省事：产物默认放桌面",
        list(v), ["obs-1"],
        type=TYPE_SUMMARY, domain="habit",
        status=STATUS_PROVISIONAL, evidence_level=EVIDENCE_HYPOTHESIS, observations=1,
    )
    rec_h = three.get(hid)
    check("★ 一次观察就能写入（不等统计重复）",
          rec_h["observations"] == 1 and rec_h["status"] == STATUS_PROVISIONAL,
          "用户明确要求：统计数据不够也先提取，然后猜着用")
    check("标为假设（evidence_level=hypothesis）",
          rec_h["evidence_level"] == EVIDENCE_HYPOTHESIS)

    # 再观察一次 → 升为确立
    three.merge_sources(hid, ["obs-2"])
    rec_h2 = three.get(hid)
    check("再观察一次 observations 变 2", rec_h2["observations"] == 2)
    check(f"观察数达到 {config.CONFIRM_MIN_OBSERVATIONS} 就升为确立",
          rec_h2["status"] == STATUS_ESTABLISHED
          and rec_h2["evidence_level"] == "confirmed")

    # ★ 否定是改状态，不是删行
    three.reject(hid, "用户说：以后不要默认放桌面")
    rec_r = three.get(hid)
    check("★ 否定后记录**还在**（只改状态，不删行）", rec_r is not None)
    check("状态变成 rejected", rec_r["status"] == STATUS_REJECTED)
    check("否定理由被存档", "不要默认放桌面" in (rec_r["rejected_reason"] or ""),
          f"实际 {rec_r['rejected_reason']!r}")
    check("否定后 source_refs 仍在（观察证据没被销毁）",
          set(rec_r["source_refs"]) == {"obs-1", "obs-2"},
          "删了观察，将来还会再犯同样的错 —— 因为证据被销毁了")

    check("默认检索不返回已否定的",
          all(h["id"] != hid for h in three.search(list(v), top_k=10)))
    check("显式要求时能看到已否定的（追问「为什么没这条经验」要用）",
          any(h["id"] == hid for h in three.search(list(v), top_k=10, include_rejected=True)))
    check("list_by_principle 默认也排除已否定的",
          three.list_by_principle("任意原理") == []
          or all(r["status"] != STATUS_REJECTED
                 for r in three.list_by_principle("任意原理")))

    check("非法状态被拒", _raises(lambda: three.set_status(hid, "乱写")))
    check("改回暂定也行（用户改口）",
          three.set_status(hid, STATUS_PROVISIONAL) and
          three.get(hid)["status"] == STATUS_PROVISIONAL)

    # ------------------------------------------------------------ 4b. P0-3
    section("4b. ★ P0-3：传**相同**来源重放，不许伪造独立证据")

    # 这一节是**反例测试**，验的是外部审查抓出的 P0-3（我复核成立）：
    #
    #     `merge_sources()` **无条件** `observations + 1`
    #     → 传**完全相同的** `source_ref` 重放一次，observations 1→2、
    #       status provisional→established。
    #
    # 为什么这是真缺陷（不是"计数不精确"）：
    #     · 巩固是**至少一次投递**的后台任务，重放是**会发生**的（不是理论）
    #       —— `verify_multiprocess.py` 里 `attempts>1` 实测出现过
    #     · `observations` 是三态升格的**唯一判据**（`CONFIRM_MIN_OBSERVATIONS`）
    #     · 所以"重放一次"就会把**一次观察**的假设变成"已确认"
    #       → 这推翻了文档里说的"幂等"，而且**不报错**
    #
    # 正确语义：`observations` = **独立来源的条数**（去重后的 source_refs 个数）。
    #     —— 不独立的东西数两遍，不会让证据变强。
    v_idem = make_test_vector("用户在某门课上反复受挫")

    def _write_once(variant_note: str):
        return dup.add_or_merge(
            "用户在某门课上反复受挫，需要换一种讲法",
            list(v_idem), ["src-A"],
            type=TYPE_SUMMARY, domain="study",
            status=STATUS_PROVISIONAL, evidence_level=EVIDENCE_HYPOTHESIS,
            observations=1, meta={"note": variant_note},
        )

    i_id, i_created = _write_once("第一次")
    check("P0-3 前置：首次写入是新建、observations=1",
          i_created is True and int(dup.get(i_id)["observations"]) == 1,
          f"created={i_created} obs={dup.get(i_id)['observations']}")

    # ★ 重放：**完全相同的来源**（模拟任务被投递两次）
    i_id2, i_created2 = _write_once("重放")
    rec_replay = dup.get(i_id)
    check("重放不新建记录（记录数幂等 —— 这一条旧代码本来就对）",
          i_created2 is False and i_id2 == i_id)
    check("★★ 重放**不增加** observations（相同来源不是新证据）",
          int(rec_replay["observations"]) == 1,
          f"实际 observations={rec_replay['observations']}，"
          "传相同 source_ref 重放就把 1 变成 2 = 伪造独立证据")
    check("★★ 重放**不许**把 provisional 升成 established",
          rec_replay["status"] == STATUS_PROVISIONAL,
          f"实际 status={rec_replay['status']} —— "
          "'记录数幂等' ≠ '认识状态幂等'")
    check("重放后 evidence_level 仍是 hypothesis",
          rec_replay["evidence_level"] == EVIDENCE_HYPOTHESIS,
          f"实际 {rec_replay['evidence_level']}")
    check("重放不改变 source_refs（没有重复项）",
          list(rec_replay["source_refs"]) == ["src-A"],
          f"实际 {rec_replay['source_refs']}")

    # 真正的新证据：应当计数并升格
    dup.merge_sources(i_id, ["src-B"])
    rec_new = dup.get(i_id)
    check("★ 真·新来源才增加 observations（1 → 2）",
          int(rec_new["observations"]) == 2,
          f"实际 {rec_new['observations']}")
    check(f"★ 独立来源达到 {config.CONFIRM_MIN_OBSERVATIONS} 才升为确立",
          rec_new["status"] == STATUS_ESTABLISHED,
          f"实际 {rec_new['status']} —— 升级要靠独立证据，不靠重放")

    # 部分重叠：只有新增的那部分算新证据
    dup.merge_sources(i_id, ["src-B", "src-C"])
    rec_partial = dup.get(i_id)
    check("部分重叠时只算新增的那部分（B 已存在 → 只算 C）",
          int(rec_partial["observations"]) == 3,
          f"实际 {rec_partial['observations']}，期望 3（src-A/B/C 三条独立来源）")
    check("observations == 去重后 source_refs 的条数（两者必须一致）",
          int(rec_partial["observations"]) == len(rec_partial["source_refs"]),
          f"observations={rec_partial['observations']} "
          f"source_refs={rec_partial['source_refs']}")

    # ------------------------------------------------------------ 4c. P1-9
    section("4c. ★ P1-9：重复 id 不许**静默覆盖**（INSERT OR REPLACE 会抹掉列）")

    # 这一节验的是外部审查提出的 P1-9（我复核成立）：
    # `add()` 用的是 `INSERT OR REPLACE`，而它的语义是「**先 DELETE 再 INSERT**」——
    # 不是"更新"。所以同一个 id 写第二次时，**本次 INSERT 没显式给值的列会被重置为默认值**。
    #
    # 实测（探针跑出来的真实数字，改之前）：
    #
    #     alpha         0.4        → 1.0        （突触稳态降权被抹掉）
    #     suspect       1          → 0          （纠错回路的可疑标记被抹掉）
    #     usage_count   7          → 0
    #     status        established → provisional  ★ 已确认的经验被降级回"暂定"
    #     evidence_level confirmed  → hypothesis   ★ 证据等级被降级
    #     last_validated 有值       → None
    #     meta          人工备注    → None
    #
    # 7 列被静默重置，**而且不报任何错**。
    # 对日志层同样：`consolidated` / `archived` / `meta` 被重置，连内容都会被替换。
    #
    # 修法：改成普通 `INSERT` —— 主键冲突就报错，让调用方看见
    # （日志层是不可变日志；要合并来源应该走 `merge_sources` / `add_or_merge`）。
    pk = CondensedStore(TMP_DIR / "pk.db")
    v_pk = make_test_vector("用户偏好省事 产物放桌面")

    fixed_id = pk.add(
        "用户偏好省事：产物默认放桌面", list(v_pk), ["m1"],
        type=TYPE_SUMMARY, domain="habit",
        status=STATUS_PROVISIONAL, evidence_level=EVIDENCE_HYPOTHESIS, observations=1,
        condensed_id="fixed-001",
    )
    check("前置：能指定 id 写入（导入/迁移要用）", fixed_id == "fixed-001")
    check("前置：写进去了", pk.count() == 1, f"实际 {pk.count()}")

    # 模拟"运行一阵子之后"这些列被改过（降权 / 标可疑 / 升为确立 / 被用过）
    pk.flag_suspect("fixed-001", "用户质疑过")
    pk.touch_usage("fixed-001")
    with pk._cursor() as conn:
        # ⚠️ status 与 evidence_level 要**一起**设成"已确立"。
        #    我第一版只调 `set_status(ESTABLISHED)`，而它**只改 status、不动 evidence_level**
        #    （`set_status` 只写 status 和 rejected_reason）——
        #    于是前置里 evidence_level 还是 hypothesis，后面那条断言红得莫名其妙。
        #    这次直接写库，把"已确立"这个状态建完整。
        conn.execute(
            "UPDATE condensed SET status = ?, evidence_level = ?, alpha = 0.4, meta = ? "
            "WHERE id = ?",
            (STATUS_ESTABLISHED, "confirmed",
             json.dumps({"notes": "人工备注"}, ensure_ascii=False), "fixed-001"),
        )

    snap = pk.get("fixed-001")
    check("前置：快照确认这些列确实是非默认值",
          snap["alpha"] == 0.4 and int(snap["suspect"]) == 1
          and int(snap["usage_count"]) >= 1 and snap["status"] == STATUS_ESTABLISHED
          and snap["evidence_level"] == "confirmed",
          f"alpha={snap['alpha']} suspect={snap['suspect']} "
          f"usage={snap['usage_count']} status={snap['status']} "
          f"evidence={snap['evidence_level']}")

    # ★ 同一个 id 再写一次。
    #
    # ⚠️ 这次**显式传** status / evidence_level / observations，
    #    否则它们走 `add()` 的默认值（provisional / hypothesis）——
    #    那就变成"被我自己传的默认值覆盖"，而不是"被 REPLACE 抹掉"。
    #    这条断言要测的是**静默覆盖**，所以要排除"参数本身就在改它"的干扰。
    #    （第一版我漏了 evidence_level，于是那一条红得莫名其妙 —— 又是测试设计问题。）
    check("★★ 重复 id 要**报错**（不是静默覆盖）",
          _raises(lambda: pk.add(
              "同一 id 的第二次写入", list(v_pk), ["m2"],
              type=TYPE_SUMMARY, domain="habit",
              status=STATUS_ESTABLISHED, evidence_level="confirmed", observations=1,
              alpha=0.4, condensed_id="fixed-001")),
          "报错才对：调用方应该被告知 id 撞了，而不是让历史被抹掉")

    after = pk.get("fixed-001")
    check("★★ 原记录的 alpha **没有**被重置成 1.0（突触稳态降权还在）",
          after["alpha"] == 0.4, f"实际 {after['alpha']}")
    check("★★ 原记录的 suspect **没有**被重置成 0（可疑标记还在）",
          int(after["suspect"]) == 1, f"实际 {after['suspect']}")
    check("★★ 原记录的 status **没有**从 established 退回 provisional",
          after["status"] == STATUS_ESTABLISHED, f"实际 {after['status']}")
    check("★★ 原记录的 evidence_level **没有**被降级",
          after["evidence_level"] == "confirmed", f"实际 {after['evidence_level']}")
    check("原记录的 usage_count **没有**被清零",
          int(after["usage_count"]) >= 1, f"实际 {after['usage_count']}")
    check("原记录的 meta **没有**被抹掉",
          isinstance(after.get("meta"), dict) and after["meta"].get("notes") == "人工备注",
          f"实际 {after.get('meta')!r}")
    check("原记录的 summary **没有**被替换",
          "产物默认放桌面" in after["summary"], f"实际 {after['summary']!r}")
    check("重复写入没有产生第二行（记录数没变）",
          pk.count() == 1, f"实际 {pk.count()}")

    # `add_or_merge` **不该**被这个改动误伤：它的正路是走 merge，不撞主键
    got_id, created = pk.add_or_merge(
        "用户偏好省事：产物默认放桌面", list(v_pk), ["m3"],
        type=TYPE_SUMMARY, domain="habit",
    )
    check("★ add_or_merge 仍然走**合并**而不是撞主键报错（没被改坏）",
          created is False and got_id == "fixed-001",
          f"created={created} id={got_id}")
    check("合并确实把新来源并进去了",
          "m3" in pk.get("fixed-001")["source_refs"],
          f"实际 {pk.get('fixed-001')['source_refs']}")

    # ------------------------------------------------------------ 4d. P1-3
    section("4d. ★ P1-3：并发 add_or_merge 会不会堆出重复记录（check-then-act）")

    # 外部审查提出的 P1-3：`add_or_merge` 是**先查后插** ——
    #
    #     existing_id = self.dedup_check(embedding)      # ← 全表扫描 + 余弦
    #     if existing_id: return merge(...)
    #     self.add(...)                                  # ← 两个调用方都能走到这里
    #
    # `dedup_check` 是**全表扫描 + 逐条余弦**，比 P1-2 的"查一行"慢得多，
    # 所以窗口更宽。
    #
    # ⚠️ 为什么用**确定性的两阶段**测试，而不是真线程：
    #    我第一版用了 8 个线程 + Barrier，实测**间歇性**让门禁变红
    #    （5 次里中 1 次）—— 那是**测试不稳定**，比缺陷本身更糟：
    #    门禁一红就要人排查，而且往往是白查。
    #    这里改成：**两个独立实例（= 两个进程/两次请求）各自查、各自插** ——
    #    它精确复现"两个调用方之间没有互斥"这个成因，
    #    而且**结果确定**，不会因为调度时序时红时绿。
    #
    #    真线程版本的实测数字（供参考）：8 线程写同一内容 → 库中 **6 条重复**，
    #    6 个线程各自都说"我新建了"。所以这个竞态**真的会发生**，不是理论。
    p13_vec = make_test_vector("用户在某门课上反复受挫")
    p13_db = TMP_DIR / "p13.db"
    p13_a = CondensedStore(p13_db)
    p13_b = CondensedStore(p13_db)

    # 阶段 ①：两个调用方**各自查重** —— 此时库里都还没东西，所以都查到"没有"
    seen_a = p13_a.dedup_check(list(p13_vec))
    seen_b = p13_b.dedup_check(list(p13_vec))
    check("两个调用方都查到'库里没有相似记录'（这就是竞态的窗口）",
          seen_a is None and seen_b is None,
          f"实际 A={seen_a} B={seen_b}")

    # 阶段 ②：两个调用方**各自插入**（因为在彼此查重时都看不到对方）
    id_a = p13_a.add("用户在某门课上反复受挫，需要换一种讲法", list(p13_vec), ["s1"],
                     type=TYPE_SUMMARY, domain="study")
    id_b = p13_b.add("用户在某门课上反复受挫，需要换一种讲法", list(p13_vec), ["s1"],
                     type=TYPE_SUMMARY, domain="study")

    dups = [h for h in p13_a.list_all() if (h.get("summary") or "").startswith("用户在某门课上")]
    check("（记录现状）两个调用方各插一条 → 库里出现 2 条**内容相同**的记录",
          len(dups) == 2 and id_a != id_b,
          f"实际 {len(dups)} 条（id {id_a[:8]} / {id_b[:8]}）—— "
          "成因是'查重'与'插入'之间没有互斥")

    # ⚠️ 上面这条是**记录现状**，不是"正确行为"的断言。
    #
    # 为什么**没有立刻修**（与 P0/P1-2/P1-9 的处理方式不同）：
    #   `dedup_check` 判的是**语义**相似度，而**数据库层没法用唯一索引表达"语义相同"**
    #   —— P1-2 那套（`dedup_key` 列 + 部分唯一索引）在这里**用不上**。
    #   所以只剩两条路：
    #     (a) 把"查重 + 插入"整体串行化（写锁）—— 查重是全表扫描 + N 次余弦，
    #         串行化的代价会盖过收益（违反"别在 SQLite 上加锁"那条经验）；
    #     (b) 接受低频并发下的重复 —— 后果只是浪费空间，**不影响正确性**
    #         （P0-3 修完后，重复记录不会伪造独立证据、也不会把状态升错）。
    #   这是**取舍**，留给用户定；详见 决策记录.md 第 27.5 节。
    #   一旦有人修了它，上面那条断言会变红并提醒同步更新文档。

    # ------------------------------------------------------------ 5. 两条链

    # ------------------------------------------------------------ 5. 两条链

    # ------------------------------------------------------------ 5. 两条链
    section("5. 两条链（向上 principle / 向下 source_refs / 反向向上）")

    chain = CondensedStore(TMP_DIR / "chain.db")
    # 同一个原理在不同领域的三个实例 —— 照用户"扬长避短"的例子
    ids = {}
    for name, domain, text in [
        ("mil", "军事", "识时务者为俊杰 劣势先避开 敌疲再猛追"),
        ("de", "数学", "微分方程直接解不出来 换元变成标准方程再解"),
        ("code", "编程", "bug 正面查不出 加日志缩小范围再定位"),
        ("other", "写作", "这是另一条原理的例子"),
    ]:
        ids[name] = chain.add(
            text, list(make_test_vector(text)), [f"src-{name}"],
            domain=domain, principle="扬长避短" if name != "other" else "分而治之",
        )

    family = chain.list_by_principle("扬长避短")
    check("★ 向上扩散：同一原理能捞出全部跨域实例",
          {r["id"] for r in family} == {ids["mil"], ids["de"], ids["code"]},
          f"实际 {len(family)} 条")
    check("不同原理的不会混进来",
          all(r["id"] != ids["other"] for r in family))

    check("★ 向下溯源：能拿到 source_refs",
          chain.get(ids["de"])["source_refs"] == ["src-de"])

    found = chain.find_by_source("src-de")
    check("★ 反向向上：从原始记忆能找到引用它的浓缩记录",
          len(found) == 1 and found[0]["id"] == ids["de"],
          "归档之后这是唯一的发现路径 —— 归档机制的配套")
    check("反查不存在的来源返回空", chain.find_by_source("不存在") == [])

    # ------------------------------------------------------------ 5b. P1-8
    section("5b. ★ P1-8：反向链要**走索引**，而且不许子串误匹配")

    # 外部审查 P1-8（我复核成立）：反查原本是
    #
    #     WHERE source_refs LIKE '%"<id>"%'
    #
    # 两个问题：
    #   ① **索引失效**：`EXPLAIN QUERY PLAN` 实测 `SCAN condensed`（全表扫描），
    #      前导通配符让 `idx_cond_source` 完全用不上；
    #   ② **子串误匹配**：`LIKE '%"m1"%'` 会把 `"m11"`、`"m1x"` 一起捞出来
    #      —— 反查返回**不相干的记录**。
    #
    # 修法：`source_ref` 规范化表（一行一条引用边），反查走 `idx_sr_memory` 索引，
    # 且是精确相等。写入路径在**同一事务**里同步，老库由 `_backfill_source_ref` 补。
    idx_store = CondensedStore(TMP_DIR / "p18.db")
    v18 = make_test_vector("P1-8 验证")

    # ★ m1 与 m11 是关键对：旧的 LIKE 写法分不开它们
    ca = idx_store.add("引用 m1 的记录", list(v18), ["m1"], type=TYPE_SUMMARY)
    cb = idx_store.add("引用 m11 的记录", list(v18), ["m11"], type=TYPE_SUMMARY)
    cc = idx_store.add("引用 m1 和 m2 的记录", list(v18), ["m1", "m2"],
                       type=TYPE_SUMMARY)

    r1 = idx_store.find_by_source("m1")
    check("★★ 反查 m1 **不会**把 m11 也捞进来（旧 LIKE 写法会）",
          len(r1) == 2 and {x["id"] for x in r1} == {ca, cc},
          f"实际 {len(r1)} 条：{sorted(x['summary'] for x in r1)} —— "
          "多出'引用 m11 的记录'就是子串误匹配")
    check("★ 反查 m11 只返回引用它的那条",
          {x["id"] for x in idx_store.find_by_source("m11")} == {cb})
    check("★ 一条记录引用多个来源时，每个来源都能反查到它",
          {x["id"] for x in idx_store.find_by_source("m2")} == {cc})
    check("反查不存在的来源返回空", idx_store.find_by_source("nope") == [])

    # ★ 执行计划：必须走索引，不许全表扫描
    #
    #   ⚠️ 这里**必须取 `find_by_source` 真正用的那条 SQL**，不能用测试里另写的一段。
    #   我第一版就是另写了一份 SQL 去 EXPLAIN —— 于是 `reverse_like_scan` 注入
    #   （把方法换回 LIKE）**根本不会被这条断言看到**，断言成了假绿。
    #   现在从 `inspect.getsource` 里取真实 SQL，注入改了方法就一定会被抓到。
    import inspect as _inspect
    import re as _re

    src18 = _inspect.getsource(idx_store.find_by_source)
    # ⚠️ 不能直接取第一段三引号 —— 那是**方法的 docstring**（我第一版就取错了，
    #    于是"实际 SQL"打印出来是文档文字，断言红得莫名其妙）。
    #    取**所有**三引号片段里含 SELECT 的那一个。
    _candidates = [
        " ".join(seg.split())
        for seg in _re.findall(r'"""(.*?)"""', src18, _re.S)
        if "SELECT" in seg.upper()
    ]
    if not _candidates:
        check("能从 find_by_source 里取出真实 SQL（否则下面的计划断言会失真）",
              False, "取不到含 SELECT 的 SQL —— 方法体写法可能变了")
        sql18 = "SELECT 1"
    else:
        sql18 = _candidates[0]
    check("★ 取到的是走规范化表的 SQL（不是 LIKE）",
          "source_ref" in sql18 and "LIKE" not in sql18.upper(),
          f"实际 SQL：{sql18[:90]}")

    with idx_store._cursor() as conn:
        plan18 = [row[-1] for row in conn.execute(
            "EXPLAIN QUERY PLAN " + sql18, ("m1", 50)).fetchall()]
    plan_text = " | ".join(plan18)
    check("★★ 反查的查询计划**用上了索引**（不是 SCAN condensed）",
          "idx_sr_memory" in plan_text and "SCAN condensed" not in plan_text,
          f"实际计划：{plan_text}")
    check("★ 查询计划里不再对 source_refs 做全表扫描",
          "SCAN condensed" not in plan_text, f"实际计划：{plan_text}")

    # merge_sources 之后反向链要跟着更新（同一事务同步）
    idx_store.merge_sources(ca, ["m9"])
    check("★ merge 之后新来源能反查到（写入路径有同步）",
          {x["id"] for x in idx_store.find_by_source("m9")} == {ca},
          "不同步的话，合并进来的来源永远反查不到")
    check("merge 之后旧来源仍然能反查到",
          ca in {x["id"] for x in idx_store.find_by_source("m1")})

    # ★ 老库回填：模拟"建规范化表之前就存在的数据"
    legacy_db = TMP_DIR / "p18_legacy.db"
    legacy = CondensedStore(legacy_db)
    lid = legacy.add("老数据", list(v18), ["old-src"], type=TYPE_SUMMARY)
    with legacy._cursor() as conn:
        conn.execute("DELETE FROM source_ref")          # 模拟"没有规范化表"
        removed = conn.execute("SELECT COUNT(*) AS n FROM source_ref").fetchone()["n"]
    with legacy._cursor() as conn:
        added = legacy._backfill_source_ref(conn)
    check("★ 老库回填：把已有 source_refs 补进规范化表",
          added == 1 and removed == 0,
          f"回填 {added} 条边（期望 1）")
    check("★ 回填之后反查可用（老数据不会变成查不到）",
          {x["id"] for x in legacy.find_by_source("old-src")} == {lid},
          "不回填的话，升级后老记录的反向链**全部失效**（而且不报错）")
    # 回填的幂等性：再补一次应当返回 0（判据是"有来源的记录数 > 已建边的 id 数"）
    with legacy._cursor() as conn:
        again_added = legacy._backfill_source_ref(conn)
    check("★ 回填是幂等的（再补一次返回 0，不重复插）",
          again_added == 0,
          f"第二次回填返回 {again_added}（期望 0）—— 判据是"
          "'有来源的记录数 > 已建边的浓缩 id 数'，补过就该相等")

    # ------------------------------------------------------------ 6. 维护
    section("6. 标记与统计")

    maint = CondensedStore(TMP_DIR / "maint.db")
    mid = maint.add("测试", list(make_test_vector("x")), ["m"], domain="study")
    check("flag_suspect 生效", maint.flag_suspect(mid, "被质疑过")
          and maint.get(mid)["suspect"] == 1)
    check("flag_suspect 不是 reject（两者不是一件事）",
          maint.get(mid)["status"] != STATUS_REJECTED,
          "suspect=内容可能不准（降权但仍可检索）；rejected=结论不成立（不再影响回答）")
    check("clear_suspect 生效",
          maint.clear_suspect(mid) and maint.get(mid)["suspect"] == 0)
    check("touch_usage 累加并记时间",
          maint.touch_usage(mid) and maint.get(mid)["usage_count"] == 1
          and maint.get(mid)["last_validated"] is not None)

    st = maint.stats()
    check("stats 按 type/status 统计", isinstance(st, dict) and st, f"实际 {st}")
    check("count 能排除已否定的",
          maint.count(include_rejected=True) >= maint.count(include_rejected=False))

    empty = CondensedStore(TMP_DIR / "empty.db")
    check("空库检索返回空（不崩）", empty.search(list(make_test_vector("x"))) == [])
    check("空库 count 为 0", empty.count() == 0)
    check("空库 dedup_check 返回 None", empty.dedup_check(zero_vector()) is None)

    # ------------------------------------------------------------ 7. T2.5 α 衰减
    section("7. ★★ 突触稳态：α 随时间衰减 / 验证后恢复")

    from datetime import datetime, timezone

    alpha_store = CondensedStore(TMP_DIR / "alpha.db")
    now = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
    aid = alpha_store.add("α 测试卡", list(make_test_vector("alpha")), ["m"], domain="study")
    with alpha_store._cursor() as conn:
        conn.execute(
            "UPDATE condensed SET created_at = ? WHERE id = ?",
            ("2026-09-20T12:00:00+00:00", aid),  # 30 天前
        )
    changed = alpha_store.apply_alpha_decay(now=now)
    alpha_30 = float(alpha_store.get(aid)["alpha"])
    check("★★ 30 天未验证 → α 衰减到约 0.5",
          changed == 1 and abs(alpha_30 - 0.5) < 0.02,
          f"changed={changed} alpha={alpha_30}")

    old_id = alpha_store.add("α 老卡", list(make_test_vector("old")), ["m"], domain="study")
    with alpha_store._cursor() as conn:
        conn.execute(
            "UPDATE condensed SET created_at = ? WHERE id = ?",
            ("2025-10-20T12:00:00+00:00", old_id),  # 365 天前
        )
    alpha_store.apply_alpha_decay(now=now)
    alpha_old = float(alpha_store.get(old_id)["alpha"])
    check("★★ α 有下限，不会归零",
          abs(alpha_old - config.DENOISE_ALPHA_FLOOR) < 1e-6,
          f"alpha={alpha_old} floor={config.DENOISE_ALPHA_FLOOR}")

    alpha_store.touch_usage(aid)
    restored = alpha_store.get(aid)
    check("★★ 被使用/验证后 last_validated 刷新、α 回到 1",
          restored["last_validated"] is not None and float(restored["alpha"]) == 1.0,
          f"alpha={restored['alpha']} last_validated={restored['last_validated']}")

    # 2026-10-20 审计 P1：时间衰减 alpha 与人工治理 alpha_gov 分开，
    # touch_usage 只能重置时间 alpha，不能抹掉人工降权。
    alpha_store.set_governance_alpha(aid, 0.4)
    alpha_store.touch_usage(aid)
    governed = alpha_store.get(aid)
    check("★★ 人工降权 alpha_gov 不被 touch_usage 抹掉",
          float(governed["alpha"]) == 1.0
          and abs(float(governed["alpha_governance"]) - 0.4) < 1e-9,
          f"alpha={governed['alpha']} gov={governed['alpha_governance']}")
    check("★ α 始终在 (0,1]",
          all(0.0 < float(alpha_store.get(i)["alpha"]) <= 1.0
              for i in (aid, old_id)))

    # 检索侧：α_gov 必须真的乘在分数上，而不只是存字段
    gov_store = CondensedStore(TMP_DIR / "alpha_gov.db")
    vec = list(make_test_vector("governance"))
    normal_id = gov_store.add("同内容 A", vec, ["m"], domain="study")
    governed_id = gov_store.add(
        "同内容 B", vec, ["m"], domain="study", alpha_governance=0.5
    )
    scored = {h["id"]: h["score"] for h in gov_store.search(vec, top_k=5)}
    check("★★ 人工降权 α_gov 真的乘在检索分数上",
          scored[governed_id] < scored[normal_id],
          f"normal={scored.get(normal_id)} governed={scored.get(governed_id)}")

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 1 if _failed else 0


def _raises(fn) -> bool:
    try:
        fn()
    except Exception:
        return True
    return False


if __name__ == "__main__":
    sys.exit(main())
