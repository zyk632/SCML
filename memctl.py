"""记忆层的管理入口（人用的，不是程序用的）。

用法：
    python memctl.py candidates                 # 看 AI 自己起了哪些原理名（待确认）
    python memctl.py candidates --approve <id>  # 确认某个候选（只是标记，不改清单）
    python memctl.py candidates --reject <id> -r "太具体"
    python memctl.py principles                 # 看现在库里有哪些标签、各多少条
    python memctl.py principles --untagged      # 看**没打标签**的经验（"有经验无原理"那批）
    python memctl.py retag --from 换元化标准形 --to 分而治之   # 把一个标签合并进另一个
    python memctl.py retag --from 某个名字      # 不带 --to = 撤掉标签
    python memctl.py tag --id <记录id> --set 分而治之          # 改单条

## 这个脚本为什么存在（以及为什么它**不该**出现在用户流程里）

用户 2026-10-15 的两条要求，合起来决定它的形态：

> 那肯定是要用户能改的
> 这是个聊天机器人，我以后还会供别人使用的，你要把黑盒里的东西拿出来让用户做决策，
> 不觉得很影响体验吗，这种东西就应该自动化

所以分工是：

    · **默认全自动**：巩固进程自己判断归属、自己记候选。用户完全看不见。
    · **这个脚本是"翻账本"**：你想看、想改的时候才用。
      它**不弹窗、不问问题、不需要任何人回答** —— 所以不影响"别人用"的体验。
    · **"能改"是必须的**：`principle` 是分组键，打错了**不报错**
      （只表现为"以后跨域连接变差"）—— 无声错误。没有撤销入口的话，
      一次错标就永久留在库里，而且没人看得见。

## 改标签**不动历史**

`retag` / `tag` 只改 `principle` 这一列 —— `summary` / `source_refs` / `created_at`
全部原样。也就是"给旧卡片换个归档抽屉"，不是改写它写了什么。
所以**改错了能再改回来**（可逆），这也是"默认不自动合并"的底气。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

import config  # noqa: E402
from store.condensed_store import CondensedStore  # noqa: E402
from store.principle_store import (  # noqa: E402
    STATUS_APPROVED,
    STATUS_REJECTED,
    PrincipleCandidateStore,
)


def _fmt(text: str, width: int) -> str:
    text = " ".join(str(text or "").split())
    return text[: width - 1] + "…" if len(text) > width else text


def cmd_candidates(args: argparse.Namespace) -> int:
    store = PrincipleCandidateStore()
    if args.approve:
        ok = store.approve(args.approve, reviewed_by=args.by)
        print(f"{'已确认' if ok else '没找到这个候选'}：{args.approve}")
        print("（确认只是标记状态。真正'收进清单'是手工编辑 原理清单.md ——")
        print("  这样设计是因为清单是人工维护的文档，不该被程序改写。）")
        return 0 if ok else 1
    if args.reject:
        ok = store.reject(args.reject, args.reason or "", reviewed_by=args.by)
        print(f"{'已拒绝' if ok else '没找到这个候选'}：{args.reject}")
        return 0 if ok else 1

    pending = store.pending(limit=args.limit)
    stats = store.stats()
    if not pending:
        print("没有待确认的原理候选。")
        print(f"（累计：待确认 0 ｜ 已确认 {stats.get('approved', 0)} "
              f"｜ 已拒绝 {stats.get('rejected', 0)}）")
        return 0

    print(f"AI 自己起的原理名（按出现次数降序）—— 共 {len(pending)} 个待确认\n")
    for i, row in enumerate(pending, start=1):
        print(f"  {i:>2}. {row['name']}   出现 {row['occurrences']} 次")
        if row.get("aliases") and len(row["aliases"]) > 1:
            others = [a for a in row["aliases"] if a != row["name"]]
            print(f"      同义说法：{'、'.join(others)}")
        if row.get("example_summary"):
            print(f"      最早那条经验：{_fmt(row['example_summary'], 56)}")
        print(f"      id={row['id']}")
        print()
    print("想确认/拒绝：python memctl.py candidates --approve <id>")
    print("            python memctl.py candidates --reject <id> -r \"理由\"")
    return 0


def cmd_principles(args: argparse.Namespace) -> int:
    store = CondensedStore()
    if args.untagged:
        rows = store.list_by_principle_exact(None, limit=args.limit)
        if not rows:
            print("没有未打标签的经验（所有经验都找到了归属）。")
            return 0
        print(f"**没打标签**的经验 —— 共显示 {len(rows)} 条\n")
        print("（这些不代表出错：单域适用的经验本来就该没有通用道理。）\n")
        for i, row in enumerate(rows, start=1):
            print(f"  {i:>2}. {_fmt(row.get('summary'), 60)}")
            print(f"      id={row['id']}  领域={row.get('domain') or '（无）'}  "
                  f"状态={row.get('status')}")
        print()
        print("想给它打个标签：python memctl.py tag --id <记录id> --set <原理名>")
        return 0

    rows = store.list_principles()
    if not rows:
        print("浓缩层还是空的（没有经验卡）。")
        return 0
    total = sum(r["count"] for r in rows)
    print(f"库里的原理标签 —— 共 {total} 条经验\n")
    for row in rows:
        label = row["principle"] or "（未打标签）"
        print(f"  {row['count']:>4} 条   {label}")
    print()
    print("把两个标签合并：python memctl.py retag --from <旧> --to <新>")
    print("看没标签的：    python memctl.py principles --untagged")
    return 0


def cmd_retag(args: argparse.Namespace) -> int:
    store = CondensedStore()
    target = args.to or None
    if args.from_ == "":
        print("--from 不能是空字符串；要撤掉标签请用 tag --id <id> --clear")
        return 2
    changed = store.rename_principle(args.from_, target)
    if target:
        print(f"已把 {changed} 条经验的标签从「{args.from_}」改成「{target}」")
    else:
        print(f"已撤掉 {changed} 条经验的标签（原来的「{args.from_}」）")
    print("（只改标签，经验内容一字未动。）")
    return 0 if changed else 1


def cmd_tag(args: argparse.Namespace) -> int:
    store = CondensedStore()
    record = store.get(args.id)
    if record is None:
        print(f"没有 id={args.id} 这条记录")
        return 1
    if args.clear:
        ok = store.set_principle(args.id, None)
        print(f"{'已撤掉标签' if ok else '没改成功'}：{args.id}")
        return 0 if ok else 1
    if not args.set:
        print(f"这条现在的标签是：{record.get('principle') or '（无）'}")
        print(f"内容：{_fmt(record.get('summary'), 70)}")
        print("要改：python memctl.py tag --id <id> --set <原理名>  或  --clear")
        return 0
    ok = store.set_principle(args.id, args.set)
    print(f"{'已改' if ok else '没改成功'}：{args.id} → {args.set}")
    return 0 if ok else 1


def cmd_retrieval(args: argparse.Namespace) -> int:
    """看**检索质量** —— 用户要的"输出别的，不然不好判断"。

    为什么光有逐轮 jsonl 不够：
      · 单轮 top1 高低说明不了什么（"只有一条候选"也会是高）；
      · 看不出**趋势** —— 要聚合才知道"是不是普遍变差了"；
      · 最关键：**日志里没有"用户后来怎样了"**，
        所以这里会用**下一轮的提问**去推断上一轮的结果（规则推断，零成本）。
    """
    from experiments import metrics as mmod

    records = mmod.read_records(limit=args.limit)
    if not records:
        print(f"没有指标记录（{mmod.metrics_path()}）。")
        print("先跑几轮对话：python main.py -m \"随便问一句\"")
        return 0

    summary = mmod.summarize_retrieval(records, recent=args.recent)
    n = summary.get("n", 0)
    if not n:
        print("最近没有可用记录。")
        return 0

    print(f"检索质量摘要 —— 最近 {n} 轮\n")
    print(f"  命中率            {summary['hit_rate']:.1%}"
          f"    （{summary['zero_hit']} 轮一条都没命中）")
    print(f"  top1 平均分       {summary['mean_top1']:.4f}")
    print(f"  平均命中条数      {summary['mean_hits']:.2f}")
    print(f"  下钻比例          {summary['drilldown_rate']:.1%}"
          "    （高 = L2 不够用、老是回头翻原话）")
    print(f"  低置信比例        {summary['low_conf_rate']:.1%}")
    print()
    print(f"  排序三要素均值    相关度 {summary['mean_relevance']:.4f}"
          f" ｜ 近因 {summary['mean_recency']:.4f}"
          f" ｜ 重要性 {summary['mean_importance']:.4f}")
    print(f"  命中来源分布      {summary.get('layers') or '（无）'}")
    print()
    # ★ 前缀缓存：**"省了多少钱"的唯一度量**（用户 2026-10-16 关心成本）
    ch = summary.get("cache_hit_tokens", 0)
    cm = summary.get("cache_miss_tokens", 0)
    if ch or cm:
        print(f"  前缀缓存命中率    {summary.get('cache_hit_rate', 0):.1%}"
              f"    （命中 {ch} / 未命中 {cm} token）")
        print("      为什么看这个：命中部分按**更低单价**计费 —— "
              "这个数越高，同样的对话越便宜。")
        if summary.get("cache_hit_rate", 0) < 0.5:
            print("      ⚠️ 偏低 → 前缀（system prompt）可能在每轮变化；"
                  "把稳定内容放前面能显著提高它")
    else:
        print("  前缀缓存命中率    （暂无数据 —— 要用真后端跑过才有）")
    print(f"  输入/输出 token   {summary.get('prompt_tokens_total', 0)}"
          f" / {summary.get('completion_tokens_total', 0)}")
    print()
    outs = summary.get("outcomes") or {}
    if outs:
        labels = {
            "continued": "自然接着聊（最弱信号）",
            "followup": "追问细节（上次答得不够）",
            "corrected": "明确纠正（上次答错了）",
            "reasked": "换说法重问（上次没找对）",
        }
        print("  用户反馈分布（用下一轮的提问推断，规则判断、零成本）：")
        for key in ("continued", "followup", "corrected", "reasked"):
            if key in outs:
                print(f"      {outs[key]:>4} 轮   {labels.get(key, key)}")
    else:
        print("  用户反馈分布：暂无（同一会话至少要两轮才推断得出）")

    print()
    # 诊断建议：**只提示，不自动改任何参数**（用户要求权重改动必须授权）
    advice: list[str] = []
    if summary["hit_rate"] < 0.6:
        advice.append("命中率偏低 → 可能是库里相关记忆太少，或嵌入后端不匹配")
    if summary["mean_top1"] < 0.45 and summary["hit_rate"] > 0.6:
        advice.append("有命中但分数普遍低 → 检查嵌入模型是否适合中文短句")
    if summary["drilldown_rate"] > 0.7:
        advice.append("下钻比例很高 → L2 浓缩层没起到作用（巩固产出太少或质量不够）")
    if outs.get("corrected", 0) >= max(2, n // 10):
        advice.append("用户纠正次数偏多 → 优先查检索召回了什么，而不是调权重")
    if outs.get("reasked", 0) >= max(2, n // 10):
        advice.append("换说法重问偏多 → 检索的语义覆盖不够（同一件事不同说法没连上）")
    if advice:
        print("  可能的原因（**只是提示，不会自动改任何参数**）：")
        for a in advice:
            print(f"    · {a}")
    else:
        print("  没有明显异常信号。")
    print()
    print("  ⚠️ 调检索权重是**运维动作**，需要显式授权且有冷却期：")
    print("     （接口已预留，见 config.RETRIEVAL_PARAM_OWNERSHIP / PARAM_CHANGE_COOLDOWN_S）")
    return 0


def cmd_tune(args: argparse.Namespace) -> int:
    """看/改**检索参数** —— 用户要求："不推荐 AI 可以乱改"、"由我授权"。

    规则（用户 2026-10-15 定）：
      · 平时不许改（有冷却期，默认 7 天）
      · 冷却期内有**紧急机会**（默认 1 次）——"万一明显发现检索不怎么样"
      · 每次改动都留痕（谁改的、什么时候、为什么、从多少到多少）
    """
    from store.config_governor import MANAGED_PARAMS, ConfigGovernor

    gov = ConfigGovernor()

    if args.history:
        rows = gov.history(args.param, limit=args.limit)
        if not rows:
            print("还没有任何参数改动记录。")
            return 0
        print("检索参数改动历史（审计）\n")
        for row in rows:
            tag = "【紧急】" if row.get("forced") else ""
            print(f"  {row['changed_at'][:19]}  {tag}{row['param']}: "
                  f"{row['old_value']} → {row['new_value']}")
            print(f"      改的人={row['changed_by']}  来源={row.get('source')}")
            if row.get("reason"):
                print(f"      理由：{row['reason']}")
        return 0

    if args.set is not None and args.param:
        if not args.reason:
            print("改参数**必须给理由**（--reason）—— 审计记录里没有理由等于没记。")
            return 2
        decision, audit_id = gov.force_set(
            args.param, args.set, reason=args.reason, changed_by="user")
        if not decision.allowed:
            print(f"❌ 不允许改：{decision.reason}")
            return 1
        tag = "（走了**紧急机会**）" if decision.forced else ""
        print(f"✅ 已改 {args.param} → {args.set}{tag}")
        print(f"   理由：{args.reason}")
        print(f"   审计 id：{audit_id}   剩余紧急机会：{decision.remaining_forced}")
        print("   ⚠️ 注意：这里的改动是**本进程内**生效；要长期保留，"
              "请同时写进 .env（配置优先级：环境变量 > .env > config.py 默认值）")
        return 0

    # 默认：列出所有可管参数的状态
    print("检索参数现状（这些是**全局**的：一改，所有记忆的排序同时变）\n")
    cooldown_days = config.PARAM_CHANGE_COOLDOWN_S / 86400
    print(f"  冷却期：{cooldown_days:.0f} 天 ｜ "
          f"每冷静期紧急机会：{config.PARAM_FORCE_ALLOWANCE} 次\n")
    for name in MANAGED_PARAMS:
        value = getattr(config, name, "（无）")
        owner = config.RETRIEVAL_PARAM_OWNERSHIP.get(name, "未登记")
        bounds = config.RETRIEVAL_W_BOUNDS.get(name)
        bounds_text = f"  合法范围 {bounds[0]}~{bounds[1]}" if bounds else ""
        print(f"  {name:<20} = {value}{bounds_text}")
        print(f"      归属：{owner}")
        decision = gov.check(name)
        mark = "✅ 现在可改" if decision.allowed else "🔒 冷却中"
        if decision.allowed and decision.forced:
            mark = f"⚠️ 冷却中，但可用紧急机会（剩 {decision.remaining_forced + 1}）"
        print(f"      {mark} —— {decision.reason}")
        last = gov.last_change(name)
        if last:
            print(f"      上次改动：{last['changed_at'][:19]} by {last['changed_by']}"
                  f"（{last['old_value']} → {last['new_value']}）")
    print()
    print("改一个参数：python memctl.py tune --param RETRIEVAL_W1 --set 0.45 "
          "--reason \"命中率正常但排序总被近因带偏\"")
    print("看改动历史：python memctl.py tune --history")
    print()
    print("⚠️ AI **不能**自动改这些 —— 它只能提议（走 governor.propose()，")
    print("   留在审计表里等你点头）。这是用户明确要求的边界。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memctl.py",
        description="记忆层管理入口（人用的：看候选、改标签）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cand = sub.add_parser("candidates", help="看/审核 AI 自己起的原理名")
    p_cand.add_argument("--approve", metavar="ID", help="确认某个候选")
    p_cand.add_argument("--reject", metavar="ID", help="拒绝某个候选")
    p_cand.add_argument("-r", "--reason", default="", help="拒绝理由（会存档）")
    p_cand.add_argument("--by", default="user", help="谁审的（默认 user）")
    p_cand.add_argument("--limit", type=int, default=50)
    p_cand.set_defaults(func=cmd_candidates)

    p_prin = sub.add_parser("principles", help="看库里的标签分布")
    p_prin.add_argument("--untagged", action="store_true",
                        help="只看**没打标签**的经验")
    p_prin.add_argument("--limit", type=int, default=50)
    p_prin.set_defaults(func=cmd_principles)

    p_retag = sub.add_parser("retag", help="把一个标签合并进另一个（或撤掉）")
    p_retag.add_argument("--from", dest="from_", required=True, metavar="旧标签")
    p_retag.add_argument("--to", default=None, metavar="新标签",
                         help="不给 = 撤掉标签")
    p_retag.set_defaults(func=cmd_retag)

    p_tag = sub.add_parser("tag", help="查/改**单条**记录的标签")
    p_tag.add_argument("--id", required=True)
    p_tag.add_argument("--set", default=None, metavar="原理名")
    p_tag.add_argument("--clear", action="store_true", help="撤掉标签")
    p_tag.set_defaults(func=cmd_tag)

    p_ret = sub.add_parser("retrieval", help="看检索质量（判断'行不行'）")
    p_ret.add_argument("--recent", type=int, default=50, help="聚合最近多少轮")
    p_ret.add_argument("--limit", type=int, default=2000, help="最多读多少条记录")
    p_ret.set_defaults(func=cmd_retrieval)

    p_tune = sub.add_parser("tune", help="看/改检索参数（需授权 + 冷却期）")
    p_tune.add_argument("--param", default=None, help="参数名，如 RETRIEVAL_W1")
    p_tune.add_argument("--set", default=None, help="新值")
    p_tune.add_argument("--reason", default="", help="为什么改（**必填**）")
    p_tune.add_argument("--history", action="store_true", help="看改动历史")
    p_tune.add_argument("--limit", type=int, default=50)
    p_tune.set_defaults(func=cmd_tune)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config.ensure_dirs()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
