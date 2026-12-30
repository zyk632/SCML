"""端到端：自己假装是 NapCat，把整条链路跑一遍。

## 为什么要有这个

真机调试的成本很高：装 NapCat、登录小号、配端口、可能还被风控。
而"接线对不对"这件事，**不需要真 QQ 也能验**：

```
假 NapCat（本脚本）  ──WS 推一条消息──▶  OneBotPlatform  ──▶  MindAdapter
        ▲                                                        │
        └──────────────HTTP 收到回复 ◀───────────────────────────┘
```

**只验三件事**（这三件对了，剩下的是 NapCat 那边的事）：

1. **WS 收**：事件推过去，我们真的收到了
2. **HTTP 发**：我们发出去的 payload 是 OneBot 11 的格式（`action` / `params.user_id`）
3. **落库**：消息真的进了 `raw_message`，线也真的建了

**不调真 LLM**（用 `MockEmbedder` + `MockClient`），所以是**零成本、离线**的。

## 跑法

    python experiments/fake_napcat_e2e.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DATA = ROOT / "experiments" / "fake_napcat_data"
DATA.mkdir(parents=True, exist_ok=True)
os.environ["DATA_DIR"] = str(DATA)
os.environ["MESSAGE_MODEL_ENABLED"] = "1"

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

HTTP_PORT = 13300
WS_PORT = 13301

# 假 NapCat 收到的"我们要发的消息"
SENT: list[dict] = []
# 假 NapCat 要推给我们的事件
TO_PUSH: list[dict] = []


class FakeNapCatHTTP(BaseHTTPRequestHandler):
    """假装是 NapCat 的 HTTP API（`/send_private_msg` 之类）。"""

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            payload = {"_raw": body.decode("utf-8", "replace")}
        SENT.append(payload)
        response = {"status": "ok", "retcode": 0,
                    "data": {"message_id": 9000 + len(SENT)}}
        raw = json.dumps(response).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args) -> None:  # 别刷屏
        return


def start_http() -> HTTPServer:
    server = HTTPServer(("127.0.0.1", HTTP_PORT), FakeNapCatHTTP)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


async def ws_push(websocket) -> None:
    """连上来之后，把 TO_PUSH 里的事件逐条推过去。"""
    await asyncio.sleep(0.3)
    for event in TO_PUSH:
        await websocket.send(json.dumps(event))
        await asyncio.sleep(0.2)


def start_ws() -> None:
    import websockets

    async def on_connect(websocket) -> None:
        # 有新连接就把事件推过去，然后等它断开
        await ws_push(websocket)
        try:
            await websocket.wait_closed()
        except Exception:  # noqa: BLE001
            pass

    async def main() -> None:
        # ⚠️ 只起**一个**服务器。
        #    第一版起两个（都绑 WS_PORT）→ 第二个报 WinError 10048 端口占用。
        async with websockets.serve(on_connect, "127.0.0.1", WS_PORT):
            await asyncio.Future()

    def run() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(main())

    threading.Thread(target=run, daemon=True).start()


def main() -> int:
    from embedding import MockEmbedder
    from im_adapter import MindAdapter
    from llm import MockClient
    from memory.scml_mind import build_mind
    from platforms.onebot import OneBotPlatform

    print("=" * 70)
    print("假 NapCat 端到端：WS 收 / HTTP 发 / 落库")
    print("=" * 70)

    db = DATA / "e2e.db"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db) + suffix)
        if p.exists():
            p.unlink()

    # ---- 要推给我们的事件（模拟用户在 QQ 上发了一句） ----
    TO_PUSH.append({
        "post_type": "message", "message_type": "private",
        "user_id": 10001, "raw_message": "我在申请某公司的天才少年计划，材料写到一半了",
        "message_id": 555, "time": int(datetime.now(timezone.utc).timestamp()),
    })

    server = start_http()
    start_ws()
    print(f"  假 NapCat 已起：HTTP :{HTTP_PORT}  WS :{WS_PORT}")

    logs: list[str] = []
    mind = build_mind(str(db), llm_client=MockClient(), embedder=MockEmbedder())
    platform = OneBotPlatform(
        http_url=f"http://127.0.0.1:{HTTP_PORT}",
        ws_url=f"ws://127.0.0.1:{WS_PORT}",
        log=logs.append,
    )
    adapter = MindAdapter(mind, platform, log=logs.append)
    platform.start(adapter.handle_message)

    # 等链路跑完（WS 连上 → 推事件 → 处理 → HTTP 发）
    import time as _time

    deadline = _time.time() + 15
    while _time.time() < deadline and not SENT:
        _time.sleep(0.1)

    _time.sleep(1.0)      # 给落库留点时间
    platform.stop(drain=True)
    server.shutdown()

    print()
    print("=" * 70)
    print("结果")
    print("=" * 70)

    ok = True

    # ① WS 收到了吗（日志里应该有"已连接"）
    connected = any("WebSocket 已连接" in line for line in logs)
    detail = '日志里有已连接' if connected else str(logs[:2])
    print(f"  ① WS 连上了        : {'✅' if connected else '❌'}  {detail}")
    ok = ok and connected

    # ② HTTP 发出去了吗（假 NapCat 收到 payload）
    print(f"  ② HTTP 收到我们的请求: {'✅' if SENT else '❌'} 共 {len(SENT)} 条")
    ok = ok and bool(SENT)

    if SENT:
        payload = SENT[0]
        action_ok = payload.get("action") == "send_private_msg"
        user_ok = payload.get("params", {}).get("user_id") == 10001
        msg_ok = bool(payload.get("params", {}).get("message"))
        print(f"     action=send_private_msg : {'✅' if action_ok else '❌'}"
              f"（实际 {payload.get('action')}）")
        print(f"     params.user_id 是数字   : {'✅' if user_ok else '❌'}"
              f"（实际 {payload.get('params', {}).get('user_id')!r}）")
        print(f"     带回了回复文本          : {'✅' if msg_ok else '❌'}")
        print(f"     回复前 60 字：{str(payload.get('params', {}).get('message'))[:60]}")
        ok = ok and action_ok and user_ok and msg_ok

    # ③ 落库了吗
    store = adapter.messages
    counts = store.counts() if store else {}
    print(f"  ③ 落库              : {'✅' if counts.get('raw_message') else '❌'} "
          f"raw_message={counts.get('raw_message')} thread={counts.get('thread')}")
    ok = ok and bool(counts.get("raw_message"))

    if store:
        threads = store.list_threads("private:10001", with_states=True)
        print(f"     线数 = {len(threads)}，标题 = {[t['title'][:20] for t in threads]}")

    print()
    print(f"  {'✅ 端到端通了' if ok else '❌ 有环节没通'}")
    print()
    print("  ⚠️ 这证明的是**接线正确**，不证明 NapCat 那边配好了。")
    print("     真机那一步（装 NapCat、登录、开端口）还是得你来做。")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
