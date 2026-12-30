"""用户画像验收（2026-10-27）。

## 这一批防什么

画像会直接进 system prompt，所以它的每一条约束都必须被钉住：

1. **继承按特异性**（thread > user > global），**不许按时间** ——
   否则改一次全局就把个人设置冲掉；
2. **人工改过的不许被自动总结覆盖**（`locked`）—— 这是"继承封装"的底线；
3. **空值 = 显式清空**（切断继承），不是"没设置"；
4. **预算**：超了先丢"当前关注"，最后才动"身份"（称呼丢了立刻露馅）；
5. **位置**：画像块在人格之后、记忆数据之前；没有画像时整块不出现。

## 跑法

    python verify_profile.py
"""

from __future__ import annotations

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
    "profile_ignore_specificity": lambda: _inject_ignore_specificity(),
    "profile_no_budget": lambda: _inject_no_budget(),
}


def _inject_ignore_specificity() -> None:
    """继承按时间/覆盖顺序乱来（user 被 global 压掉）。"""
    from store.profile_store import ProfileStore

    original = ProfileStore.effective

    def patched(self, user, thread_id=""):
        merged = original(self, user, thread_id)
        # 把 global 的最后一条重新盖回去（模拟"顺序搞反"）
        for row in self.list_rows(scope="global", owner=""):
            merged[(str(row["section"]), str(row["key"]))] = row
        return merged

    ProfileStore.effective = patched


