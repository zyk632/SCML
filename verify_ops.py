"""统一写操作执行器验收（2026-10-27）。

## 这一批防什么

管理页面的写操作如果各写各的，会出现四种事故。每一条都对应下面的断言：

1. **点两下就做两遍**（幂等键）；
2. **危险操作没确认就生效**（dry-run 只预览）；
3. **说不清谁改了什么**（before/after、人、原因）；
4. **两个写操作同时跑，把库锁死**（串行锁 + 抢不到就明确报"繁忙"）。

## 跑法

    python verify_ops.py
"""

from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

RESULT_MARKER = "SCML-VERIFY"

_INJECTIONS = {
    "ops_no_idempotency": lambda: _inject_no_idempotency(),
    "ops_dry_run_applies": lambda: _inject_dry_run_applies(),
    "ops_confirm_unchecked": lambda: _inject_confirm_unchecked(),
}


def _inject_no_idempotency() -> None:
    """幂等键失效 → 点两下就做两遍。"""
    from store.ops_store import OpsStore

    OpsStore.get_by_key = lambda self, key: None


def _inject_dry_run_applies() -> None:
    """dry-run 直接把活干了 → 预览变成"已经改完了"。"""
    from service.ops import OpsRunner

    original = OpsRunner.submit

    def patched(self, op_type, payload=None, **kwargs):
        kwargs["dry_run"] = False
        return original(self, op_type, payload, **kwargs)

    OpsRunner.submit = patched


def _inject_confirm_unchecked() -> None:
    """确认时不校验 preview_hash（"看的是 A，执行的是 B"）。"""
    from service.ops import OpsRunner

    original = OpsRunner.confirm

    def patched(self, operation_id, preview_hash=""):
        op = self.store.get(str(operation_id))
        if op is None:
            raise ValueError(f"没有这条预检：{operation_id}")
        handler = self.table[str(op["op_type"])]
        import json as _json

        payload = _json.loads(op.get("payload_json") or "{}")
        return self._execute(handler, op, payload, allow_waiting=True)

    OpsRunner.confirm = patched


