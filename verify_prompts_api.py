"""提示词页的接口验收（2026-10-28）。

## 这一批防什么

提示词页有"概览 → 弹层 → 新建"三层，最容易坏在**接缝**上：

1. 概览的数字和弹层的列表**对不上**（主页说 9 条，弹层只有 6 条）；
2. "给这个用户加"实际写到了全局（**影响所有人**，这是最危险的）；
3. 内置规则被物理删掉（下次 seed 又回来，人以为删不掉）；
4. 旧 scope 名字（shared/private）残留在接口里，页面拿到不认识的词；
5. 建议库/人格接口挂了，页面"一键添加"变摆设。

## 跑法

    python verify_prompts_api.py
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
    "rule_scope_ignored": lambda: _inject_scope_ignored(),
    "rule_hard_delete": lambda: _inject_hard_delete(),
}


def _inject_scope_ignored() -> None:
    """新建规则时忽略作用范围，一律写全局（"只给这个用户加"变成影响所有人）。"""
    from store import log_store

    original = log_store.LogStore.put_standing_rule

    def patched(self, key, value, *, scope="user", **kwargs):
        return original(self, key, value, scope="global", **kwargs)

    log_store.LogStore.put_standing_rule = patched


def _inject_hard_delete() -> None:
    """"停用"变成物理删除（内置规则下次 seed 又回来，人会以为删不掉）。"""
    from store.log_store import LogStore

    def patched(self, key, scope="user", owner_id=""):
        with self._cursor() as conn:  # noqa: SLF001
            cur = conn.execute(
                "DELETE FROM standing_rule WHERE scope = ? AND owner_id = ? AND key = ?",
                (self._norm_scope(scope), str(owner_id or ""), key),
            )
            return cur.rowcount > 0

    LogStore.deactivate_standing_rule = patched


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

    tmp = Path(tempfile.mkdtemp(prefix="scml_prompts_"))
    config.DATA_DIR = tmp / "data"
    (tmp / "data").mkdir(parents=True, exist_ok=True)
    os.environ.pop("SCML_API_TOKEN", None)

    from fastapi.testclient import TestClient

    from api.app import create_app
    from store.log_store import LogStore
    from store.paths import tenant_db
    from store.user_registry import UserRegistry

    from service.tenants import tenant_name

    registry = UserRegistry()
    row = registry.ensure("c2c:page", alias="示例用户")
    owner = f"U{int(row['user_no']):03d}"
    # ⚠️ 每个用户一个租户库（不是共享一个库）：规则必须写进**这个 chat 的**库，
    #    否则概览读的是他的库、测试写的是 default 库，两边对不上（第一次就踩了）。
    tenant = tenant_name("c2c:page")
    store = LogStore(tenant_db(tenant))
    store.put_standing_rule("test.global", "默认规则 A", scope="global", priority=80)
    store.put_standing_rule("test.user", "用户规则 B", scope="user", priority=85)

    client = TestClient(create_app())

    # ------------------------------------------------------------ 1
    section("1. ★★ 概览：每个用户一行数字，和弹层对得上")
    overview = client.get("/api/v1/prompts/overview").json()
    check("★★ 概览里有这个用户", len(overview["users"]) == 1,
          str(overview["users"]))
    card = overview["users"][0]
    check("★★ 卡片带 owner / tenant / 规则计数",
          card["owner"] == owner and card["tenant"] == tenant
          and card["rule_total"] == 2,
          str(card))
    check("★★ 默认/用户 分开计数",
          card["rule_default"] == 1 and card["rule_user"] == 1, str(card))

    page = client.get(f"/api/v1/rules?user={owner}&tenant={tenant}").json()
    check("★★ 弹层条数 == 概览条数（接缝对得上）",
          len(page["items"]) == card["rule_total"],
          f"{len(page['items'])} vs {card['rule_total']}")
    scopes = {item["scope"] for item in page["items"]}
    check("★★ 接口只返回新名字 global/user",
          scopes <= {"global", "user", "thread"}, str(scopes))

    # ------------------------------------------------------------ 2
    section("2. ★★ 给这个用户加，不影响别人")
    payload = {
        "type": "rule.add", "dry_run": False,
        "payload": {"scope": "user", "user": owner, "tenant": tenant,
                    "value": "别叫我老板", "priority": 85},
        "idempotency_key": "rule-add-test-1",
    }
    result = client.post("/api/v1/ops", json=payload).json()
    check("★★ 新建成功", result["status"] == "succeeded", str(result)[:120])
    after_user = client.get(f"/api/v1/rules?user={owner}&tenant={tenant}&scope=user").json()
    check("★★ 这条到了 user 层",
          any("别叫我老板" in item["value"] for item in after_user["items"]),
          str(after_user["items"])[:120])
    after_global = client.get(f"/api/v1/rules?user={owner}&tenant={tenant}&scope=global").json()
    check("★★ 全局层没有被污染",
          not any("别叫我老板" in item["value"] for item in after_global["items"]),
          str(after_global["items"])[:120])

    # ------------------------------------------------------------ 3
    section("3. ★★ 停用是软删（内置规则不能物理删）")
    disable = client.post("/api/v1/ops", json={
        "type": "rule.disable", "payload": {"key": "test.user", "scope": "user",
                                            "user": owner, "tenant": tenant},
        "idempotency_key": "rule-disable-1",
    }).json()
    check("★★ 停用成功", disable["status"] == "succeeded", str(disable)[:100])
    active = client.get(f"/api/v1/rules?user={owner}&tenant={tenant}&scope=user").json()
    check("★★ 停用之后不再出现在生效列表",
          not any("用户规则 B" in item["value"] for item in active["items"]),
          str(active["items"])[:100])
    rows = store.list_all_standing_rules(include_inactive=True)
    check("★★ 行还在（软删，不是物理删）",
          any(r["key"] == "test.user" for r in rows), str([r["key"] for r in rows]))
    restore = client.post("/api/v1/ops", json={
        "type": "rule.restore", "payload": {"key": "test.user", "scope": "user",
                                             "user": owner, "tenant": tenant},
        "idempotency_key": "rule-restore-1",
    }).json()
    check("★★ 恢复成功", restore["status"] == "succeeded", str(restore)[:100])
    back = client.get(f"/api/v1/rules?user={owner}&tenant={tenant}&scope=user").json()
    check("★★ 恢复后又能看到", any("用户规则 B" in item["value"] for item in back["items"]))

    # ------------------------------------------------------------ 4
    section("4. ★★ 建议库与人格（一键添加的前提）")
    presets = client.get("/api/v1/prompt-presets").json()
    check("★★ 建议库有内容", len(presets) >= 10, str(len(presets)))
    check("★★ 每条都带类别与文案",
          all(item.get("label") and item.get("value") and item.get("category_label")
              for item in presets),
          str(presets[:1])[:100])
    personas = client.get("/api/v1/personas").json()
    check("★★ 人格列表不是空的", len(personas) >= 1,
          str([item.get("name") for item in personas]))

    # ------------------------------------------------------------ 5
    section("5. ★★ 搜索与过滤（弹层要能搜）")
    hit = client.get(f"/api/v1/rules?user={owner}&tenant={tenant}&q=老板").json()
    check("★★ 按内容搜索命中", any("老板" in item["value"] for item in hit["items"]),
          str(hit["items"])[:100])
    miss = client.get(f"/api/v1/rules?user={owner}&tenant={tenant}&q=不存在的词xyz").json()
    check("★★ 搜不到就是空", miss["items"] == [], str(miss["items"])[:80])
    only_global = client.get(f"/api/v1/rules?user={owner}&tenant={tenant}&scope=global").json()
    check("★★ scope 过滤只回 global",
          all(item["scope"] == "global" for item in only_global["items"]),
          str([item["scope"] for item in only_global["items"]]))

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
