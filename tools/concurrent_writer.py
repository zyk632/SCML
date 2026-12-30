"""并发写库的子进程入口（供 verify_batch1.py 的多进程并发测试调用）。

单独一个文件而不是 `python -c` 里塞代码，原因：
    `-c` 里的多层引号在 Windows 上极易出错，而且出错时报的是"子进程失败"，
    看不到真正原因。放成文件后可以直接手跑复现：
        python tools/concurrent_writer.py <db_path> <worker_id> <count>
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

from store.log_store import LogStore  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) < 4:
        print("用法：concurrent_writer.py <db_path> <worker_id> <count>")
        return 2

    db_path, worker_id, count = argv[1], argv[2], int(argv[3])
    store = LogStore(db_path)

    written = 0
    read_back = 0
    for i in range(count):
        try:
            store.add({
                "content": f"worker-{worker_id} 的第 {i} 条",
                "type": "user_msg",
                "session_id": f"w{worker_id}",
                "importance": 0.5,
            })
            written += 1
        except Exception as exc:  # noqa: BLE001
            print(f"WORKER {worker_id} 写第 {i} 条失败：{type(exc).__name__}: {exc}")
            print(f"WORKER {worker_id} written={written}")
            return 1
        # 交替读，制造读写竞争（只写不读的话测不出"多读一写"这个 WAL 的核心收益）
        try:
            read_back = len(store.query_recent(5))
        except Exception as exc:  # noqa: BLE001
            print(f"WORKER {worker_id} 读失败：{type(exc).__name__}: {exc}")
            return 1

    print(f"WORKER {worker_id} written={written} last_read={read_back}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