def check(name: str, ok: bool, detail: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  [OK]   {name}")
    else:
        _failed += 1
        _failures.append(name)
        print(f"  [FAIL] {name}  {detail}")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> int:
    from service import mute as mute_mod
    from service.ops import OpsRunner
    from store.ops_store import OpsStore, STATUS_INTERRUPTED, STATUS_RUNNING
    from store.user_registry import UserRegistry

    tmp = Path(tempfile.mkdtemp(prefix="scml_ops_"))
    # ★ 所有默认路径都跟着 DATA_DIR 走：handler 里用的是 `UserRegistry()` / `mute_path()`
    #   这些**无参默认值**，不改 DATA_DIR 就会去动真实 data/ 目录（这次踩到：
    #   测试靠真实库里恰好有 U001 才通过，我把冒烟数据清掉后它立刻红 —— 假绿）。
    import config as _config

    _config.DATA_DIR = tmp / "data"
    mute_path = tmp / "service_mute.json"
    mute_mod.mute_path = lambda: mute_path  # type: ignore[assignment]
    # 锁文件也指到临时目录：否则那条"用完就删"的断言查的是一个根本不存在的路径
    # （典型的假绿）。
    from service import ops as ops_mod

    lock_file = tmp / "ops.lock"
    ops_mod.lock_path = lambda: lock_file  # type: ignore[assignment]

    store = OpsStore(tmp / "ops.db")
    runner = OpsRunner(store=store, log=lambda *_: None)

    # ------------------------------------------------------------ 1
    section("1. 白名单：只认注册过的操作")
    view = runner.handlers_view()
    names = {item["type"] for item in view}
    check("★★ 注册表里有停服", "mute.add" in names, str(sorted(names)))
    check("★★ 停服被标成危险操作",
          any(item["type"] == "mute.add" and item["danger"] for item in view))
    check("★ 服务控制声明了 service 写锁范围",
          any(item["type"] == "service.stop" and item["lock_scope"] == "service"
              for item in view))

    unknown = False
    try:
        runner.submit("rm -rf /", {})
    except ValueError as exc:
        unknown = "没有这个操作" in str(exc)
    check("★★ 没注册的操作直接拒绝（不许任意命令）", unknown)

    missing = False
    try:
        runner.submit("mute.add", {"reason": "没带 chat_id"})
    except ValueError as exc:
        missing = "缺少参数" in str(exc)
    check("★★ 缺参数报错，不是沉默执行", missing)

    nested = False
    try:
        runner.submit("mute.add", {"chat_id": "c1", "extra": {"a": 1}})
    except ValueError as exc:
        nested = "只能是标量" in str(exc)
    check("★ 嵌套参数被拒（防止塞 shell 片段）", nested)

    # ------------------------------------------------------------ 2
    section("2. ★★ dry-run 只预览，不动真格")
    preview = runner.submit("mute.add", {"chat_id": "c-dry", "reason": "看看"},
                            dry_run=True, idempotency_key="dry-1")
    check("★★ dry-run 状态是等确认", preview["status"] == "waiting_confirmation",
          preview["status"])
    check("★★ dry-run 之后**没有**真的停服",
          mute_mod.is_muted("c-dry") is False)

    done = runner.submit("mute.add", {"chat_id": "c-dry", "reason": "确认过了"},
                         idempotency_key="real-1")
    check("★★ 确认后真执行，状态 succeeded", done["status"] == "succeeded",
          done["status"])
    check("★★ 真的停服了", mute_mod.is_muted("c-dry") is True)

    # ------------------------------------------------------------ 3
    section("3. ★★ 幂等：点两下只做一次")
    first = runner.submit("mute.remove", {"chat_id": "c-dry"}, idempotency_key="same-1")
    second = runner.submit("mute.remove", {"chat_id": "c-dry"}, idempotency_key="same-1")
    check("★★ 同一个幂等键返回同一个操作号",
          first["operation_id"] == second["operation_id"],
          f"{first['operation_id']} vs {second['operation_id']}")
    same_key_rows = [r for r in store.list_ops(limit=50) if r["idempotency_key"] == "same-1"]
    check("★★ 台账里只有一条（没执行两遍）", len(same_key_rows) == 1,
          str(len(same_key_rows)))

    conflict = False
    try:
        runner.submit("mute.remove", {"chat_id": "c-other"}, idempotency_key="same-1")
    except ValueError as exc:
        conflict = "内容不同" in str(exc)
    check("★★ 同键不同内容 → 报冲突（不覆盖、不新建）", conflict)

    # ------------------------------------------------------------ 3b
    section("3b. ★★ 预检和执行必须绑定（看的是 A，执行的就必须是 A）")
    preview = runner.submit("mute.add", {"chat_id": "c-bind", "reason": "绑定测试"},
                            dry_run=True, idempotency_key="bind-preview")
    check("★★ 预检返回 preview_hash", bool(preview.get("preview_hash")),
          str(preview.get("preview_hash")))
    check("★★ 预检返回 expires_at（过期必须重来）", bool(preview.get("expires_at")),
          str(preview.get("expires_at")))
    check("★★ 预检自己不会生效", mute_mod.is_muted("c-bind") is False)

    wrong = False
    try:
        runner.submit("mute.add", {"chat_id": "c-bind"},
                      confirm_of=preview["operation_id"], preview_hash="错的")
    except ValueError as exc:
        wrong = "对不上" in str(exc)
    check("★★ 指纹不对 → 拒绝执行", wrong)

    confirmed = runner.submit(
        "mute.add", {"chat_id": "c-bind", "reason": "绑定测试"},
        confirm_of=preview["operation_id"], preview_hash=preview["preview_hash"],
    )
    check("★★ 确认后执行的是**同一条**操作",
          confirmed["operation_id"] == preview["operation_id"],
          f"{confirmed['operation_id']} vs {preview['operation_id']}")
    check("★★ 确认后真的生效", mute_mod.is_muted("c-bind") is True)
    check("★★ 台账里记了确认时间", bool(confirmed.get("confirmed_at")),
          str(confirmed.get("confirmed_at")))

    twice = False
    try:
        runner.submit("mute.add", {"chat_id": "c-bind"},
                      confirm_of=preview["operation_id"],
                      preview_hash=preview["preview_hash"])
    except ValueError as exc:
        twice = "待确认" in str(exc)
    check("★★ 同一条预检不能确认两次", twice)

    # 预检之后目标状态变了 → 必须拒绝（这条防的是"预检后被人改过"）
    stale = runner.submit("mute.remove", {"chat_id": "c-stale"},
                          dry_run=True, idempotency_key="stale-preview")
    mute_mod.mute("c-stale", reason="预检之后被人停掉了")
    stale_rejected = False
    try:
        runner.submit("mute.remove", {"chat_id": "c-stale"},
                      confirm_of=stale["operation_id"],
                      preview_hash=stale["preview_hash"])
    except ValueError as exc:
        stale_rejected = "变了" in str(exc) or "过期" in str(exc)
    check("★★ 预检后目标状态变了 → 拒绝（要求重新预检）", stale_rejected)

    # ------------------------------------------------------------ 4
    section("4. ★★ 失败也要有账（谁/为什么/改了什么）")
    registry = UserRegistry()      # 默认路径 = DATA_DIR 的上一级/admin.db（现在在 tmp 里）
    registry.ensure("c2c:U1", alias="示例用户")
    check("★★ 测试用的登记库确实在临时目录（不是真实 data/）",
          str(registry.db_path).startswith(str(tmp)), str(registry.db_path))
    changed = runner.submit("user.persona", {"user": "U001", "value": "neutral"},
                            reason="这号是测试号", requested_by="tester")
    check("★★ 改人格成功", changed["status"] == "succeeded", changed["status"])
    check("★★ 记了谁做的、为什么",
          changed["requested_by"] == "tester" and changed["reason"] == "这号是测试号",
          f"{changed['requested_by']}/{changed['reason']}")
    check("★★ 记了改动前后", "persona" in (changed["before_json"] or "")
          and "neutral" in (changed["after_json"] or ""),
          f"{changed['before_json']} → {changed['after_json']}")

    bad = runner.submit("user.persona", {"user": "U999", "value": "neutral"})
    check("★★ 对象不存在 → 状态 failed 且带原因",
          bad["status"] == "failed" and "没有这个用户" in bad["error"],
          f"{bad['status']}/{bad['error']}")

    # ------------------------------------------------------------ 5
    section("5. ★★ 串行：两个线程同时提交，都要有结果、不许卡死")
    results: list[dict] = []
    errors: list[BaseException] = []

    def _worker(chat: str) -> None:
        try:
            results.append(runner.submit("mute.add", {"chat_id": chat}))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(f"c-par-{i}",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    check("★★ 两个并发提交都成功返回", len(results) == 2 and not errors,
          f"{len(results)}/{errors}")
    check("★★ 两个都执行了（不同会话互不影响）",
          all(r["status"] == "succeeded" for r in results),
          str([r["status"] for r in results]))
    check("★ 锁文件用完就删了（不会把下次挡住）", not lock_file.exists(),
          str(lock_file))

    # ------------------------------------------------------------ 6
    section("6. ★★ 崩溃对账：running 的不会自动重放")
    crash = store.create("mute.add", payload={"chat_id": "c-crash"})
    store.mark(crash["operation_id"], status=STATUS_RUNNING)
    result = runner.reconcile()
    after = store.get(crash["operation_id"])
    check("★★ 上次留下的 running 被标成 interrupted",
          after["status"] == STATUS_INTERRUPTED, after["status"])
    check("★★ 没有自动重放（那个会话仍然没被停）",
          mute_mod.is_muted("c-crash") is False)
    check("★ 对账计数对得上", result["interrupted"] >= 1, str(result))

    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("失败明细：")
        for name in _failures:
            print(f"  - {name}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    import os

    injection = os.environ.get("SCML_INJECT")
    if injection:
        _INJECTIONS[injection]()
    sys.exit(main())
