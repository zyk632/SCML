"""LLM Key 管理验收（2026-10-28）。

## 这一批防什么

页面能新增/切换/删除 Key，但 Key 的真值源是 `store/key_store.py`，
LLM 客户端从 `llm.py` 取 Key。三条最要命：

1. **切了不生效**：页面切换了，`DeepSeekClient` 还用旧 `.env` 的 Key；
2. **明文回显**：接口把完整 `sk-...` 返回给前端；
3. **删激活 Key 后全空**：删掉当前唯一激活 Key，没有自动兜底。

## 跑法

    python verify_keys.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []
RESULT_MARKER = "SCML-VERIFY"


_INJECTIONS = {
    "key_switch_ignored": lambda: _inject_switch_ignored(),
    "key_masks_plaintext": lambda: _inject_masks_plaintext(),
}


def _inject_switch_ignored() -> None:
    """页面切了 Key，但 LLM 客户端还用 .env —— 典型的"页面能切、后端没接上"。"""
    import store.key_store as key_store

    key_store.current_key = lambda: "sk-env-only"  # type: ignore[assignment]


def _inject_masks_plaintext() -> None:
    """接口把明文 Key 返回给前端（应该只给掩码）。"""
    from store.key_store import KeyStore

    original = KeyStore._view

    def patched(self, row):
        view = original(self, row)
        view["masked"] = str(row["api_key"])
        return view

    KeyStore._view = patched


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
    import config

    if not getattr(config, "LLM_API_KEY", ""):
        # 公开仓库里没有 .env（当然也不该有真实 key）。本测试要验证“没登记 Key 时
        # 回退到 env 的 LLM_API_KEY”，所以给一个假值，行为与本地配置过 key 时一致。
        config.LLM_API_KEY = "sk-test-env-fallback"

    tmp = Path(tempfile.mkdtemp(prefix="scml_keys_"))
    config.DATA_DIR = tmp / "data"
    (tmp / "data").mkdir(parents=True, exist_ok=True)
    os.environ.pop("SCML_API_TOKEN", None)

    from fastapi.testclient import TestClient

    from api.app import create_app
    from llm import DeepSeekClient
    from store.key_store import KeyStore

    client = TestClient(create_app())

    # ------------------------------------------------------------ 1
    section("1. ★★ 接口与掩码：只返回掩码，不回显明文")
    keys = client.get("/api/v1/keys").json()
    check("★ 没登记时列表为空", keys == [], str(keys)[:80])
    current = client.get("/api/v1/keys/current").json()
    check("★ 当前来源退回 env", current["source"] == "env", str(current))

    add = client.post("/api/v1/ops", json={
        "type": "llm.key.add", "dry_run": True, "idempotency_key": "k-preview",
        "payload": {"label": "主用", "key": "sk-test-123456789", "provider": "deepseek"},
    })
    check("★ 预检返回等确认", add.json()["status"] == "waiting_confirmation", str(add.json())[:80])
    check("★ 预检不落库", len(client.get("/api/v1/keys").json()) == 0, str(client.get("/api/v1/keys").json()))

    real = client.post("/api/v1/ops", json={
        "type": "llm.key.add", "dry_run": False, "idempotency_key": "k-real",
        "payload": {"label": "主用", "key": "sk-test-123456789", "provider": "deepseek"},
    })
    check("★ 新增成功", real.json()["status"] == "succeeded", str(real.json())[:80])
    rows = client.get("/api/v1/keys").json()
    check("★ 列表有一条", len(rows) == 1, str(rows)[:80])
    check("★ 接口只返回掩码，没有明文",
          rows[0]["masked"] == "sk-…6789" and "sk-test-123456789" not in str(rows[0]),
          str(rows[0]))
    check("★ 第一个 Key 自动激活", rows[0]["active"] is True, str(rows[0]))

    # ------------------------------------------------------------ 2
    section("2. ★★ 切换后 LLM 客户端立刻用新 Key")
    client.post("/api/v1/ops", json={
        "type": "llm.key.add", "dry_run": False, "idempotency_key": "k-backup",
        "payload": {"label": "备用", "key": "sk-backup-abcdef", "provider": "deepseek"},
    })
    rows = client.get("/api/v1/keys").json()
    backup_id = next(item["key_id"] for item in rows if item["label"] == "备用")
    main_id = next(item["key_id"] for item in rows if item["label"] == "主用")

    switched = client.post("/api/v1/ops", json={
        "type": "llm.key.switch", "dry_run": False, "idempotency_key": "k-switch",
        "payload": {"key_id": backup_id},
    })
    check("★ 切换成功", switched.json()["status"] == "succeeded", str(switched.json())[:80])
    current = client.get("/api/v1/keys/current").json()
    check("★ 当前来源是 key_store", current["source"] == "key_store", str(current))
    check("★ 当前是备用 Key", current["label"] == "备用", str(current))

    deep = DeepSeekClient()
    check("★★ DeepSeekClient 用的是切换后的 Key",
          deep.api_key == "sk-backup-abcdef", deep.api_key[:6] + "…")

    # ------------------------------------------------------------ 3
    section("3. ★★ 删除激活 Key 时自动兜底")
    remove = client.post("/api/v1/ops", json={
        "type": "llm.key.remove", "dry_run": False, "idempotency_key": "k-remove-backup",
        "payload": {"key_id": backup_id},
    })
    check("★ 删除成功", remove.json()["status"] == "succeeded", str(remove.json())[:80])
    rows = client.get("/api/v1/keys").json()
    check("★ 删后剩一条", len(rows) == 1, str(rows)[:80])
    check("★ 删激活 Key 后自动激活主用", rows[0]["label"] == "主用" and rows[0]["active"] is True,
          str(rows[0]))

    # ------------------------------------------------------------ 4
    section("4. ★★ 切回主用后 LLM 用主用 Key")
    client.post("/api/v1/ops", json={
        "type": "llm.key.switch", "dry_run": False, "idempotency_key": "k-switch-back",
        "payload": {"key_id": main_id},
    })
    deep2 = DeepSeekClient()
    check("★★ 切回后用的是主用 Key", deep2.api_key == "sk-test-123456789", deep2.api_key[:6] + "…")

    # ------------------------------------------------------------ 5
    section("5. ★★ 没有激活 Key 时退回 .env")
    KeyStore().remove(main_id)
    deep3 = DeepSeekClient()
    check("★ 全删后退回 .env 的 LLM_API_KEY",
          deep3.api_key == str(getattr(config, "LLM_API_KEY", "") or ""), deep3.api_key[:6] + "…")

    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("失败明细：")
        for name in _failures:
            print(f"  - {name}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    injection = os.environ.get("SCML_INJECT")
    if injection:
        _INJECTIONS[injection]()
    sys.exit(main())
