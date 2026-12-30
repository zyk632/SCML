"""SCML 打包层入口：把 QQ 机器人跑成一个**可停止、可更新、可观测**的服务。

**开源个人版默认**：`--single-user` 单用户单库（所有会话共用 `data/users/default/store.db`）。
多人测试用的按 QQ 会话分库（`TenantRouter`）保留为 `--multi-user`，默认不开。

## 用法

    .venv\\Scripts\\python.exe run_service.py --persona blue_fish
    # 可选：--multi-user（按 QQ 会话分库）；--backend / --embed / --workers 等

或者双击 `启动QQ.bat`。

## 为什么要有这个入口（而不是继续用 launch_qq.py）

旧入口只做三件事：建 mind、连平台、等 Ctrl+C。它回答不了测试阶段的两个问题：

1. **停机更新**：停的时候要先把正在回答的消息跑完、把会话巩固掉，
   再换代码重启 —— 不能直接杀进程（会把回复截断、把材料留在半路）。
2. **多人并发**：一个 worker 串行处理所有会话，一个人慢就全慢。

所以这里接 `service.runtime.BotRuntime`（带 `ChatDispatcher`），并加了：

- `data/service/status.json`：此刻的状态（版本、在线会话、队列深度）
- `data/service/control`：写 `reload` / `stop` 就能让服务收尾
- `data/service/logs/YYYY-MM-DD.log`：控制台输出同时落盘

## 更新流程（测试人员不用停）

```text
① 测出问题（QQ 里 / 看日志）
② python tools/service_ctl.py stop      # 或 Ctrl+C
③ 改代码 → python check-code.py         # 必须 exit 0
④ python tools/service_ctl.py reload    # 或者重新双击启动
```

停机时间 = 排空（≤15 秒）+ 巩固（≤45 秒，可调）。
期间用户在 QQ 里发的消息**收不到**（没有 webhook 缓存）。
**默认不发**「我更新一下」公告——状态看 `status.json` / `查看状态.bat` 即可；
确实想发再加 `--announce`。
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()


def prepare_user_dir(user: str) -> Path:
    """给这个用户建独立的数据目录（和 launch_qq.py 的隔离方式一致）。

    ⚠️ 必须在 `import config` 之前调用 —— config 在导入时就把 DATA_DIR 定下来了。
    """
    safe = "".join(ch for ch in (user or "default") if ch.isalnum() or ch in "-_") or "default"
    path = ROOT / "data" / "users" / safe
    path.mkdir(parents=True, exist_ok=True)
    return path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="SCML QQ 机器人服务（官方 API v2）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--user", default="default", help="数据目录名（默认 default = data/users/default）")
    parser.add_argument("--persona", default="blue_fish", help="人格（personas/ 下的文件名）")
    parser.add_argument(
        "--workers", type=int, default=4,
        help="同时处理的会话数（默认 4）",
    )
    parser.add_argument("--no-threads", action="store_true", help="关掉会话内记忆（话题线）")
    parser.add_argument("--backend", default=None, help="LLM 后端覆盖（deepseek/mock/ollama）")
    parser.add_argument("--embed", default=None, help="嵌入后端覆盖（local/mock/none）")
    parser.add_argument("--db", default=None, help="库路径覆盖（默认 data/users/<user>/store.db）")
    parser.add_argument(
        "--single-user", dest="single_user", action="store_true", default=True,
        help="个人版（默认）：所有会话共用一个库",
    )
    parser.add_argument(
        "--multi-user", dest="single_user", action="store_false",
        help="按 QQ 会话分库（原多用户测试版；每个会话一个独立库）",
    )
    parser.add_argument("--app-id", default=None, help="覆盖 QQ_BOT_APPID（一般用 .env）")
    parser.add_argument("--app-secret", default=None, help="覆盖 QQ_BOT_SECRET（一般用 .env）")
    parser.add_argument(
        "--announce", action="store_true",
        help="停机时发「我更新一下，马上回来」的主动消息（默认不发，看 status 即可）",
    )
    # 兼容旧脚本：以前是 --no-announce，现在默认就不发，所以它变成无操作。
    parser.add_argument("--no-announce", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--drain-timeout", type=float, default=15.0, help="停止时等正在回答的消息跑完（秒）"
    )
    parser.add_argument(
        "--consolidate-timeout", type=float, default=45.0, help="停止时会话巩固的总时限（秒）"
    )
    parser.add_argument(
        "--allow-multi-instance", action="store_true",
        help="允许同一台机器起多个实例（**调试用**；正常会抢消息、msg_seq 撞车）",
    )
    return parser


# ---------------------------------------------------------------- 控制文件

def _read_control(path: Path) -> str:
    """读一次控制文件；读完就删（避免重复执行同一条命令）。"""
    if not path.is_file():
        return ""
    try:
        command = path.read_text(encoding="utf-8").strip().lower()
    except OSError:
        return ""
    try:
        path.unlink()
    except OSError:
        pass
    return command


def load_aliases(path: Path) -> dict[str, str]:
    """读 `data/tenants.json`：把某个 QQ 会话映射到已有租户名。

    例：`{"c2c:<你的openid>": "default"}` —— 换到分库模式后还能接着用 `default` 库。
    文件不存在就返回空（不是错误）。
    """
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[!] tenants.json 读不出来，忽略：{type(exc).__name__}: {exc}")
        return {}
    if not isinstance(data, dict):
        print("[!] tenants.json 不是对象，忽略")
        return {}
    return {str(key): str(value) for key, value in data.items()}


def _clear_stale_control(path: Path) -> bool:
    """启动时清掉上一次残留的 stop/reload；返回是否清掉了。"""
    if not path.exists():
        return False
    try:
        path.unlink()
        return True
    except OSError as exc:
        print(f"[!] 清理残留控制文件失败：{type(exc).__name__}: {exc}")
        return False


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    # ★ 单实例锁：两个进程同时收同一条 QQ 消息会各回一次，
    #   表现为 msg_seq 撞车（40054005）+ 消息太密。必须在最前面拦住。
    lock = None
    if not args.allow_multi_instance:
        from service.lock import ServiceLock

        lock = ServiceLock(ROOT / "data" / "service.lock")
        if not lock.acquire():
            print("[x] 已经有一个 SCML 服务在跑了。")
            print("    同一个机器人起两个实例会重复回复、msg_seq 撞车。")
            print("    先双击 `停止测试.bat`，或确认另一个窗口已经关掉。")
            print("    （确实要多开：加 --allow-multi-instance，仅调试用）")
            return 6
        atexit.register(lock.release)

    # ① 先定数据目录 / 开关（**必须在 import config 之前**）
    user_dir = prepare_user_dir(args.user)
    os.environ["DATA_DIR"] = str(user_dir)
    if not args.no_threads:
        os.environ["MESSAGE_MODEL_ENABLED"] = "1"
    os.environ["SCML_PERSONA"] = args.persona
    if args.backend:
        os.environ["LLM_BACKEND"] = args.backend
    if args.embed:
        os.environ["EMBED_BACKEND"] = args.embed

    import config  # noqa: E402

    from service.status import (  # noqa: E402
        StatusFile, git_commit, install_file_log,
    )

    log_path = install_file_log(config.DATA_DIR / "service" / "logs")
    status = StatusFile(config.DATA_DIR / "service" / "status.json")
    control_path = config.DATA_DIR / "service" / "control"
    control_path.parent.mkdir(parents=True, exist_ok=True)
    # ★ 启动时清掉上次残留的 stop/reload：否则服务一起来就“收到 stop”，
    # 表现为“双击启动后秒退”。控制文件是一条一次性命令，不是持久状态。
    if _clear_stale_control(control_path):
        print("[i] 已清理上次残留的控制文件（stop/reload）")

    app_id = args.app_id or config.QQ_BOT_APPID
    app_secret = args.app_secret or config.QQ_BOT_SECRET
    commit = git_commit(ROOT)
    db_path = Path(args.db) if args.db else (user_dir / "store.db")
    data_root = user_dir.parent                    # data/users/
    aliases = load_aliases(ROOT / "data" / "tenants.json")
    mode_text = "个人版（单库 · 所有会话共用）" if args.single_user else "多用户（按 QQ 会话分库）"
    db_label = str(db_path) if args.single_user else str(data_root)

    print("=" * 66)
    print("SCML · QQ 机器人（官方 API v2）")
    print("=" * 66)
    print(f"  数据目录名    : {args.user}")
    print(f"  数据目录      : {user_dir}")
    print(f"  分库方式      : {mode_text}")
    print(f"  库            : {db_label}")
    print(f"  会话内记忆    : {'开' if config.MESSAGE_MODEL_ENABLED else '关'}")
    print(f"  人格          : {config.SCML_PERSONA}")
    print(f"  并发会话数    : {args.workers}")
    print(f"  版本          : {commit}")
    print(f"  日志          : {log_path}")
    print("=" * 66)

    if not app_id or not app_secret:
        print()
        print("[x] 没有 QQ_BOT_APPID / QQ_BOT_SECRET。")
        print("    去 https://q.qq.com 的机器人管理端 → 开发设置里拿，写进 .env：")
        print("      QQ_BOT_APPID=...")
        print("      QQ_BOT_SECRET=...")
        print("    （AppSecret 只放 .env，不要发给我、不要提交到 git）")
        return 2
    if not config.LLM_API_KEY:
        print("[x] 没有 LLM_API_KEY。请在 .env 里配好再启动。")
        return 2

    # ② 组装
    from embedding import get_embedder  # noqa: E402
    from llm import get_client  # noqa: E402
    from platforms.qqbot import QQBotPlatform  # noqa: E402
    from service.runtime import BotRuntime  # noqa: E402
    from service.tenants import TenantRouter  # noqa: E402

    try:
        llm = get_client()
        embedder = get_embedder()
        platform = QQBotPlatform(
            app_id=app_id,
            client_secret=app_secret,
            base_url=config.QQ_BOT_BASE_URL,
            intents=config.QQ_BOT_INTENTS,
            reconnect_seconds=config.QQ_BOT_RECONNECT_S,
            http_timeout=config.QQ_BOT_HTTP_TIMEOUT_S,
            log=print,
        )
        if args.single_user:
            runtime = BotRuntime(
                platform=platform,
                db_path=db_path,
                llm=llm,
                embedder=embedder,
                log=print,
                workers=max(1, args.workers),
            )
        else:
            # 默认：每个 QQ 会话一个独立库（测试人员之间不混数据）。
            # `data/tenants.json` 可以把某个 openid 映射到已有租户（比如 default）。
            runtime = TenantRouter(
                platform=platform,
                data_root=data_root,
                llm=llm,
                embedder=embedder,
                log=print,
                workers=max(1, args.workers),
                message_model_enabled=config.MESSAGE_MODEL_ENABLED,
                aliases=aliases,
            )
    except Exception as exc:  # noqa: BLE001
        print(f"[x] 初始化失败：{type(exc).__name__}: {exc}")
        return 3

    # ③ 信号：Ctrl+C / 关窗口 / 任务管理器结束
    stop_event = threading.Event()

    def _on_signal(signum, _frame):  # noqa: ANN001
        print(f"\n[i] 收到信号 {signum}，准备收尾……")
        stop_event.set()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass

    started_at = time.time()
    try:
        runtime.start()
    except Exception as exc:  # noqa: BLE001
        print(f"[x] 启动失败：{type(exc).__name__}: {exc}")
        status.write(
            state="failed", user=args.user, version=commit, pid=os.getpid(),
            error=f"{type(exc).__name__}: {exc}",
        )
        return 4

    status.write(
        state="running", user=args.user, persona=config.SCML_PERSONA,
        version=commit, workers=args.workers, db=db_label, mode=("single" if args.single_user else "multi"),
        started_at=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started_at)),
        stats=runtime.stats(),
    )
    print()
    print("  在 QQ 里私聊机器人、或在群里 @ 它即可。")
    print("  `/new` 开新会话（旧记忆还在）。")
    print("  停止：Ctrl+C；或者 python tools/service_ctl.py stop")
    print("  更新：python tools/service_ctl.py reload（会先收尾再重启）")
    print()

    reload_requested = False
    last_status = 0.0

    # 主动消息：只在到点时醒；开关关着时几乎零开销（见 scheduler/loop.py）。
    # ⚠️ 现在 sender=None —— 只记 would_send，不会真的发消息。
    from scheduler.loop import get_loop

    proactive_loop = get_loop()
    proactive_loop.log = print
    # 发送通道：和普通回复走同一条路（platform.send_text）。
    # 配置 `enabled=false` 时根本不会走到这里；打开前请先在控制台"预览一条"。
    def _send_proactive(chat_id: str, text: str) -> Any:
        return runtime.platform.send_text(chat_id, text)

    proactive_loop.sender = _send_proactive
    try:
        while not stop_event.is_set():
            command = _read_control(control_path)
            if command == "reload":
                print("[i] 收到 reload：收尾后重启进程")
                reload_requested = True
                break
            if command == "stop":
                print("[i] 收到 stop：收尾后退出")
                break
            if command:
                print(f"[!] 不认识的控制命令：{command!r}（只认 reload / stop）")

            now = time.time()
            if now - last_status >= 5.0:
                last_status = now
                status.write(
                    state="running", user=args.user, persona=config.SCML_PERSONA,
                    version=commit, workers=args.workers, db=db_label, mode=("single" if args.single_user else "multi"),
                    started_at=time.strftime(
                        "%Y-%m-%d %H:%M:%S", time.localtime(started_at)
                    ),
                    uptime_s=round(now - started_at, 1),
                    stats=runtime.stats(),
                )
            try:
                proactive_loop.maybe_tick()
                wake = proactive_loop.next_wakeout()
            except Exception as exc:  # noqa: BLE001 —— 主动消息坏了不能拖垮聊天
                print(f"[!] 主动消息调度异常（已忽略）：{type(exc).__name__}: {exc}")
                wake = 1.0
            stop_event.wait(min(1.0, max(0.2, wake)))
    except KeyboardInterrupt:
        pass
    finally:
        status.write(state="stopping" if not reload_requested else "reloading",
                     user=args.user, version=commit, db=db_label, mode=("single" if args.single_user else "multi"))
        announce = "（我更新一下，马上回来）" if args.announce else ""
        report = runtime.stop(
            drain_timeout=args.drain_timeout,
            consolidate_timeout=args.consolidate_timeout,
            announce=announce,
        )
        status.write(
            state="stopped", user=args.user, version=commit, db=db_label, mode=("single" if args.single_user else "multi"),
            uptime_s=round(time.time() - started_at, 1), report=report,
        )

    if reload_requested:
        # `os.execv`：同一个进程号换成新代码。数据库连接都是"每次调用新建/关闭"，
        # 所以没有残留连接。日志文件会在新进程里重新打开。
        print("[i] 重新启动进程（加载新代码）……")
        sys.stdout.flush()
        if lock is not None:
            # 新进程要重新拿锁；不释放的话 execv 后自己会把自己挡住
            lock.release()
        try:
            os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])
        except OSError as exc:
            print(f"[x] 重启失败：{exc}。请手动重新启动。")
            return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
