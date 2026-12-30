"""生成「当前仓库真实状态」——给文档用的，**不手写数字**。

外部评审 2026-10-16 的建议（`04_文档一致性与事实核对.md` 第七节）：

> 状态速查不要手写提交数，生成文档时由命令注入 commit hash 和 count。

**为什么必须这样**：我自己就写错过 —— 同一个桌面文档里
提交数同时出现 14 和 12（实际 19），断言数写 1011（实际 977）。
手写数字**没有任何地方会对它报错**，所以它会一直错下去，
而下一个读文档的人（或 AI）会基于错的数字做判断。

用法：

    python tools/gen_status.py            # 打印给人看
    python tools/gen_status.py --md       # 输出 Markdown 表格（可直接贴进文档）

⚠️ **它会跑全部 verify 脚本**（离线、不花钱、约 1~3 分钟）。
如果只想看提交数，加 `--quick`。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "Scripts" / "python.exe"
if not PY.is_file():
    PY = Path(sys.executable)


def batches_from_gate() -> list[tuple[str, str, str]]:
    """从 `check-code.py` 的 BATCHES **读**批次表（不手写）。

    ⚠️ 为什么必须读而不是写死（我踩过）：
      我第一版手写了一份文件清单，里面写了 `verify_batch4.py`（**不存在**），
      同时**漏了 `verify_m1.py`** —— 于是算出的批次数是 16，
      而 `check-code.py` 说是 17。**两个数字都是"权威的"，但互相矛盾。**

      手写清单的问题和手写数字一样：**没有任何地方会对它报错**。
      从门禁读，就永远和门禁一致（门禁加批次，这里自动跟上）。
    """
    source = (ROOT / "check-code.py").read_text(encoding="utf-8")
    found: list[tuple[str, str, str]] = []
    for match in re.finditer(
        r'\(\s*"([^"]+)"\s*,\s*"(verify_[a-z_0-9]+\.py)"\s*,\s*"([^"]+)"\s*\)',
        source,
    ):
        found.append((match.group(1), match.group(2), match.group(3)))
    return found


def _run(cmd: list[str], *, env: dict | None = None, timeout: float = 300.0) -> str:
    merged = dict(os.environ)
    merged["PYTHONIOENCODING"] = "utf-8"
    if env:
        merged.update(env)
    try:
        proc = subprocess.run(
            cmd, cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, env=merged,
        )
        return (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        return f"<!TIMEOUT {timeout}s>"


def git_info() -> dict:
    count = _run(["git", "rev-list", "--count", "HEAD"]).strip().splitlines()
    head = _run(["git", "rev-parse", "--short", "HEAD"]).strip()
    status = _run(["git", "status", "--short"]).strip()
    dirty = [ln for ln in status.splitlines() if ln.strip()]
    return {
        "commit": head or "?",
        "commit_count": count[0] if count and count[0].isdigit() else "?",
        "dirty_files": len(dirty),
        "dirty_list": dirty[:10],
    }


def verify_stats() -> dict:
    """逐个跑 verify 脚本，累计断言数与失败数。批次表**从门禁读**。"""
    batches = batches_from_gate()
    total_passed = 0
    total_failed = 0
    failed_files: list[str] = []
    missing: list[str] = []
    for _title, name, _selfcheck in batches:
        path = ROOT / name
        if not path.is_file():
            missing.append(name)
            continue
        out = _run([str(PY), name], timeout=300.0)
        match = re.search(r"SCML-VERIFY passed=(\d+) failed=(\d+)", out)
        if not match:
            failed_files.append(f"{name}（没有 SCML-VERIFY 标记）")
            continue
        total_passed += int(match.group(1))
        failed = int(match.group(2))
        total_failed += failed
        if failed:
            failed_files.append(f"{name}（失败 {failed}）")
    # ★ 磁盘上有、但**没进任何批次**的 verify 脚本 —— 这是真实风险，要报出来
    in_gate = {name for _t, name, _sc in batches}
    on_disk = {p.name for p in ROOT.glob("verify_*.py")}
    ungated = sorted(on_disk - in_gate)
    return {
        "batch_count": len(batches) - len(missing),
        "passed": total_passed,
        "failed": total_failed,
        "failed_files": failed_files,
        "missing": missing,
        "ungated": ungated,
    }


def injection_stats() -> dict:
    """跑每个批次的故障注入自检，累计「故意注入」次数。自检脚本也**从门禁读**。"""
    cases = 0
    caught = 0
    detail: list[str] = []
    scripts = sorted({sc for _t, _n, sc in batches_from_gate()})
    for rel in scripts:
        script = ROOT / rel
        if not script.is_file():
            detail.append(f"{rel}: 自检脚本不存在")
            continue
        out = _run([str(PY), str(script)], env={"SCML_INJECT": ""}, timeout=300.0)
        match = re.search(r"SCML-SELFCHECK cases=(\d+) caught=(\d+) ok=(\d+)", out)
        if not match:
            detail.append(f"{script.name}: 没有 SELFCHECK 标记")
            continue
        c, k = int(match.group(1)), int(match.group(2))
        cases += c
        caught += k
        if c != k or match.group(3) != "1":
            detail.append(f"{script.name}: cases={c} caught={k} ok={match.group(3)}")
    return {"cases": cases, "caught": caught, "problems": detail}


def real_smoke_info() -> dict:
    """读**真实后端冒烟**的结果（`experiments/real_smoke_trace.json`）。

    ⚠️ 这里**不主动跑**真实冒烟 —— 它会花钱、要几分钟。
    只读最近一次的 trace。所以结论必须带上**时间戳**：
    "上次真实冒烟通过"和"现在真实可用"不是一回事。
    """
    trace = ROOT / "experiments" / "real_smoke_trace.json"
    if not trace.is_file():
        return {"status": "从未跑过", "passed": 0, "failed": 0,
                "at": "", "stale": True}
    try:
        data = json.loads(trace.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"status": f"trace 读不出来（{type(exc).__name__}）",
                "passed": 0, "failed": 0, "at": "", "stale": True}
    at = str(data.get("finished_at") or data.get("started_at") or "")
    passed = int(data.get("passed") or 0)
    failed = int(data.get("failed") or 0)
    # 距今超过 7 天就标"可能过时"
    #
    # ⚠️ 要处理"naive 时间戳"：我第一版用 `time.strftime` 写 trace（**不带时区**），
    #    而 `datetime.now().astimezone()` 是**带时区**的 —— 两者相减直接
    #    `TypeError: can't subtract offset-naive and offset-aware datetimes`。
    #    两个产生方都要修：写入侧加时区，读取侧也不许崩。
    stale = True
    if at:
        try:
            stamp = datetime.fromisoformat(at)
            if stamp.tzinfo is None:
                stamp = stamp.astimezone()      # 当成本地时间，别让它崩
            stale = (datetime.now().astimezone() - stamp).days >= 7
        except (ValueError, TypeError):
            stale = True
    return {
        "status": f"{passed} 通过 / {failed} 失败",
        "passed": passed, "failed": failed, "at": at,
        "scenarios": len(data.get("scenarios") or []),
        "stale": stale,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="生成仓库真实状态（不手写数字）")
    parser.add_argument("--md", action="store_true", help="输出 Markdown 表格")
    parser.add_argument("--quick", action="store_true", help="只报 git 状态，不跑测试")
    args = parser.parse_args()

    g = git_info()
    # 时间戳**不许进测试**（本项目有跨进程确定性要求），但状态头需要它
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    smoke = real_smoke_info()

    if args.quick:
        stats = {"batch_count": "（未跑）", "passed": "（未跑）", "failed": "（未跑）",
                 "failed_files": [], "missing": [], "ungated": []}
        inj = {"cases": "（未跑）", "caught": "（未跑）", "problems": []}
    else:
        stats = verify_stats()
        inj = injection_stats()

    if args.md:
        print("| 项 | 值 |")
        print("|---|---|")
        print(f"| 生成时间 | {now} |")
        print(f"| Git 提交 | `{g['commit']}`（共 {g['commit_count']} 个提交点） |")
        dirty = "**⚠️ 有未提交改动**" if g["dirty_files"] else "干净"
        print(f"| 工作树 | {dirty}（{g['dirty_files']} 项） |")
        print(f"| 验收批次 | {stats['batch_count']} |")
        print(f"| 断言 | **{stats['passed']} 通过 / {stats['failed']} 失败** |")
        print(f"| 故障注入 | {inj['caught']} / {inj['cases']} 被抓到 |")
        if stats.get("ungated"):
            print(f"| ⚠️ 未进批次 | {'、'.join(stats['ungated'])} |")
        smoke_line = smoke["status"]
        if smoke["at"]:
            smoke_line += f"（{smoke['at'][:16]}"
            smoke_line += "，**可能已过时**）" if smoke["stale"] else "）"
        print(f"| 真实后端冒烟 | {smoke_line} |")
        return 0

    print("=" * 56)
    print("SCML 当前仓库真实状态")
    print("=" * 56)
    print(f"生成时间       {now}")
    print(f"Git 提交       {g['commit']}（共 {g['commit_count']} 个提交点）")
    if g["dirty_files"]:
        print(f"工作树         ⚠️ 有 {g['dirty_files']} 项未提交改动：")
        for line in g["dirty_list"]:
            print(f"                 {line}")
    else:
        print("工作树         干净")
    print(f"验收批次       {stats['batch_count']}")
    print(f"断言           {stats['passed']} 通过 / {stats['failed']} 失败")
    print(f"故障注入       {inj['caught']} / {inj['cases']} 被抓到")
    smoke_line = smoke["status"]
    if smoke["at"]:
        smoke_line += f"（{smoke['at'][:16]}"
        smoke_line += "，**可能已过时** —— 重跑：python experiments/real_smoke.py）" \
            if smoke["stale"] else "）"
    print(f"真实后端冒烟   {smoke_line}")
    print("               （⚠️ 这是 `experiments/real_smoke.py` 的结果，不是本次现场跑的）")
    for label, items in (("断言失败", stats["failed_files"]),
                         ("缺少文件", stats["missing"]),
                         ("自检问题", inj["problems"]),
                         ("⚠️ 有 verify 脚本但**没进任何批次**（等于没被门禁保护）",
                          stats.get("ungated") or [])):
        if items:
            print(f"\n⚠️ {label}：")
            for item in items:
                print(f"  · {item}")
    print()
    print("⚠️ 提示：文档里的数字应该由本脚本生成，**不要手写** ——")
    print("   手写数字没有任何地方会对它报错（我自己就写错过提交数和断言数）。")
    return 1 if (stats["failed"] or inj["problems"]) else 0


if __name__ == "__main__":
    sys.exit(main())
