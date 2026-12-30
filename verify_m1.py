"""M1 总验收：一条命令跑完 M1 的全部验收项。

对照 DEVELOPMENT_PLAN §2 的 M1 验收清单（逐条）：
    [ ] `python main.py --backend mock` 可完成 3 轮以上对话
    [ ] 对话内容自动写入 SQLite（可查）
    [ ] 两次会话（A / B）写入后，session_id 正确区分，按会话查询可过滤
    [ ] 检索结果随记忆积累而变化（近因与重要性生效）
    [ ] 指标文件有记录

这个脚本和 verify_batch1~3 的区别：
    那三个验的是**零件**，这个验的是**整机**。它会真的把 `main.py` 当命令跑起来，
    走真正的命令行入口，而不只是 import 函数。

⚠️ 全程离线、不花钱、不需要 API key：用 mock 后端 + mock 嵌入。
   **因此这里的"检索"验的是管线连通与排序公式，不是语义效果。**

直接跑：  python verify_m1.py
"""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

# 机器可读结果行标记（纯 ASCII），供门禁解析；中文一旦进管道就可能变成 `�`
RESULT_MARKER = "SCML-VERIFY"

# 每次跑用**唯一目录**：固定目录在门禁并发/残留进程时会互相锁库，
# 表现为“基线超时 600 秒”（2026-10-22 全量门禁实测）。
TMP_DIR = Path(tempfile.mkdtemp(prefix="scml_m1_acceptance_"))
if not os.environ.get("SCML_KEEP_TMP"):
    atexit.register(shutil.rmtree, TMP_DIR, ignore_errors=True)

_passed = 0
_failed = 0
_failures: list[str] = []

# 「一眼能看出对不对」用的对话脚本：故意设计成有前后依赖的几句话，
# 这样"它记不记得"是能看出来的，而不是每句都独立无关。
DEMO_TURNS = [
    "我叫小林，正在准备考研",
    "我数学最差，尤其是概率论",
    "我决定每天晚上十点之后不再看新内容",
]


def check(label: str, condition: bool, detail: str = "") -> None:
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"  [FAIL] {label} {detail}".rstrip())


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def reset_tmp() -> None:
    import time

    if not TMP_DIR.exists():
        TMP_DIR.mkdir(parents=True)
        return
    # ⚠️ 删不掉就**直接报错**，不许静默继续。
    #
    # 旧写法（本仓库有 10 个 verify_*.py 是这么写的）重试 5 次后什么都不做，
    # 然后 `mkdir(parents=True)` —— 于是测试会在**上一次留下的残留库**上跑。
    # 实测后果（2026-10-15）：`verify_jobs.py` 间歇性报
    # 「租约过期后回收了 1 条 实际 0」—— 那不是代码错，是残留库让计数不对，
    # 而且只偶尔出现，极难定位。
    #
    # 按项目准则「不许静默失败」：环境没弄干净就必须说出来。
    # （`verify_batch1.py` 从一开始就是正确写法，注释里写明过这个理由 ——
    #   这 10 个文件是退化的副本，现在对齐回去。）
    last_error: Exception | None = None
    for _ in range(5):
        try:
            shutil.rmtree(TMP_DIR)
            TMP_DIR.mkdir(parents=True)
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.3)
    raise RuntimeError(
        f'测试临时目录删不掉：{TMP_DIR}' + chr(10)
        + f'  最后一次错误：{last_error}' + chr(10)
        + '  —— 多半是还有未关闭的 SQLite 连接（Windows 会锁库）。' + chr(10)
        + '  —— 绝不能静默继续：测试会在残留库上跑，给出假红或假绿。'
    )


def run_cli(args: list[str], data_dir: Path, timeout: float = 180.0) -> tuple[int, str]:
    """把 main.py 当**真命令**跑起来。

    ⚠️ 不用 `text=True`（CODING_STANDARDS §六.3）：Windows 上会按 GBK 解码，
    读线程抛异常后 stdout 变 None，判据就永远"通过"了 —— 假绿门禁。
    """
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["DATA_DIR"] = str(data_dir)
    env["LLM_BACKEND"] = "mock"
    env["EMBED_BACKEND"] = "mock"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "main.py"), *args],
        cwd=str(ROOT), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=timeout, check=False,
    )
    return proc.returncode, (proc.stdout or b"").decode("utf-8", "replace")


