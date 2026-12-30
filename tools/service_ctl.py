"""打包层的控制台：不重启进程也能让服务收尾 / 重启。

```text
python tools/service_ctl.py status      # 现在活着吗、几个会话、队列多深
python tools/service_ctl.py reload      # 收尾 → 换新代码重启（不换进程号）
python tools/service_ctl.py stop        # 收尾 → 退出
python tools/service_ctl.py start       # 后台启动（可选 --user/--persona/--workers）
python tools/service_ctl.py logs -n 80  # 看日志尾巴
```

## 为什么用文件而不是信号

Windows 上"给另一个进程发个自定义信号"没有可移植做法（`os.kill` 在 Windows
只认 Ctrl+C/Ctrl+Break，用错了可能直接杀进程）。文件控制最简单：

- 服务每秒读一次 `<服务目录>/control`
- 读到 `reload` / `stop` 就删掉文件再执行（不会重复触发）

## 服务目录在哪

服务把状态写在自己的 `DATA_DIR/service/`：

- 默认用户：`data/users/default/service/`
- 其他测试用户：`data/users/<名字>/service/`

本工具会**自动找最新的 `status.json`**，所以不用记住是哪个用户。
如果要同时跑多个实例，用 `--dir` 指定其中一个。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DATA_ROOT = ROOT / "data"
FALLBACK_DIR = DATA_ROOT / "service"
ALIVE_WINDOW_S = 20.0


def _service_dirs() -> list[Path]:
    dirs = [FALLBACK_DIR]
    users = DATA_ROOT / "users"
    if users.is_dir():
        dirs.extend(sorted(p / "service" for p in users.iterdir() if p.is_dir()))
    return dirs


def _locate() -> tuple[Path, Path | None]:
    """找最新的 status.json；没有就返回兜底目录。"""
    best_dir = FALLBACK_DIR
    best_path: Path | None = None
    best_mtime = -1.0
    for directory in _service_dirs():
        candidate = directory / "status.json"
        if not candidate.is_file():
            continue
        try:
            mtime = candidate.stat().st_mtime
        except OSError:
            continue
        if mtime > best_mtime:
            best_dir, best_path, best_mtime = directory, candidate, mtime
    return best_dir, best_path


def _read_status(path: Path | None = None) -> dict:
    _, located = (None, path) if path is not None else _locate()
    if located is None or not located.is_file():
        return {}
    try:
        data = json.loads(located.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _alive(status: dict) -> bool:
    if status.get("state") not in {"running", "reloading", "stopping"}:
        return False
    updated = status.get("updated_at")
    if not updated:
        return False
    try:
        moment = datetime.fromisoformat(str(updated))
    except ValueError:
        return False
    return (datetime.now() - moment).total_seconds() <= ALIVE_WINDOW_S


def _pid_alive(pid: object) -> bool:
    """按 PID 判断进程是否还活着（**不依赖 status 心跳**）。

    为什么不能只看 `_alive()`：服务可能正卡在收尾/巩固里，超过 20 秒没写心跳，
    但进程明明还活着。旧逻辑在这种情况下会拒绝写 stop，用户就会觉得"停止没用"。
    """
    try:
        value = int(pid)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    if sys.platform == "win32":
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {value}", "/NH"],
                capture_output=True, text=True, timeout=5, creationflags=flags,
            )
            return str(value) in (result.stdout or "")
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        os.kill(value, 0)
        return True
    except OSError:
        return False


def _write_control(command: str, service_dir: Path | None = None,
                   *, json_output: bool = False) -> int:
    directory, status_path = _locate() if service_dir is None else (service_dir, None)
    status = _read_status(status_path) if status_path else _read_status(directory / "status.json")
    pid = status.get("pid")
    alive = _alive(status)
    process_alive = _pid_alive(pid)
    if command in {"reload", "stop"} and not alive and not process_alive:
        print("[!] 服务看起来没在跑（心跳过期，PID 也不在了）。")
        print(f"    目录：{directory}")
        print(f"    最后状态：state={status.get('state')} updated_at={status.get('updated_at')}")
        return 1
    if command in {"reload", "stop"} and not alive and process_alive:
        print("[!] status 心跳过期，但 PID 还活着（可能正卡在收尾/巩固）。")
        print(f"    仍然写 control；PID={pid}。")
    control = directory / "control"
    control.parent.mkdir(parents=True, exist_ok=True)
    control.write_text(command, encoding="utf-8")
    if json_output:
        print(json.dumps({"ok": True, "command": command,
                          "directory": str(directory)}, ensure_ascii=False, indent=2))
        return 0
    print(f"[OK] 已写入控制命令：{command}（目录 {directory}）")
    print("     服务会在 1 秒内读到；收尾最多约 60 秒（排空 + 巩固）。")
    return 0


def cmd_status(args) -> int:
    directory, status_path = (
        (args.dir, Path(args.dir) / "status.json") if args.dir else _locate()
    )
    status = _read_status(status_path)
    if getattr(args, "json", False):
        payload = {
            "ok": bool(status),
            "alive": _alive(status) if status else False,
            "directory": str(directory),
            **{key: status.get(key) for key in
               ("state", "pid", "user", "persona", "version", "db",
                "started_at", "updated_at", "stats", "report")},
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload["alive"] else 1
    if not status:
        print(f"[i] 还没有 status.json（服务从没启动过？目录：{directory}）")
        return 1
    alive = _alive(status)
    print(f"服务目录    : {directory}")
    print(f"服务状态    : {status.get('state')}  ({'运行中' if alive else '未运行/心跳超时'})")
    print(f"PID         : {status.get('pid')}")
    print(f"用户 / 人格 : {status.get('user')} / {status.get('persona')}")
    print(f"版本        : {status.get('version')}")
    print(f"库          : {status.get('db')}")
    print(f"启动时间    : {status.get('started_at')}")
    print(f"心跳        : {status.get('updated_at')}")
    stats = status.get("stats") or {}
    if stats:
        print("并发统计    :")
        print(f"  workers={stats.get('workers')} inflight={stats.get('inflight')} "
              f"active_chats={stats.get('active_chats')} "
              f"pending_messages={stats.get('pending_messages')}")
        print(f"  已收={stats.get('submitted')} 已处理={stats.get('handled')} "
              f"丢弃={stats.get('dropped')}")
    report = status.get("report")
    if report:
        print(f"上次收尾    : {report}")
    return 0 if alive else 1


def _force_kill(pid: int) -> int:
    """连子进程一起结束（Windows 用 taskkill /T；其他平台按进程组）。"""
    try:
        if sys.platform == "win32":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            result = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, text=True, timeout=20, creationflags=flags,
            )
            return int(result.returncode)
        os.kill(pid, 9)
        return 0
    except (OSError, subprocess.SubprocessError):
        return 1


def cmd_stop(args) -> int:
    directory = Path(args.dir) if args.dir else _locate()[0]
    status = _read_status(directory / "status.json")
    pid = status.get("pid")
    code = _write_control("stop", directory,
                          json_output=getattr(args, "json", False))
    if code != 0 or not pid:
        return code
    print(f"[i] 等待 PID {pid} 退出（最多 75 秒）……")
    deadline = time.time() + 75.0
    while time.time() < deadline:
        if not _pid_alive(pid):
            print("[OK] 服务进程已退出。")
            return 0
        time.sleep(1.0)
    if getattr(args, "force", False):
        # 页面的"关闭"按钮用这个：收尾超时就直接连子进程一起结束。
        code = _force_kill(int(pid))
        print("[OK] 已强制结束进程树。" if code == 0
              else f"[!] 强制结束失败（退出码 {code}），请手工 taskkill /PID {pid} /T /F")
        if getattr(args, "json", False):
            print(json.dumps({"ok": code == 0, "force": True, "pid": pid},
                             ensure_ascii=False, indent=2))
        return 0 if code == 0 else 2
    print(f"[!] 75 秒后 PID {pid} 还在。它可能卡在巩固/LLM 调用里。")
    print(f"    不要再点一次 stop；先看日志：data/users/<user>/service/logs/")
    print(f"    确认要强杀：python tools/service_ctl.py stop --force（或 taskkill /PID {pid} /T /F）")
    return 2


def cmd_reload(args) -> int:
    return _write_control("reload", Path(args.dir) if args.dir else None,
                          json_output=getattr(args, "json", False))


def cmd_start(args) -> int:
    status = _read_status()
    if _alive(status):
        print(f"[!] 已经在跑（PID {status.get('pid')}）。要换代码请用 reload。")
        return 1

    log_dir = FALLBACK_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"console-{datetime.now().strftime('%Y%m%d-%H%M%S')}.log"
    # ⚠️ 用 `pythonw.exe` 起服务：`.venv\Scripts\python.exe` 是个**转接壳**，
    #    它会再拉起基础 Python；实测那个子进程会弹出一个**空白控制台窗口**
    #    （输出已经被重定向到日志，所以窗口里什么都没有）。
    #    pythonw 没有控制台，从根上避免这个窗口。
    launcher = sys.executable
    if sys.platform == "win32":
        candidate = Path(sys.executable).with_name("pythonw.exe")
        if candidate.is_file():
            launcher = str(candidate)
    command = [
        launcher, str(ROOT / "run_service.py"),
        "--user", args.user, "--persona", args.persona,
        "--workers", str(args.workers),
    ]
    if args.no_threads:
        command.append("--no-threads")

    handle = log_path.open("a", encoding="utf-8")
    if sys.platform == "win32":
        import subprocess

        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        process = subprocess.Popen(
            command, cwd=str(ROOT), stdout=handle, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, creationflags=flags,
        )
    else:
        import subprocess

        process = subprocess.Popen(
            command, cwd=str(ROOT), stdout=handle, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True,
        )
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "pid": process.pid,
                          "log": str(log_path)}, ensure_ascii=False, indent=2))
        return 0
    print(f"[OK] 已后台启动，PID {process.pid}")
    print(f"     启动日志：{log_path}")
    print(f"     服务日志：data/users/{args.user}/service/logs/")
    print("     等 3~5 秒后用 `python tools/service_ctl.py status` 看状态。")
    return 0


def cmd_logs(args) -> int:
    directory, _ = (Path(args.dir), None) if args.dir else _locate()
    log_dir = directory / "logs"
    if not log_dir.is_dir():
        log_dir = FALLBACK_DIR / "logs"
    if not log_dir.is_dir():
        print("[i] 还没有日志目录")
        return 1
    files = sorted(log_dir.glob("*.log"))
    if not files:
        print(f"[i] 还没有日志文件（目录 {log_dir}）")
        return 1
    target = files[-1]
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    tail = lines[-args.n:]
    print(f"== {target}（最后 {len(tail)} 行）==")
    for line in tail:
        print(line)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SCML 服务控制台")
    parser.add_argument("--dir", default=None, help="指定服务目录（多实例时用）")
    parser.add_argument("--json", action="store_true", help="输出 JSON（给管理页面用）")
    sub = parser.add_subparsers(dest="command", required=True)

    def _sub(name: str, **kwargs):
        child = sub.add_parser(name, **kwargs)
        child.add_argument("--json", action="store_true", help="输出 JSON")
        return child

    _sub("status", help="看服务状态")
    stop = _sub("stop", help="收尾后退出")
    stop.add_argument("--force", action="store_true",
                      help="收尾超时就直接结束进程树")
    _sub("reload", help="收尾后换新代码重启")

    start = _sub("start", help="后台启动")
    start.add_argument("--user", default="default")
    start.add_argument("--persona", default="blue_fish")
    start.add_argument("--workers", type=int, default=4)
    start.add_argument("--no-threads", action="store_true")

    logs = sub.add_parser("logs", help="看日志尾巴")
    logs.add_argument("-n", type=int, default=80)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handlers = {
        "status": cmd_status, "stop": cmd_stop, "reload": cmd_reload,
        "start": cmd_start, "logs": cmd_logs,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
