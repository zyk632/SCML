"""SCML 记忆层 · 对话主程序。

用法：
    python main.py                          # 交互对话（后端取 config.LLM_BACKEND）
    python main.py --backend mock           # 不花钱、不联网，只验管线连通
    python main.py --backend deepseek       # 接真后端（需要 .env 里填 LLM_API_KEY）
    python main.py -m "你好"                # 单轮，直接给一句话
    python main.py --session my-first       # 指定会话 id
    python main.py --show-memory            # 每轮把命中的记忆和分数打印出来

⚠️ **这里曾经写着"默认 mock 后端，不花钱" —— 那是错的**（外部审查 P0-6）：
`config.LLM_BACKEND` 的默认值是 `deepseek`，即**默认就要联网、要花钱**。
想不花钱必须显式写 `--backend mock`。文档说的和代码做的不一致，已改。

每轮会显示：回答、命中的记忆（带分数）、以及耗时/token。
记忆自动写进 `data/store.db`，**关掉程序再开，它还记得**。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

import config  # noqa: E402


def preflight_embedder() -> str:
    """启动时检查嵌入后端能不能用，不能用就给**可执行的两条路**。

    为什么要这个（外部审查 P0-6，我复核成立）：
        `requirements.txt` 刻意不装 `sentence-transformers`，
        而 `config.EMBED_BACKEND` 默认是 `local` ——
        于是**照 requirements 建完环境，跑起来必失败**。

    更糟的是失败**发生得很晚**：`embedding.py` 是在**函数内部** import
    `sentence_transformers` 的，所以错误要等"第一次对话"才炸，
    报出来的是一个裸 `ImportError`，看不出该怎么办。

    这个预检把它提前到启动时，并直接给出两条路（装依赖 / 改 mock）。

    返回空串表示没问题；否则返回给用户看的说明。
    """
    backend = (config.EMBED_BACKEND or "").strip().lower()

    if backend == "local":
        try:
            import sentence_transformers  # noqa: F401
        except ImportError:
            return (
                "嵌入后端是 local，但没装 sentence-transformers。\n"
                "  两条路，任选一条：\n"
                "    (a) 想要语义能力（推荐，全本地免费）：\n"
                "          .venv\\Scripts\\pip install sentence-transformers\n"
                "        （约 2GB，含 torch；首次运行会下载模型 "
                f"{config.EMBED_MODEL}）\n"
                "    (b) 只想跑通管线、不下载也不花钱 —— **两个都要设**：\n"
                "          set LLM_BACKEND=mock\n"
                "          set EMBED_BACKEND=mock\n"
                "        ⚠️ 只把对话后端设成 mock 是不够的：**记忆层总是要嵌入**\n"
                "           （检索要用向量），所以嵌入后端也必须一起换成 mock。\n"
                "        ⚠️ mock 嵌入用哈希向量，**没有语义能力** ——\n"
                "           拿它验'检索准不准'等于测随机数。\n"
                "  （requirements.txt 里解释了为什么本地嵌入要单独装。）"
            )

    if backend == "api":
        if not config.EMBED_API_KEY or not config.EMBED_BASE_URL:
            return (
                "嵌入后端是 api，但 EMBED_API_KEY / EMBED_BASE_URL 没配全。\n"
                "  ⚠️ 注意：DeepSeek **没有** embeddings 接口（实测 POST /embeddings → 404，\n"
                "     见 决策记录.md 第一节），所以 api 这条路在本项目里走不通。\n"
                "  建议改用 EMBED_BACKEND=local。"
            )

    return ""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="SCML 记忆层对话程序",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--backend", default=None,
        help="LLM 后端：mock / deepseek / ollama。默认取 config.LLM_BACKEND（当前是 "
             f"{config.LLM_BACKEND}）。想不花钱先跑通就用 mock。",
    )
    parser.add_argument(
        "-m", "--message", action="append", default=None, dest="messages",
        help="只跑一轮就退出（给了这句话）。可以重复给多次，按顺序连着跑，"
             "例如：-m 第一句 -m 第二句。不填就进交互模式。",
    )
    parser.add_argument("--session", default=None, help="会话 id（不填自动生成一个）")
    parser.add_argument(
        "--show-memory", action="store_true",
        help="每轮打印命中的记忆与分数（排查检索问题时用）",
    )
    parser.add_argument(
        "--top-k", type=int, default=None, help="检索取前几条，默认取配置 RETRIEVAL_TOP_K",
    )
    parser.add_argument("--quiet", action="store_true", help="只打印回答本身")
    parser.add_argument("--verbose", action="store_true", help="额外打印指标文件路径等细节")
    parser.add_argument(
        "--redact", action="store_true",
        help="指标里不记你的原话，只记长度（§7 说的脱敏可选）",
    )
    return parser


def print_memory_hits(hits: list, confidence: str) -> None:
    """把命中的记忆打印成人能看的表。

    这张表是排查"它为什么这么回答"的第一现场：
    分数、多久以前、内容都在这里。

    ⚠️ 这里修过一个**先于本次改动就存在**的崩溃（被 `verify_seam.py` 暴露）：

        main.py 调的是 `print_memory_hits(result.retrieved, ...)`，
        但 `ScmlMind.answer()` 返回的 `Answer` **没有 `retrieved` 这个字段** ——
        它叫 `hits`，装的是 `RecallHit` 数据类（宿主只看得到这几个字段，
        拿不到 relevance/recency/importance 三个原始分项）。

        所以 `--show-memory` 一直是 AttributeError 崩的 —— 一条断言都没覆盖它。

    现在按 `RecallHit` 的真实字段打印。**代价说清楚**：`RecallHit` 里没有三个分项，
    所以这里打不出"相关/近因/重要"的拆分 —— 要那个得让 `Answer` 多带字段，
    那是改 `Mind` 协议的对外契约，按纪律要单独决定，不夹在这里做。
    """
    print(f"  ┌─ 命中记忆（置信度 {confidence}）")
    if not hits:
        print("  │  （没有命中）")
        print("  └─")
        return
    for i, hit in enumerate(hits, start=1):
        # 同时容忍 dict 与 RecallHit 两种形态 —— 调用方是宿主，
        # 不该因为记忆层内部换了返回类型就崩。
        if isinstance(hit, dict):
            content = str(hit.get("content") or "")
            score = float(hit.get("score") or 0.0)
            when = str(hit.get("when_text") or "")
            layer = str(hit.get("layer") or "")
        else:
            content = str(getattr(hit, "content", "") or "")
            score = float(getattr(hit, "score", 0.0) or 0.0)
            when = str(getattr(hit, "when_text", "") or "")
            layer = str(getattr(hit, "layer", "") or "")
        content = content.replace("\n", " ")
        if len(content) > 46:
            content = content[:45] + "…"
        layer_tag = f"[{layer}] " if layer else ""
        print(f"  │  {i}. [{score:.4f}] {layer_tag}{when}")
        print(f"  │     {content}")
    print("  └─")


def print_metrics(metrics: dict) -> None:
    tokens = metrics.get("token_usage") or {}
    print(
        f"  · 检索 {metrics.get('retrieval_ms', 0)} ms ｜ "
        f"回答 {metrics.get('latency_ms', 0)} ms ｜ "
        f"LLM 调用 {metrics.get('llm_calls', 0)} 次 ｜ "
        f"token {tokens.get('total', 0)}（入 {tokens.get('prompt', 0)} / 出 {tokens.get('completion', 0)}）"
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    import config as cfg
    from llm import get_client
    from memory.scml_mind import ScmlMind

    cfg.ensure_dirs()

    # ★ 启动预检：嵌入后端不能用就**现在就拦住并说清怎么办**，
    #   不要等第一次对话时报一个裸 ImportError（P0-6）。
    #
    # ⚠️ 这里**不按"对话后端是不是 mock"来放行**。
    #    我第一版就是这么写的（"mock 对话后端不依赖嵌入，继续"），
    #    实测**错了**：`ScmlMind` 总是要建 embedder（`MemoryStream` 与 `Retriever` 都要），
    #    所以放行的结果只是把同一个 ImportError 推迟几行 —— 场景 A 实测 exit 1，
    #    而且报错更难懂。嵌入不可用就是不可用，直接中止。
    embed_problem = preflight_embedder()
    if embed_problem:
        print(f"启动中止：\n{embed_problem}")
        return 2

    backend = args.backend or cfg.LLM_BACKEND
    try:
        llm_client = get_client(backend)
    except ValueError as exc:
        print(f"参数不对：{exc}")
        return 2

    if args.top_k is not None:
        cfg.RETRIEVAL_TOP_K = args.top_k

    # ⚠️ 这里必须走 ScmlMind（Mind 协议的实现），**不能直接用内部的 ConversationAgent**。
    #
    # 这是被 M1 验收报告抓出来的一个真缺陷（缺陷 1）：
    # 早先 main.py 直接用 ConversationAgent，导致**助手回复没有写进记忆**
    # （裸 agent 只写 user_msg）；而 ScmlMind.answer() 是写的。
    # 两条路径各自都有测试、各自都过，但**没有一个测试跨过这条接缝**。
    #
    # 根因不是"少了个功能"，是**接线接错了层**：
    # `memory/mind.py` 的设计原则 1 写着"记忆层与宿主解耦，只暴露标准接口"，
    # 而 main.py 绕过了那个接口去碰内部实现。
    mind = ScmlMind(llm_client=llm_client)
    store = mind.log_store
    session_id = args.session or mind.agent.session_id
    # 会话历史由宿主自己维护（Mind 协议约定：history 是宿主传进来的）
    history: list[dict[str, str]] = []

    if not args.quiet:
        print("=" * 60)
        print("SCML 记忆层 · 对话")
        print(f"  后端 {backend}  ｜  嵌入 {cfg.EMBED_BACKEND}  ｜  会话 {session_id}")
        print(f"  库   {store.db_path}（现有记忆 {store.count()} 条）")
        if backend == "mock":
            print("  ⚠️  mock 后端不产生真实回答，也不做语义检索；它验的是管线连通。")
        print("=" * 60)

    def one_turn(text: str) -> None:
        result = mind.answer(text, session_id=session_id, history=history)
        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": result.reply})
        # 埋点：逐行追加到 data/metrics/YYYY-MM-DD.jsonl（§7）
        from experiments import metrics as metrics_mod

        try:
            metrics_path = metrics_mod.log_turn(
                text, result.metrics, session_id=result.session_id,
                confidence=result.confidence, redact_query=args.redact,
            )
        except OSError as exc:
            metrics_path = None
            if not args.quiet:
                print(f"  ⚠️ 指标没写进去（不影响对话）：{exc}")

        if args.quiet:
            print(result.reply)
        else:
            print(f"\n助手：{result.reply}")
            if args.show_memory:
                # ⚠️ 传的是 `hits` 不是 `retrieved` —— `Answer` 只有 `hits`。
                #    （早先这里写 `result.retrieved`，`--show-memory` 必崩。）
                print_memory_hits(result.hits, result.confidence)
            print_metrics(result.metrics)
            if metrics_path is not None and args.verbose:
                print(f"  · 指标已追加到 {metrics_path}")

    if args.messages:
        # 注意：--message 是 append 语义（可重复）。早先写成单值 store，
        # 结果 `-m A -m B -m C` 只有最后一句生效 —— 批次 4 的 M1 验收把它抓出来了。
        #
        # SCML_INJECT=turns：故意只跑第一句。给 verify_m1 的门禁自检用，
        # 因为"所有轮次都真的执行了"正是上面那个 bug 被抓出来的那条断言。
        messages = args.messages
        if os.environ.get("SCML_INJECT", "").strip() == "turns":
            print("（故障注入已生效：turns —— 只跑第一句）")
            messages = messages[:1]
        for text in messages:
            one_turn(text)
    else:
        if not args.quiet:
            print("\n输入你的话，回车发送。输入 :quit 退出，:memory 看最近的记忆，:stats 看统计。\n")
        while True:
            try:
                line = input("你：").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            if line in {":quit", ":q", ":exit"}:
                break
            if line == ":memory":
                for record in store.query_recent(10):
                    content = (record["content"] or "").replace("\n", " ")
                    print(f"  [{record['timestamp']}] ({record['type']}) {content[:60]}")
                continue
            if line == ":stats":
                print(f"  {store.stats()}")
                continue
            one_turn(line)

    # 会话结束钩子（M2 起这里会触发"窗口内提取"）。契约：不许阻塞、不许抛异常。
    end_note = mind.on_session_end(session_id=session_id)
    if not args.quiet:
        print(f"\n会话结束：{end_note.get('reason', '')}")
        print(f"本次会话记忆已写入 {store.db_path}（累计 {store.count()} 条）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
