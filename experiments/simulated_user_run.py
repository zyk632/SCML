"""AI 扮演用户，跑一次"真实使用"的模拟（M2 验收后的第一次端到端压力观察）。

## 为什么做这个

M2 验收 5/5 全绿，但**全部是受控条件下过的**（`决策记录.md` §54.7）。
用户 2026-10-19 提议：**"写个脚本伪装用户发言，然后观察情况，用 AI 来跑验证"**。

这个脚本就是那个"伪装用户"：

```
用户 LLM  ──发言──▶  MindAdapter（**真实主路径**）  ──▶  观察指标
   ▲                        │
   └──── 看到回复 ◀──────────┘
```

**用户 LLM 看不到系统内部状态**（线、检索结果），只看得到助手的回复 ——
否则它就不像真人了。

## 能验证什么（以及**不能**验证什么）

| 能 | 不能 |
|---|---|
| **线会不会爆炸**（30 条消息 → 几条线） | 真实用户的说话习惯 |
| **clarify 率**（判不出归属的比例） | 长期使用后的数据规模 |
| **状态链会不会乱长** | 成本（模拟的 token 消耗和真人不同） |
| **有没有崩溃/异常** | — |

## 跑法

    python experiments/simulated_user_run.py --turns 8 --sessions 3

⚠️ **会花钱**（每轮 1 次用户扮演 + 1 次助手回答）。
⚠️ 数据写在 `experiments/sim_user_data/`，**不碰生产库**。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DATA = ROOT / "experiments" / "sim_user_data"
DATA.mkdir(parents=True, exist_ok=True)
os.environ["DATA_DIR"] = str(DATA)
os.environ.setdefault("MESSAGE_MODEL_ENABLED", "1")

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()


# ---------------------------------------------------------------- 用户人格
#
# ⚠️ 这个人格是**刻意"难搞"**的 —— 它专挑系统最容易出错的地方：
#    · 突然跳话题（考验"连续性 vs 新话题"）
#    · 用"那个""上次说的"（考验指代与澄清）
#    · 一次说两件事（考验多意图）
#    · 闲聊 + 正事混着（考验选择性巩固）
USER_PERSONA = """你在扮演一个真实的大学生用户，正在用聊天软件跟一个 AI 助手聊天。

你的生活背景：
- 大三，在准备考试（目标某学校计算机），弱项是某门课
- 同时在申请某公司的"天才少年计划"（一个机器人公司的项目）
- 住宿舍，室友打游戏到半夜，经常睡不好
- 会为吃饭、天气、快递、游戏之类的小事吐槽

你的说话习惯（**很重要，必须照做**）：
1. **不要一次把话说完**。想到什么说什么，一句话就发出去。
2. **偶尔突然跳话题**。比如正在聊考试，突然说"对了，今天食堂的菜好难吃"。
3. **用日常的指代**。比如"那个计划"、"上次说的那个"、"我跟你讲的那个"。
4. **一次可能说两件事**。比如"某门课还是不会 你说我是不是该报个班"。
5. **用网络用语**。偶尔说"完犊子""绷不住了""属实有点抽象"。
6. **不要每次都问问题**。有时候只是分享、吐槽、自言自语。

