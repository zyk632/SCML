"""检索参数治理验收：冷却期 + 紧急机会（"冗余机会"）+ 审计。

规格来源：用户 2026-10-15 的三条要求

    > 检索权重这个参数是很重要的，**不推荐 AI 可以乱改**。
    > 这个可以固定每隔上半个月或者一星期才能修改，然后预留个接口**由我授权**。
    >
    > **加几次冷静期之中的冗余机会**，也是由运维来决定是否使用。
    > 万一冷静期之中明显发现检索的不怎么行是不是。
    >
    > 正常服务时除开要输出日志，貌似还要输出别的，不然不好判断。

对应到本文件的三节：

    1. 冷却期：平时不许改
    2. 紧急机会：冷却期内能救一次，但**次数有限**
    3. 可观测：留痕（谁、何时、为什么、从多少到多少）+ 检索质量摘要

## 为什么这一批要单独存在

`RETRIEVAL_W1/W2/W3` 是**全局**参数 —— 一改，**所有**记忆的排序同时变。
而"排序变差了"**不报错**，只表现为"答得不太对"（**无声错误**）。
这类东西的验收重点不是"功能通不通"，而是：
    · 改不动的时候**真的改不动**（配额有没有生效）
    · 改过之后**能查出来是谁改的**（审计有没有生效）
    · 越界值**不会被偷偷夹紧**（静默失败的一种）

直接跑：  python verify_governor.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

RESULT_MARKER = "SCML-VERIFY"
TMP_DIR = Path(tempfile.gettempdir()) / "scml_governor_check"

_passed = 0
_failed = 0
_failures: list[str] = []

# 故障注入：只给 tools/gate_selfcheck_governor.py 用
_INJECTIONS = {
    "no_cooldown": lambda: _inject_no_cooldown(),
    "unlimited_force": lambda: _inject_unlimited_force(),
    "clamp_instead_of_reject": lambda: _inject_clamp_instead_of_reject(),
}


def _inject_no_cooldown() -> None:
    """冷却期形同虚设：`check()` 永远放行。"""
    from store import config_governor as cg

    def patched(self, param, *, now=None):
        return cg.ChangeDecision(True, "（注入：没有冷却期）",
                                 remaining_forced=self._allowance())

    cg.ConfigGovernor.check = patched


def _inject_unlimited_force() -> None:
    """紧急机会无限：冷却期内永远允许（配额失效）。"""
    from store import config_governor as cg

    original = cg.ConfigGovernor.check

    def patched(self, param, *, now=None):
        decision = original(self, param, now=now)
        if not decision.allowed:
            return cg.ChangeDecision(True, "（注入：紧急机会无限）",
                                     forced=True, remaining_forced=99)
        return decision

    cg.ConfigGovernor.check = patched


def _inject_clamp_instead_of_reject() -> None:
    """越界值被**夹紧**到边界（而不是拒绝）—— 一种静默失败。"""
    import config as cfg
    from store import config_governor as cg

    original = cg.ConfigGovernor.force_set

    def patched(self, param, new_value, **kwargs):
        if param in cfg.RETRIEVAL_W_BOUNDS:
            low, high = cfg.RETRIEVAL_W_BOUNDS[param]
            try:
                new_value = min(high, max(low, float(new_value)))
            except (TypeError, ValueError):
                pass
        return original(self, param, new_value, **kwargs)

    cg.ConfigGovernor.force_set = patched


def _apply_injection() -> str:
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


_INJECTED = _apply_injection()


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
    import time as _t

    if not TMP_DIR.exists():
        TMP_DIR.mkdir(parents=True)
        return
    last_error: Exception | None = None
    for _ in range(5):
        try:
            shutil.rmtree(TMP_DIR)
            TMP_DIR.mkdir(parents=True)
            return
        except PermissionError as exc:
            last_error = exc
            _t.sleep(0.3)
    raise RuntimeError(f"测试临时目录删不掉：{TMP_DIR}｜{last_error}")


def main() -> int:
    reset_tmp()
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    import config
    from store.config_governor import MANAGED_PARAMS, ConfigGovernor

    gov = ConfigGovernor(TMP_DIR / "gov.db")
    base = datetime(2026, 10, 15, 12, 0, 0, tzinfo=timezone.utc)

    # ------------------------------------------------------------ 1. 授权边界
    section("1. 授权边界：哪些参数**根本不归这条路管**")

    check("检索权重在可管清单里",
          {"RETRIEVAL_W1", "RETRIEVAL_W2", "RETRIEVAL_W3"} <= set(MANAGED_PARAMS),
          f"实际 {MANAGED_PARAMS}")
    check("★ 三个权重的归属都是「AI建议」（**不是** AI自适应）",
          all(config.RETRIEVAL_PARAM_OWNERSHIP.get(n) == "AI建议"
              for n in ("RETRIEVAL_W1", "RETRIEVAL_W2", "RETRIEVAL_W3")),
          f"实际 {[config.RETRIEVAL_PARAM_OWNERSHIP.get(n) for n in ('RETRIEVAL_W1','RETRIEVAL_W2','RETRIEVAL_W3')]} —— "
          "用户明确要求'不推荐 AI 可以乱改'")
    check("★ 每条记忆的 α 才是「AI自适应」（影响面只有一条）",
          config.RETRIEVAL_PARAM_OWNERSHIP.get("CONDENSED_ALPHA") == "AI自适应")
    check("不管的参数直接拒（不静默放过）",
          not gov.check("LLM_TEMPERATURE").allowed)

    # ------------------------------------------------------------ 2. 冷却期与紧急机会
    section("2. ★ 冷却期 + 紧急机会（用户说的「冗余机会」）")

    saved = config.RETRIEVAL_W1
    try:
        d0 = gov.check("RETRIEVAL_W1", now=base)
        check("从没改过 → 允许", d0.allowed and not d0.forced, d0.reason)

        decision, audit_id = gov.force_set(
            "RETRIEVAL_W1", 0.45, reason="第一次调整", now=base)
        check("★ 第一次改生效了", decision.allowed and audit_id is not None)
        check("改完 config 真的变了", abs(float(config.RETRIEVAL_W1) - 0.45) < 1e-9,
              f"实际 {config.RETRIEVAL_W1}")

        # 立刻再改 → 应走"紧急机会"
        d1 = gov.check("RETRIEVAL_W1", now=base + timedelta(hours=1))
        check("★★ 冷却期内仍可改（这就是'冗余机会'）", d1.allowed, d1.reason)
        check("★★ 但被标成「紧急」（跟平时的改区分开）", d1.forced, d1.reason)

        d2, aid2 = gov.force_set(
            "RETRIEVAL_W1", 0.50, reason="紧急救一次",
            now=base + timedelta(hours=1))
        check("★ 消耗掉紧急机会后：剩余为 0", d2.allowed and d2.remaining_forced == 0,
              f"剩余 {d2.remaining_forced}")

        # 第三次 → 应拒绝
        d3 = gov.check("RETRIEVAL_W1", now=base + timedelta(hours=2))
        check("★★ 机会用完后**真的改不动**", not d3.allowed, d3.reason)
        check("★ 拒绝时要说清还要等多久（不静默）",
              "还剩" in d3.reason or "用完" in d3.reason, d3.reason)
        d3b, aid3 = gov.force_set(
            "RETRIEVAL_W1", 0.55, reason="还想改", now=base + timedelta(hours=2))
        check("★★ 被拒时**不能改动 config**（不是'只提示不拦'）",
              not d3b.allowed and aid3 is None
              and abs(float(config.RETRIEVAL_W1) - 0.50) < 1e-9,
              f"实际值 {config.RETRIEVAL_W1}")

        # 冷却期过后 → 重新允许（且配额重置）
        #
        # ⚠️ 基准要取**最后一次改动**那一刻（base+1h），不是 base。
        #    我第一版从 base 起算 +cooldown+60s，其实只过了 cooldown-1h+60s
        #    → 差 60 秒没到冷却期，断言红得莫名其妙。
        cooldown = int(config.PARAM_CHANGE_COOLDOWN_S)
        last_change_at = base + timedelta(hours=1)
        d4 = gov.check("RETRIEVAL_W1",
                       now=last_change_at + timedelta(seconds=cooldown + 60))
        check("★★ 冷却期过后重新允许（配额按冷静期重置）", d4.allowed, d4.reason)
        check("★ 冷却期是配置项（用户说'一星期或半个月'）",
              cooldown >= 24 * 3600, f"实际 {cooldown} 秒")
        check("★ 紧急机会次数是配置项且很有限（默认 1）",
              1 <= int(config.PARAM_FORCE_ALLOWANCE) <= 3,
              f"实际 {config.PARAM_FORCE_ALLOWANCE} —— 无限额等于冷却期不存在")

        # ------------------------------------------------------------ 3. 越界
        section("3. ★ 越界值**直接拒**，不许偷偷夹紧")

        d5, _ = gov.force_set("RETRIEVAL_W2", 0.99, reason="越界试试", now=base)
        check("★★ 越界被拒（不是夹紧到边界）", not d5.allowed, d5.reason)
        check("越界时 config 一点没动",
              abs(float(config.RETRIEVAL_W2) - 0.3) < 1e-9,
              f"实际 {config.RETRIEVAL_W2} —— 夹紧会让人以为改成功了")
        check("越界理由里写明允许范围（能自查）",
              "0.1" in d5.reason and "0.4" in d5.reason, d5.reason)
        d6, _ = gov.force_set("RETRIEVAL_W2", "不是数字",
                              reason="类型错", now=base)
        check("非数字被拒（不静默转 0）", not d6.allowed, d6.reason)

        # ------------------------------------------------------------ 4. 审计
        section("4. ★ 审计：改过之后**能查出来是谁改的**")

        hist = gov.history("RETRIEVAL_W1")
        check("★★ 改动历史查得到", len(hist) >= 2, f"实际 {len(hist)} 条")
        latest = gov.last_change("RETRIEVAL_W1")
        check("★ 留下了：谁改的", latest and latest["changed_by"] == "user",
              f"实际 {latest}")
        check("★ 留下了：为什么改", latest and "紧急救一次" in (latest["reason"] or ""),
              f"实际 {latest.get('reason') if latest else None}")
        check("★ 留下了：从多少改到多少",
              latest and latest["old_value"] == "0.45"
              and latest["new_value"] == "0.5",
              f"实际 {latest['old_value']} → {latest['new_value']}")
        check("★ 留下了：是不是走的紧急通道",
              latest and int(latest["forced"]) == 1)
        check("从没改过的参数没有历史（不编造）",
              gov.history("IMPORTANCE_GAMMA") == [])

        # ------------------------------------------------------------ 5. AI 只能提议
        section("5. ★ AI 只能**提议**，不能生效")

        before = config.RETRIEVAL_W3
        pid = gov.propose("RETRIEVAL_W3", 0.25, reason="AI 觉得重要性权重该降")
        check("★ 提议被记录下来了（留痕）", bool(pid))
        check("★★ 提议**不会**改动 config（必须等人授权）",
              abs(float(config.RETRIEVAL_W3) - float(before)) < 1e-9,
              f"提议前 {before}，现在 {config.RETRIEVAL_W3}")
        prop = [r for r in gov.history("RETRIEVAL_W3") if r["changed_by"] == "system"]
        check("★ 提议标成 system 且写明「未生效」",
              bool(prop) and "未生效" in (prop[0]["reason"] or ""),
              f"实际 {prop[:1]}")
    finally:
        config.RETRIEVAL_W1 = saved

    # ------------------------------------------------------------ 6. 可观测
    section("6. ★ 可观测：光有日志不够，要能**判断行不行**")

    from experiments import metrics as mmod

    check("★ 指标记录里有：top3 分数（看梯队）",
          "top3_scores" in mmod.build_record("q", {}))
    check("★ 指标记录里有：命中几条（0 条 = 完全没找着）",
          "hits_count" in mmod.build_record("q", {}))
    check("★ 指标记录里有：分数落差（区分度）",
          "score_spread" in mmod.build_record("q", {}))
    check("★★ 指标记录里有：用户反馈推断结果（判断检索有没有用的**唯一真实依据**）",
          "user_outcome" in mmod.build_record("q", {}),
          "没有它，'动态调权重'就是空谈")

    # 用户反馈的规则推断（保守：认不出来就算 continued）
    check("追问 → followup",
          mmod.infer_user_outcome("你再详细讲讲这道题") == mmod.OUTCOME_FOLLOWUP)
    check("纠正 → corrected",
          mmod.infer_user_outcome("不对，我说的不是这个") == mmod.OUTCOME_CORRECTED)
    check("换说法 → reasked",
          mmod.infer_user_outcome("换个说法，我想问线代") == mmod.OUTCOME_REASKED)
    check("自然接着聊 → continued",
          mmod.infer_user_outcome("那我明天再问你") == mmod.OUTCOME_CONTINUED)
    check("★ 认不出来时**不瞎标 corrected**（保守，避免污染质量指标）",
          mmod.infer_user_outcome("嗯") == mmod.OUTCOME_CONTINUED)

    # 跨会话不许瞎推断（不同会话的相邻记录不是因果关系）
    #
    # ⚠️ 注意 outcome 标在**上一轮**上：
    #    第 i 条的 `inferred_outcome` 由**第 i+1 条**的提问推断。
    #    （我第一版把这条期望写反了，以为 [1] 该是 corrected ——
    #      其实 [1] 的下一句是 [2]「最后一句」，所以是 continued，那是对的。）
    fake = [
        {"session_id": "A", "query": "问一句", "top1_score": 0.4, "hits_count": 1},
        {"session_id": "B", "query": "不对，不是这个", "top1_score": 0.4, "hits_count": 1},
        {"session_id": "B", "query": "最后一句", "top1_score": 0.4, "hits_count": 1},
    ]
    annotated = mmod.annotate_outcomes(fake)
    check("★ 跨会话不推断结果（[0] 的下一句在另一个会话）",
          annotated[0]["inferred_outcome"] == "",
          f"实际 {annotated[0]['inferred_outcome']!r}")
    check("★ 同会话才推断（[1] 由 [2]「最后一句」推断 → continued）",
          annotated[1]["inferred_outcome"] == mmod.OUTCOME_CONTINUED,
          f"实际 {annotated[1]['inferred_outcome']!r}")
    check("★ 最后一轮没有'下一句' → 留空（不瞎猜它成功了）",
          annotated[2]["inferred_outcome"] == "")

    # 直接验"纠正"这个推断（用三条同会话记录，让中间那条能被 [2] 判为 corrected）
    fake2 = [
        {"session_id": "A", "query": "第一句", "top1_score": 0.4, "hits_count": 1},
        {"session_id": "A", "query": "不对，不是这个", "top1_score": 0.4, "hits_count": 1},
        {"session_id": "A", "query": "换个说法再问一次", "top1_score": 0.4, "hits_count": 1},
    ]
    a2 = mmod.annotate_outcomes(fake2)
    check("★ 同会话内：纠正被推断成 corrected（[0] 由 [1] 判）",
          a2[0]["inferred_outcome"] == mmod.OUTCOME_CORRECTED,
          f"实际 {a2[0]['inferred_outcome']!r}")
    check("★ 同会话内：换说法被推断成 reasked（[1] 由 [2] 判）",
          a2[1]["inferred_outcome"] == mmod.OUTCOME_REASKED,
          f"实际 {a2[1]['inferred_outcome']!r}")

    summary = mmod.summarize_retrieval(fake, recent=10)
    check("★ 摘要能算出来：命中率", "hit_rate" in summary and summary["n"] == 3,
          f"实际 {summary.get('n')}")
    check("★ 摘要包含用户反馈分布",
          isinstance(summary.get("outcomes"), dict),
          f"实际 {summary.get('outcomes')}")

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
