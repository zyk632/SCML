"""门禁自检的共用逻辑。

两个批次的自检做的事完全一样：跑基线 → 逐个注入错值 → 确认每次都变红 → 恢复现场。
差别只有「测哪个脚本」和「注入哪些错值」。所以把机制放这里，各批次只声明数据 ——
避免复制粘贴出两份会各自漂移的实现。

为什么自检本身也要有（CODING_STANDARDS §六.6）：
    一个永远通过的检查，比没有检查更危险。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(ROOT))
from console_io import force_utf8_stdout  # noqa: E402

# ⚠️ 必须在这里也调一次。漏掉时的真实后果：
#   控制台是 GBK 时，本脚本输出 GBK 字节，而调用方（check-code.py）按 UTF-8 解码，
#   中文全变成替换字符 `�` → 它按中文数"抓到几次注入"就数成 0 →
#   **门禁显示"0 次被抓到"却仍然通过** —— 一个假绿的汇总。
force_utf8_stdout()

# 给调用方一个**不依赖中文**的机器可读结果行（ASCII），见 run_batch_selfcheck 末尾。
RESULT_MARKER = "SCML-SELFCHECK"


def run_target(script: str, injection: str | None = None, timeout: float = 300.0) -> tuple[int, str]:
    """跑一次被测脚本。injection=None 表示不注入（应全绿）。

    ⚠️ 刻意**不用 `text=True`**（CODING_STANDARDS §六.3）：
    Windows 上 text 模式按 GBK 解码，读线程抛异常后 stdout 变成 None，
    于是"有没有输出"的判据永远通过 —— 那就是个假绿门禁。
    这里拿 bytes 自己 decode("utf-8", "replace")。
    """
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("SCML_INJECT", None)
    if injection:
        env["SCML_INJECT"] = injection

    try:
        proc = subprocess.run(
            [sys.executable, str(ROOT / script)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, f"超时（{timeout} 秒）"
    return proc.returncode, (proc.stdout or b"").decode("utf-8", "replace")


def describe_failure(code: int, out: str) -> str:
    """把"它红成什么样"说清楚：断言失败 / 抛异常崩掉 / 非零退出但没汇总行。"""
    if code == 0:
        return "既没非零退出，也没报失败"
    failed_n = 0
    for line in out.splitlines():
        if line.strip().startswith("通过 ") and "失败" in line:
            try:
                failed_n = int(line.split("失败")[1].strip().split("条")[0])
            except (IndexError, ValueError):
                failed_n = 0
    if failed_n > 0:
        return f"{failed_n} 条断言失败"
    if "Traceback (most recent call last)" in out:
        return "直接抛异常崩掉"
    return "非零退出但没汇总行"


def run_batch_selfcheck(
    title: str,
    script: str,
    cases: list[tuple[str, str]],
) -> int:
    """跑一个批次的自检。cases 是 [(注入名, 这条门禁在防什么), ...]。"""
    print(f"门禁自检（{title}）：往被测脚本里注入错值，看它会不会红\n")

    code, out = run_target(script)
    baseline_ok = code == 0 and "失败 0 条" in out
    print(f"  基线（不注入）            -> 退出码 {code}  "
          f"{'[OK] 绿，本该如此' if baseline_ok else '[FAIL] 本该是绿的'}")

    caught = 0
    for injection, why in cases:
        code, out = run_target(script, injection)
        # 判据（反向兜底）：**退出码非 0 就算抓住**。
        # 不去找某句特定文案 —— 注入错值后目标可能断言失败、也可能直接抛异常崩掉，
        # 两种都是"红了"，都得算抓住。（第一版只认断言失败，漏掉了崩溃那种。）
        hit = code != 0
        caught += 1 if hit else 0
        flag = "[OK] 变红了" if hit else "[FAIL] 没抓住！"
        print(f"  注入 {injection:<18} -> 退出码 {code}  {flag}  "
              f"{describe_failure(code, out)}   （防的是：{why}）")

    code, out = run_target(script)
    restored = code == 0 and "失败 0 条" in out
    print(f"  恢复现场（再跑一次）      -> 退出码 {code}  "
          f"{'[OK] 绿，没留脏状态' if restored else '[FAIL] 没恢复干净'}")

    all_ok = baseline_ok and caught == len(cases) and restored
    print(f"\n{'-' * 62}")
    if all_ok:
        print(f"{title} 自检通过：{caught} 次注入全部被抓到，且门禁本身可以变绿。")
    else:
        print(f"{title} 自检失败：{len(cases) - caught} 次注入没被抓住。")

    # 机器可读的结果行：**纯 ASCII**，任何编码/管道都不该弄坏它。
    # 调用方（check-code.py）靠这一行汇报"抓到几次"，不要去数中文 —— 中文一进管道就可能变 `�`。
    print(f"{RESULT_MARKER} cases={len(cases)} caught={caught} ok={1 if all_ok else 0}")
    return 0 if all_ok else 1