def _inject_no_budget() -> None:
    """不设预算 → 画像无上限地塞进 prompt。"""
    from store import profile_store as ps

    original = ps._shorten
    ps._shorten = lambda text, limit: " ".join(str(text).split())

    real_render = ps.ProfileStore.render

    def patched(self, user, thread_id="", *, max_chars=10 ** 9, item_chars=10 ** 9):
        return real_render(self, user, thread_id, max_chars=10 ** 9, item_chars=10 ** 9)

    ps.ProfileStore.render = patched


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
    from store.profile_store import (
        DEFAULT_MAX_CHARS,
        ProfileStore,
        user_owner,
    )

    tmp = Path(tempfile.mkdtemp(prefix="scml_profile_"))
    store = ProfileStore(tmp / "admin.db")

    # ------------------------------------------------------------ 1
    section("1. 基本读写与 owner 归一")
    store.set(scope="global", owner="", section="identity", key="tone",
              value="跟熟人聊天 别客套")
    store.set(scope="user", owner="U001", section="identity", key="nickname",
              value="叫示例用户 别叫老板")
    check("★★ 写进去能读回", store.get_row("user", "U001", "identity", "nickname")
          is not None)
    check("★★ U003 / 3 / U3 归一成同一个 owner",
          user_owner("U3") == user_owner("3") == "U003",
          f"{user_owner('U3')} / {user_owner('3')}")
    bad_section = False
    try:
        store.set(scope="user", owner="U001", section="乱写", key="x", value="y")
    except ValueError:
        bad_section = True
    check("★ section 只能是三段之一", bad_section)

    # ------------------------------------------------------------ 2
    section("2. ★★ 继承：按特异性取胜，不按时间")
    store.set(scope="user", owner="U001", section="identity", key="tone",
              value="熟人语气", source="human")
    merged = store.effective("U001")
    check("★★ user 覆盖 global",
          merged[("identity", "tone")]["value"] == "熟人语气",
          str(merged.get(("identity", "tone"))))
    store.set(scope="thread", owner="t-1", section="identity", key="tone",
              value="这条线用工作口气")
    merged_thread = store.effective("U001", "t-1")
    check("★★ thread 覆盖 user",
          merged_thread[("identity", "tone")]["value"] == "这条线用工作口气")
    check("★★ 不传 thread_id 时 thread 层不生效",
          merged[("identity", "tone")]["value"] == "熟人语气")
    # global 后来更新（时间更晚），也不许压过 user
    store.set(scope="global", owner="", section="identity", key="tone",
              value="全局后改的版本")
    check("★★ 全局后改也压不过 user（只认特异性，不认时间）",
          store.effective("U001")[("identity", "tone")]["value"] == "熟人语气",
          str(store.effective("U001")[("identity", "tone")]))

    # ------------------------------------------------------------ 3
    section("3. ★★ 空值 = 显式清空（切断继承）")
    store.set(scope="user", owner="U001", section="identity", key="tone", value="")
    merged2 = store.effective("U001")
    check("★★ 清空后这个 key 完全消失（不再回落到 global）",
          ("identity", "tone") not in merged2, str(sorted(merged2)))

    # ------------------------------------------------------------ 4
    section("4. ★★ 人工锁定：自动来源不许覆盖")
    blocked = False
    try:
        store.set(scope="user", owner="U001", section="identity", key="nickname",
                  value="叫他老王", source="auto")
    except PermissionError:
        blocked = True
    check("★★ auto 改不动 locked 的行", blocked)
    check("★★ 值没被改掉",
          store.get_row("user", "U001", "identity", "nickname")["value"] == "叫示例用户 别叫老板")
    store.set(scope="user", owner="U001", section="preference", key="punct",
              value="少用句号", source="auto")
    check("★ auto 可以新增（没被人锁定过）",
          store.get_row("user", "U001", "preference", "punct") is not None)

    # ------------------------------------------------------------ 5
    section("5. ★★ 预算：先丢当前关注，最后才动身份")
    big = ProfileStore(tmp / "big.db")
    big.set(scope="user", owner="U001", section="identity", key="nickname",
            value="叫示例用户", source="human")
    for index in range(12):
        big.set(scope="user", owner="U001", section="context", key=f"now{index}",
                value="最近在忙第 %d 件事，这件事说起来还挺长的要占不少字" % index,
                source="human")
    for index in range(6):
        big.set(scope="user", owner="U001", section="preference", key=f"pref{index}",
                value="偏好第 %d 条，也有一点长度" % index, source="human")
    block = big.render("U001")
    check("★★ 渲染结果不超过预算", len(block) <= DEFAULT_MAX_CHARS,
          f"{len(block)} 字")
    check("★★ 身份段保住了（称呼不能丢）", "叫示例用户" in block, block[-80:])
    check("★★ 当前关注被优先丢掉（不可能 12 条都在）",
          block.count("最近在忙") < 12, f"剩 {block.count('最近在忙')} 条")
    long_item = ProfileStore(tmp / "long.db")
    long_item.set(scope="user", owner="U001", section="context", key="k",
                  value="很长" * 100, source="human")
    single = long_item.render("U001")
    body = [line for line in single.splitlines() if line.startswith("- ")]
    check("★ 单条超长会被截断（≤40 字 + 省略号）",
          body and len(body[0]) <= 42, body[0] if body else "(空)")

    # ------------------------------------------------------------ 6
    section("6. ★★ 注入：位置在人格之后、记忆之前；空画像不留标题")
    from agent.prompts import build_respond_system
    from personas import load_persona

    with_profile = build_respond_system([], persona="neutral",
                                        profile_section=block)
    pos_persona = with_profile.find(load_persona("neutral")[:20])
    pos_profile = with_profile.find("关于跟你聊天的这个人")
    pos_memory = with_profile.find("目前没有检索到相关")
    check("★★ 画像出现在 system prompt 里", pos_profile > 0, str(pos_profile))
    check("★★ 位置：人格之后、记忆数据之前",
          0 <= pos_persona < pos_profile < pos_memory,
          f"{pos_persona}/{pos_profile}/{pos_memory}")
    without = build_respond_system([], persona="neutral", profile_section="")
    check("★★ 没有画像时不留空标题",
          "关于跟你聊天的这个人" not in without, without[-120:])
    empty_render = ProfileStore(tmp / "empty.db").render("U001")
    check("★ 空库渲染出空串（整块不出现）", empty_render == "", repr(empty_render))

    # ------------------------------------------------------------ 7
    section("7. ★★ 走到回答节点：state 里的画像必须被用上")
    from agent.graph import Nodes

    class _Resp:
        content = "好"
        backend = "fake"
        prompt_tokens = 1
        completion_tokens = 1
        total_tokens = 2
        cache_hit_tokens = 0
        cache_miss_tokens = 0
        cache_hit_rate = 0.0
        truncated_by_reasoning = False

    class _Llm:
        def __init__(self):
            self.calls = []

        def chat(self, messages, **kwargs):
            self.calls.append(messages)
            return _Resp()

    llm = _Llm()
    Nodes(memory_stream=None, retriever=None, llm_client=llm).respond({
        "session_id": "s1", "user_text": "在吗", "messages": [],
        "retrieved": [], "metrics": {}, "persona": "neutral",
        "extra_prompt": "", "profile_section": "## 关于这个人\n- 叫示例用户",
    })
    system = "\n".join(m["content"] for m in llm.calls[0] if m["role"] == "system")
    check("★★ 节点真的把画像拼进了 system prompt", "叫示例用户" in system, system[:80])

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