**不要**：不要说"作为一个用户"这种话，不要解释你在做什么，不要一次说一大段。
就像真人发微信那样，一句一句来。"""


def make_user_llm(client, history: list[dict], session_index: int):
    """让用户 LLM 说下一句。**它只能看到对话历史**（看不到系统内部状态）。"""
    # 只给最近 6 轮（真人也不会逐字记得全部）
    recent = history[-12:]
    transcript = "\n".join(
        f"{'你' if m['role'] == 'user' else '助手'}：{m['content']}" for m in recent
    )
    prompt = (
        f"{USER_PERSONA}\n\n"
        f"现在是第 {session_index} 次会话。以下是最近的对话：\n"
        f"{transcript or '（还没有对话，你先开口）'}\n\n"
        f"现在你说下一句（**只输出这句话本身**，不要加任何前缀或解释）："
    )
    return client.chat([{"role": "user", "content": prompt}]).content.strip()


class FakePlatform:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send_text(self, chat_id: str, text: str, reply_to: str = "") -> str:
        self.sent.append(text)
        return f"out-{len(self.sent)}"

    def update_card(self, chat_id: str, card: dict, reply_to: str = "") -> str:
        return ""


class FakeIncoming:
    is_card_action = False

    def __init__(self, text: str, chat_id: str, message_id: str) -> None:
        self.text = text
        self.chat_id = chat_id
        self.message_id = message_id


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--turns", type=int, default=8, help="每次会话几轮")
    parser.add_argument("--sessions", type=int, default=3, help="几次会话")
    parser.add_argument("--chat", default="sim-user", help="chat_id")
    args = parser.parse_args()

    import config
    from embedding import get_embedder
    from im_adapter import MindAdapter
    from llm import get_client
    from memory.scml_mind import build_mind

    print("=" * 78)
    print("AI 扮演用户：真实主路径的端到端观察")
    print("=" * 78)
    print(f"计划：{args.sessions} 次会话 × {args.turns} 轮 = {args.sessions * args.turns} 条发言")
    print(f"模型：{config.LLM_BACKEND} / {config.LLM_MODEL}")
    print(f"消息模型：MESSAGE_MODEL_ENABLED={config.MESSAGE_MODEL_ENABLED}")
    print(f"数据目录：{DATA}")
    print()

    db = DATA / "sim.db"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db) + suffix)
        if p.exists():
            p.unlink()

    client = get_client()
    mind = build_mind(str(db), llm_client=client, embedder=get_embedder())
    platform = FakePlatform()
    thread_logs: list[str] = []

    # ★★ 消息模型必须**显式**指向这次实验的库。
    #
    # ⚠️ 不传的话 `MindAdapter` 会调 `build_message_store()` 建在
    #    `config.DATA_DIR` 的**默认路径**上 —— 于是：
    #      · 上一轮实验的数据还在 → 第一条消息就判成 `reuse`（本来该是 new）
    #      · 整个观察结果被污染
    #    这是**测试隔离**的经典坑，和"生产库不能被测试碰到"是同一条纪律。
    from memory.message_model import build_message_store

    message_store = build_message_store(str(db))
    adapter = MindAdapter(mind, platform, log=thread_logs.append,
                          message_store=message_store)
    store = adapter.messages
    print(f"消息模型已接：{'是' if store is not None else '否'}")
    print()

    history: list[dict] = []
    turn_rows: list[dict] = []
    seq = 0
    started = datetime.now(timezone.utc)

    for session_index in range(1, args.sessions + 1):
        print("-" * 78)
        print(f"【第 {session_index} 次会话】")
        # 模拟"隔了一天"：每次会话换 session_id（`/new` 的效果）
        if session_index > 1:
            mind.on_session_end(session_id=f"sim-{session_index - 1}")
            adapter.sessions.reset(args.chat)
        for turn in range(args.turns):
            user_text = make_user_llm(client, history, session_index)
            if not user_text:
                user_text = "嗯……我再想想。"
            seq += 1
            # 用主路径（`MindAdapter.handle_message`），不是直接调 mind.answer
            #
            # ⚠️ `handle_message` 返回的是**平台消息 id**（`send_text` 的返回值），
            #    不是回复内容 —— 第一版直接把它当回复，结果打印出 "out-1"。
            #    真正的内容在 `platform.sent` 里。
            before = len(platform.sent)
            log_mark = len(thread_logs)
            adapter.handle_message(FakeIncoming(user_text, args.chat, f"sim-{seq}"))
            reply = platform.sent[-1] if len(platform.sent) > before else ""
            # 从 `[thread]` 日志里认出这一条的归属结局
            action = "?"
            for line in thread_logs[log_mark:]:
                if "新开一条线" in line:
                    action = "new"
                elif "归到已有线" in line:
                    action = "reuse"
                elif "判不出归属" in line:
                    action = "clarify"
                elif "消息模型出错" in line:
                    action = "error"
            history.append({"role": "user", "content": user_text})
            history.append({"role": "assistant", "content": reply or ""})
            turn_rows.append({"session": session_index, "turn": turn + 1,
                              "action": action,
                              "user": user_text, "reply": (reply or "")[:80]})
            print(f"  用户[{action}]：{user_text[:60]}")
            print(f"  助手：{(reply or '（无回复）').replace(chr(10), ' ')[:70]}")
            print()

    # ------------------------------------------------------------ 观察
    print("=" * 78)
    print("观察结果")
    print("=" * 78)
    if store is None:
        print("  ⚠️ 消息模型没接上，后面的指标都没意义")
        return 1

    threads = store.list_threads(args.chat, with_states=True)
    rows = store.query_all_messages(args.chat) if hasattr(store, "query_all_messages") else []
    counts = store.counts()
    print(f"  消息数（raw_message）: {counts['raw_message']}")
    print(f"  线数（thread）    : {counts['thread']}")
    ratio = counts["thread"] / max(1, counts["raw_message"])
    print(f"  线/消息比         : {ratio:.2f}"
          f"（**健康的话应该 << 1.0**；接近 1 就是每条消息开一条线）")
    print()

    from collections import Counter

    dist = Counter(r.get("action", "?") for r in turn_rows)
    print(f"  归属分布: {dict(dist)}")
    clarify_rate = dist.get("clarify", 0) / max(1, len(turn_rows))
    print(f"  澄清率: {clarify_rate:.0%}"
          f"（**越高越说明判不准，用户会被频繁打断**）")
    print()

    print(f"  {'线标题':<22}{'状态链长':>6}  状态链")
    print("  " + "-" * 70)
    for thread in threads:
        states = thread.get("states") or []
        chain = " → ".join(str(s)[:10] for s in states[:6])
        print(f"  {str(thread.get('title') or '')[:20]:<22}{len(states):>6}  {chain}")

    print()
    print("  完整对话（供人工看）:")
    for row in turn_rows:
        print(f"    [S{row['session']}T{row['turn']}] 用户：{row['user'][:50]}")
        print(f"              助手：{row['reply'][:50]}")

    # 落盘（供回放/复查）
    out = DATA / "sim_trace.json"
    out.write_text(json.dumps({
        "started_at": started.isoformat(),
        "sessions": args.sessions, "turns": args.turns,
        "counts": counts,
        "threads": [
            {"title": t.get("title"), "states": t.get("states")}
            for t in threads
        ],
        "turns": turn_rows,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print()
    print(f"  完整轨迹已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