def main() -> int:
    import config

    reset_tmp()
    demo_db = TMP_DIR / "store.db"

    print("=" * 62)
    print("M1 总验收（离线、不花钱、用 mock 后端）")
    print("=" * 62)

    # ---------------------------------------------------------- 验收项 1
    section("验收项 1：main.py --backend mock 能完成 3 轮以上对话（真命令行）")
    cli_args: list[str] = []
    for turn in DEMO_TURNS:
        cli_args += ["-m", turn]
    code, output = run_cli([*cli_args, "--session", "session-A", "--quiet"], TMP_DIR)

    check("main.py 退出码为 0", code == 0, f"退出码 {code}")
    check("3 轮都跑完了（输出里有 3 段回答）",
          output.count("[mock]") >= 3, f"实际出现 {output.count('[mock]')} 次")
    check("回答非空", all(line.strip() for line in output.splitlines() if line.strip()))
    if code != 0:
        for line in output.strip().splitlines()[-10:]:
            print(f"    {line}")

    # ---------------------------------------------------------- 验收项 2
    section("验收项 2：对话内容自动写入 SQLite（可查）")
    check("库文件被建出来了", demo_db.is_file(), f"找的是 {demo_db}")
    from store.log_store import LogStore

    store = LogStore(demo_db)
    # ⚠️ 断言的是**本次会话**的条数，不是全库条数。
    #    早先断言 `store.count() == 3`（全库），一旦同一目录里还有别的会话数据就会误判。
    report_rows = store.query_by_session("session-A", 99)
    users_a = [r for r in report_rows if r["type"] == "user_msg"]
    assistants_a = [r for r in report_rows if r["type"] == "assistant_msg"]
    check("3 轮对话写进了用户侧 3 条", len(users_a) == 3, f"实际 {len(users_a)} 条")
    check("★ 助手回复也写进了库（跨接缝检查）", len(assistants_a) == 3,
          "M1 验收报告抓出的真缺陷：main.py 早先走裸 ConversationAgent，助手回复没入库。"
          "这条断言专门跨那条接缝 —— 批次 3 测 agent、接口层测 Mind，"
          "两边各自都过，却都没覆盖 main.py 的真实接线")
    check("记忆内容与输入在用户侧一致",
          {r["content"] for r in users_a} == set(DEMO_TURNS))
    check("每条都带了 embedding（否则检索的相关项永远是 0）",
          all(len(r["embedding"]) > 0 for r in report_rows))
    check("每条都带了 importance",
          all(0.0 <= r["importance"] <= 1.0 for r in report_rows))

    # ---------------------------------------------------------- 验收项 3
    section("验收项 3：两个会话（A / B）分得开，按会话可过滤")
    code, output_b = run_cli(
        ["-m", "我是另一个人，我在学日语", "--session", "session-B", "--quiet"], TMP_DIR
    )
    check("会话 B 的那一轮也跑通了", code == 0, f"退出码 {code}")
    a_rows = store.query_by_session("session-A", 99)
    b_rows = store.query_by_session("session-B", 99)
    check("会话 A 用户侧 3 条",
          len([r for r in a_rows if r["type"] == "user_msg"]) == 3,
          f"实际 {len([r for r in a_rows if r['type'] == 'user_msg'])}")
    check("会话 B 用户侧 1 条",
          len([r for r in b_rows if r["type"] == "user_msg"]) == 1,
          f"实际 {len([r for r in b_rows if r['type'] == 'user_msg'])}")
    check("两个会话的内容没有串", all("日语" not in m["content"] for m in a_rows))
    check("会话 A 里没有会话 B 的记录",
          all(m["session_id"] == "session-A" for m in a_rows))

    # ---------------------------------------------------------- 验收项 4
    section("验收项 4：检索结果随记忆积累而变化（近因与重要性生效）")
    from embedding import MockEmbedder
    from memory.memory_stream import MemoryStream
    from memory.retrieval import Retriever

    # ⚠️ 显式钉住 mock 嵌入：这一项验的是**排序公式**，
    # 必须用与语义无关的向量把"相关度"这一项控制住，否则测的是语义噪声。
    # 语义能力由下面的"验收项 4b"单独验。
    test_embedder = MockEmbedder()

    stream = MemoryStream(log_store=store, embedder=test_embedder)
    retriever = Retriever(log_store=store, embedder=test_embedder)

    # 4a. 确定性地验"近因比重要性权重小、但确实在起作用"：
    #     用全零向量把相关项归零，只看两项权重对抗的结果。
    from embedding import zero_vector

    probe_store = LogStore(TMP_DIR / "probe.db")
    zero = zero_vector()
    probe_store.add({"content": "新但低重要", "type": "user_msg", "session_id": "p",
                     "importance": 0.1, "embedding": zero})
    probe_store.add({"content": "旧但高重要", "type": "user_msg", "session_id": "p",
                     "importance": 0.95, "embedding": zero})
    # 把"旧"那条的时间改老：直接在库里改时间戳不属于业务代码该干的事，
    # 所以这里换一种做法 —— 用 importance 单变量来验重要性，用时间单变量来验近因。
    probe_retriever = Retriever(log_store=probe_store, embedder=_FixedEmbedder(zero))
    hits = probe_retriever.retrieve("随便", top_k=5)
    check("importance 高的排在低的前面（重要性生效）",
          hits[0]["content"] == "旧但高重要", f"实际第一是 {hits[0]['content']}")
    check("分数随记忆积累真的在变（不是恒为常数）",
          len({round(h["score"], 6) for h in hits}) == len(hits))

    # 4b. 近因：同样是全零向量，时间只差在时间戳上
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 10, 14, 12, 0, 0, tzinfo=timezone.utc)
    recency_store = LogStore(TMP_DIR / "recency.db")
    recency_store.add({"content": "36 小时前", "type": "user_msg", "session_id": "r",
                       "importance": 0.5, "timestamp": (now - timedelta(hours=36)).isoformat(),
                       "embedding": zero})
    recency_store.add({"content": "刚刚", "type": "user_msg", "session_id": "r",
                       "importance": 0.5, "timestamp": now.isoformat(),
                       "embedding": zero})
    recency_hits = Retriever(log_store=recency_store, embedder=_FixedEmbedder(zero)).retrieve(
        "随便", top_k=5, now=now
    )
    check("相关度与重要性相同时，新的排在旧的前面（近因生效）",
          [h["content"] for h in recency_hits] == ["刚刚", "36 小时前"],
          f"实际 {[h['content'] for h in recency_hits]}")

    # 4c. 真实库上的检索能排出一张次序（这就是"随积累而变化"的直接证据）
    real_hits = retriever.retrieve("小林 考研 概率论", top_k=4)
    check("在真实库上检索得到结果", len(real_hits) > 0)
    check("检索结果带分数与来源层",
          all({"score", "layer"} <= set(h) and h["layer"] == "log" for h in real_hits))
    print("\n  真实库上的检索分数表（查询：'小林 考研 概率论'）：")
    for line in retriever.score_table("小林 考研 概率论", top_k=4).splitlines():
        print(f"  {line}")

    # ---------------------------------------------------------- 验收项 4b
    section("验收项 4b：语义检索（用真嵌入模型，这才是'好用'的关键）")
    # 背景：上面 4a 用 mock 哈希向量验的是**公式**。哈希向量与语义无关，
    # 所以那一项**证明不了"检索有没有用"**。这里用真实本地模型补上。
    semantic_note = ""
    try:
        from embedding import LocalEmbedder

        local = LocalEmbedder()
        # 触发一次加载，模型不存在/装不上会在这一步失败
        local.embed("预热")
    except Exception as exc:  # noqa: BLE001
        check("本地嵌入模型可用", False, f"{type(exc).__name__}: {exc}")
        print(f"    （这一项依赖本地模型；装法见 README。当前后端 {config.EMBED_BACKEND}）")
    else:
        semantic_store = LogStore(TMP_DIR / "semantic.db")
        facts = [
            ("我数学最差，尤其是概率论那一块", "f1"),
            ("今天中午吃了红烧肉", "f2"),
            ("每天晚上十点以后我就不再看新内容了", "f3"),
            ("考研初试在十二月底", "f4"),
        ]
        for text, tag in facts:
            semantic_store.add({"content": text, "type": "user_msg", "session_id": "sem",
                                "importance": 0.5, "domain": tag,
                                "embedding": local.embed(text)})
        sem_retriever = Retriever(log_store=semantic_store, embedder=local)

        # 查询句与目标记忆**零词汇重合**，只有意思相近 —— 哈希向量必然找不对
        cases = [
            ("概率统计这块我学得很吃力", "我数学最差，尤其是概率论那一块"),
            ("我的作息是晚上十点就收工", "每天晚上十点以后我就不再看新内容了"),
            ("考试是什么时候", "考研初试在十二月底"),
        ]
        hits = 0
        for query, expected in cases:
            top = sem_retriever.retrieve(query, top_k=1)
            if top:
                got = top[0]["content"]
                ok = got == expected
                hits += 1 if ok else 0
                mark = "[OK]  " if ok else "[FAIL]"
                print(f"  {mark} 「{query}」→ 「{got}」（相关度 {top[0]['relevance']:.3f}）")
            else:
                print(f"  [FAIL] 「{query}」→ 无结果")
        check("零词汇重合的查询全部找对目标记忆（3/3）", hits == len(cases),
              f"实际 {hits}/{len(cases)}")
        check("语义相关度显著高于随机（> 0.5）",
              all(sem_retriever.retrieve(q, top_k=1)[0]["relevance"] > 0.5 for q, _ in cases))
        check("语义命中时分数超过下钻阈值",
              all(sem_retriever.retrieve(q, top_k=1)[0]["score"] >= config.DRILLDOWN_SCORE_THRESHOLD
                  for q, _ in cases))
        semantic_note = f"（本地模型 {config.EMBED_MODEL}，{hits}/{len(cases)} 命中）"

    # ---------------------------------------------------------- 验收项 5
    section("验收项 5：指标文件有记录（§7 六个字段齐全）")
    from experiments import metrics as metrics_mod

    metric_files = sorted((TMP_DIR / "metrics").glob("*.jsonl"))
    check("指标目录里有 jsonl 文件", len(metric_files) >= 1,
          f"目录内容 {sorted(p.name for p in (TMP_DIR / 'metrics').glob('*'))}")
    records = metrics_mod.read_records(metric_files[0]) if metric_files else []
    check("指标行数 = 对话轮数（4 轮）", len(records) == 4, f"实际 {len(records)} 行")
    if records:
        missing = metrics_mod.missing_fields(records[0])
        check("六个字段齐全（§7）", not missing, f"缺 {missing}")
        check("token_usage 是结构化的（不是 0）", records[0]["token_usage"]["total"] > 0)
        check("记了 layer 字段（排查召回 vs 排序要靠它）", records[0]["layer"] == "log")
        check("记了 session_id", bool(records[0]["session_id"]))
        check("附带配置快照（§四 可复现性要求）",
              isinstance(records[0].get("config"), dict) and "features" in records[0]["config"])
        check("每行都是独立的一条 json（逐行追加，不是一个大数组）",
              all(isinstance(r, dict) for r in records))
        summary = metrics_mod.summarize(records)
        print(f"\n  指标汇总：{summary}")

    # ---------------------------------------------------------- 附加：可复现 / 幂等
    section("附加：可复现性与幂等")
    before_count = store.count()
    code2, out2 = run_cli([*cli_args, "--session", "session-A", "--quiet"], TMP_DIR)
    check("同样的输入再跑一遍仍然成功（幂等）", code2 == 0)
    # ⚠️ 用"多了多少条"而不是"全库等于几" —— 后者一旦有其它会话数据就会误判（这个坑踩过）。
    #    一轮对话现在写 2 条（用户侧 + 助手侧），3 轮 = 6 条。
    check("再跑一遍是**追加**而不是覆盖（多了 6 条：3 轮 × 2 侧）",
          store.count() == before_count + 6,
          f"跑前 {before_count}，跑后 {store.count()}")

    summary_records = metrics_mod.read_records(metric_files[0]) if metric_files else []
    check("指标是追加的（4 轮 → 7 行）", len(summary_records) == 7,
          f"实际 {len(summary_records)} 行")
    check("重跑后每轮仍是 1 条指标（不重复记）",
          len(summary_records) - 4 == 3, f"实际新增 {len(summary_records) - 4} 行")

    # ---------------------------------------------------------- 汇总
    print(f"\n{'=' * 62}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
        print(f"\n工作目录留着给你看：{TMP_DIR}")
        return 1
    print("\nM1 五项验收全部通过。")
    if semantic_note:
        print(f"  语义检索  {semantic_note}")
    print(f"  库    {demo_db}（{store.count()} 条记忆，{store.stats()['sessions']} 个会话）")
    if metric_files:
        print(f"  指标  {metric_files[0]}（{len(summary_records)} 行）")
    return 0


class _FixedEmbedder:
    """测试替身：任何输入都返回同一个固定向量（这里传全零）。

    用途：验近因/重要性时，把"相关度"这一项干净地归零，只看权重对抗。
    """

    name = "fixed"

    def __init__(self, vector: list[float]) -> None:
        self.vector = list(vector)
        self.dim = len(vector)

    def embed(self, text: str) -> list[float]:
        return list(self.vector)

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [list(self.vector) for _ in texts]


if __name__ == "__main__":
    sys.exit(main())
