"""★ 接缝端到端验收：**从主程序入口进 → 命中 L2 → 横向展开 → 必要时回溯 L0**。

规格依据：ARCHITECTURE §4 P2/P4（渐进披露）+ 用户 2026-10-14 原话
    "**优先从经验层开始检索**：向上还能翻到对应的哲学原理，向下还能翻到对应的例子。"

## 为什么单独有这一个文件（这是本文件存在的全部理由）

本项目**前三次被抓到的缺陷都是接缝，不是模块**（见 `交接文档.md` 第十节）：

| 次 | 接缝 | 后果 |
|---|---|---|
| 1 | `main.py` 用裸 `ConversationAgent` 绕过 `ScmlMind` | 助手回复不入库 |
| 2 | `ScmlMind` 建 `Retriever` **没传 `condensed_store`** | **L2 检索/横向展开/教学全成死代码** |
| 3 | `verify_m1` 断言全库计数而非本会话 | 同目录有别的数据就误判 |

第 2 次尤其说明问题：`verify_layered_retrieval.py`（36 条）+ `verify_condensed.py`（59 条）
**全都是绿的** —— 因为它们直接建 `Retriever(condensed_store=...)`，
**没有一条断言跨过"主程序到底走哪条检索路径"这条接缝**。

所以本文件的规矩与别的批次不同：

    · **不许**直接调用 `Retriever.retrieve_layered()` 来证明它好使 —— 那已经验过了
    · **必须**从 `ScmlMind`（宿主看到的唯一接口）进去，`answer()` 出来
    · 出口断言看的是**模型真的收到了什么**（MockClient 会把记忆回显进回答）

## 什么没验（别把本文件当能力证明）

纯离线：`MockEmbedder`（哈希向量）+ `MockClient`。
所以本文件证明的是**管线连通**（"L2 的结论确实进到了喂给模型的 prompt 里"），
**不是"L2 检索准不准"** —— 后者要真模型 + 真语料（见 `验收说明书.md` §2.4）。

直接跑：  python verify_seam.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

RESULT_MARKER = "SCML-VERIFY"

TMP_DIR = Path(tempfile.gettempdir()) / "scml_seam_check"

_passed = 0
_failed = 0
_failures: list[str] = []

# ---------------------------------------------------------------- 故障注入
#
# 只给 `tools/gate_selfcheck_seam.py` 用（CODING_STANDARDS §六.6）。
#
# ⚠️ 注入的设计原则（本项目踩过 4 次"注入没抓住"）：
#    **必须真的破坏被断言的那件事**，而且不能依赖被注入的配置本身。
#    这里四个注入各自打在一个**具体的破坏点**上，不共用开关：
#
#      drop_condensed_store  → 只破坏"装配"（第 1 节）
#      bypass_layered        → 只破坏"分层检索"（第 2/3/4/6 节）
#      shape_none_fields     → 只破坏"字段同形"（第 2 节）
#      skip_memory_injection → 只破坏"记忆进 prompt"（第 2/3/4 节）
_INJECTIONS = {
    "drop_condensed_store": lambda: _inject_drop_condensed_store(),
    "bypass_layered": lambda: _inject_bypass_layered(),
    "shape_none_fields": lambda: _inject_shape_none_fields(),
    "skip_memory_injection": lambda: _inject_skip_memory_injection(),
}


def _inject_drop_condensed_store() -> None:
    """复现 P0-3 的正脸：`ScmlMind` 建 `Retriever` 时**不传** `condensed_store`。

    这是真实发生过的缺陷（2026-10-15 外部审查抓出），不是编出来的。
    """
    from memory import scml_mind as sm

    original = sm.ScmlMind.__init__

    def patched(self, *args, **kwargs):
        kwargs["condensed_store"] = None      # ← 用户显式传 None → 走"自建"分支
        original(self, *args, **kwargs)
        # 关键：把自建好的那个摘掉，模拟"根本没接上"
        self.retriever.condensed_store = None
        self.condensed_store = None

    sm.ScmlMind.__init__ = patched


def _inject_bypass_layered() -> None:
    """让图里的检索退回裸 `retrieve()` —— L2 整个被跳过（P0-3 的行为版）。"""
    from agent import graph as g

    original = g.Nodes.retrieve

    def patched(self, state):
        out = original(self, state)
        query = state.get("user_text", "")
        if query.strip():
            hits = self.retriever.retrieve(
                query, top_k=config.RETRIEVAL_TOP_K,
                exclude_ids=set(state.get("memory_ids") or []),
            )
            now = datetime.now(timezone.utc).astimezone()
            out["retrieved"] = [
                {**h, "when_text": relative_time_text(h.get("timestamp"), now)}
                for h in hits
            ]
        out["source_layer"] = "log"           # ← 写死，和 P0-3 之前一模一样
        out["metrics"] = {**out.get("metrics", {}), "source_layer": "log",
                          "drilldown": False}
        return out

    g.Nodes.retrieve = patched


def _inject_shape_none_fields() -> None:
    """把浓缩层记录的分项字段设成 None —— `main.py` 的 f-string 会 TypeError。

    这正是我修的那个真 bug（`record.setdefault("recency", None)`）。
    """
    from memory import retrieval as ret

    def patched(record):
        out = dict(record)
        out["content"] = out.get("summary") or ""
        out["timestamp"] = out.get("created_at") or ""
        out["layer"] = "condensed"
        out["relevance"] = None
        out["recency"] = None
        out["importance"] = out.get("importance")
        return out

    ret._shape_condensed = patched


def _inject_skip_memory_injection() -> None:
    """检索照常，但**不把记忆拼进 system prompt** —— "检索到了却没注入"。

    这是接缝里最隐蔽的一种：返回值全对，模型却什么都没看到。
    """
    from agent import prompts

    original = prompts.build_respond_system

    def patched(retrieved, *args, **kwargs):
        return original([], *args, **kwargs)

    prompts.build_respond_system = patched


def _apply_injection() -> str:
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(
            f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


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


# ------------------------------------------------------------------ 装配
def fresh_mind(db_name: str, client=None):
    """造一个完全离线的记忆层。**注意不传 retriever** —— 要的就是走 `ScmlMind`
    自己的装配逻辑（早先的缺陷正是它自己装配时漏了 `condensed_store`）。

    测试用临时库路径，绝不碰生产库。
    """
    from embedding import MockEmbedder
    from llm import MockClient
    from memory.memory_stream import MemoryStream
    from memory.scml_mind import ScmlMind
    from store.log_store import LogStore

    store = LogStore(TMP_DIR / db_name)
    embedder = MockEmbedder()
    mind = ScmlMind(
        log_store=store,
        memory_stream=MemoryStream(log_store=store, embedder=embedder),
        llm_client=client or MockClient(),
    )
    return mind, embedder


def prompt_seen_by_model(client) -> str:
    """把模型**真正收到的**全部消息拼起来。

    为什么要看这个而不是看 `result.hits`：
    `hits` 非空只说明"检索返回了东西"，**不说明它进了 prompt**。
    中间还隔着 `prompts.build_respond_system()` 这一层 ——
    那也是一个接缝，历史上正是"检索到了但没注入"这类问题的藏身处。
    """
    chunks: list[str] = []
    for call in getattr(client, "calls", []):
        for message in call:
            chunks.append(str(message.get("content") or ""))
    return "\n".join(chunks)


def memory_block_seen_by_model(client) -> str:
    """只取 prompt 里**「记忆」那一段**（`<<<记忆开始>>>` … `<<<记忆结束>>>`）。

    ⚠️ 为什么不能直接在整个 prompt 里搜文本：**用户的输入本身也在 prompt 里**。
    我第一版断言"L2 命中时 L0 原话不该出现在 prompt 里"，用的是
    `"微分方程直接解解不出来" not in seen` —— 而那句话**正是本轮用户输入**，
    它按设计就该在 prompt 里。于是断言必然失败，**但失败的是测试，不是代码**。

    这是本项目反复出现的同一种错：**断言看起来在测 A，实际测的是 B**
    （验收说明书 §2.2）。要测"这条记忆有没有被注入"，
    就必须只看**记忆块**，不能在整段 prompt 里做子串搜索。
    """
    seen = prompt_seen_by_model(client)
    start = seen.find("<<<记忆开始>>>")
    end = seen.find("<<<记忆结束>>>")
    if start == -1 or end <= start:
        return ""
    return seen[start:end]


def main() -> int:
    reset_tmp()
    injected = _apply_injection()
    if injected:
        print(f"（故障注入已生效：{injected} —— 本次理应报错）")

    import config
    from llm import MockClient
    from memory.retrieval import LAYER_CONDENSED, LAYER_LOG, Retriever
    from store.condensed_store import CondensedStore

    # ============================================================ 1
    section("1. ★ ScmlMind 自己装配时必须带上 condensed_store（P0-3 的正脸）")

    mind, embedder = fresh_mind("seam1.db")
    check("★ ScmlMind.retriever.condensed_store 不是 None（P0-3 的直接断言）",
          mind.retriever.condensed_store is not None,
          "为 None 时 retrieve_layered 只能下钻日志层 → L2 检索是死代码")
    check("★ ScmlMind.condensed_store 与 retriever 用的是同一个对象",
          mind.condensed_store is mind.retriever.condensed_store,
          "两个不同的实例会导致'写进去的 L2 查不到'")
    check("★ 浓缩层与日志层落在同一个库里（规格 §5.3 注：物理上仍只有两级存储）",
          Path(mind.condensed_store.db_path) == Path(mind.log_store.db_path),
          f"condensed={mind.condensed_store.db_path} log={mind.log_store.db_path}")
    check("★ 测试库不是生产库（别把测试数据写进 data/store.db）",
          Path(mind.log_store.db_path) != Path(__import__("config").LOG_DB_PATH))

    # ★ 行为断言：`answer()` 内部必须走 `retrieve_layered`，**不能**绕过它调裸 `retrieve`。
    #
    # 为什么要有这一条：`retrieve_layered` 内部也会调 `retrieve`（下钻那段），
    # 所以"retrieve 被调用了"**不能**用来区分走没走分层 ——
    # 必须直接数 `retrieve_layered` 的调用次数。这正是"断言看起来在测 A，
    # 实际测的是 B"的经典形态（验收说明书 §2.2）。
    called = {"layered": 0, "bare": 0}
    original_layered = Retriever.retrieve_layered
    original_retrieve = Retriever.retrieve

    def counting_layered(self, *a, **k):
        called["layered"] += 1
        return original_layered(self, *a, **k)

    def counting_retrieve(self, *a, **k):
        called["bare"] += 1
        return original_retrieve(self, *a, **k)

    Retriever.retrieve_layered = counting_layered
    Retriever.retrieve = counting_retrieve
    try:
        mind.answer("这是一轮用来数调用次数的输入", session_id="seam-count")
    finally:
        Retriever.retrieve_layered = original_layered
        Retriever.retrieve = original_retrieve

    check("★ 主路径调用过 retrieve_layered（P0-3 的行为断言）",
          called["layered"] >= 1, f"实际 {called['layered']} 次")
    check("★ 空库时裸 retrieve 也走了一次（下钻路径没被跳过）",
          called["bare"] >= 1, f"实际 {called['bare']} 次")

    # ============================================================ 2
    section("2. ★ L2 命中：结论进到模型 prompt 里，且不下钻 L0")

    mind, embedder = fresh_mind("seam2.db", client=MockClient())
    from memory.memory_stream import MemoryStream

    stream = MemoryStream(log_store=mind.log_store, embedder=embedder)

    # 造数据的原则（沿用 verify_layered_retrieval.py 踩过的坑）：
    # **查询与结论的向量必须真的对齐**，否则相关度低 → 分数跌破下钻阈值 →
    # 走进下钻分支，测的就不是"L2 优先"了。
    # 这里让查询向量与 L2 记录的向量都由**同一段文本**嵌入生成 → 余弦≈1.0。
    TOPIC = "微分方程直接解解不出来 我换元变成标准方程解"
    topic_vec = embedder.embed(TOPIC)

    # L0 原话也写进去 —— 否则"没下钻"可能只是因为日志层根本没东西可下钻（假绿）
    log_id = stream.write(TOPIC, "user_msg", session_id="seam-s1", domain="study")

    condensed = mind.condensed_store            # ← 用 mind 自己的那一个，别另建
    l2_id = condensed.add(
        "面对难以直接解的方程时，用户会改用换元把它化成标准形式再解",
        list(topic_vec), [log_id],
        type="summary", domain="study", importance=0.8, principle="扬长避短",
    )

    result = mind.answer(TOPIC, session_id="seam-s1")

    check("★ answer().metrics 里 source_layer == condensed",
          result.metrics.get("source_layer") == LAYER_CONDENSED,
          f"实际 {result.metrics.get('source_layer')!r}（log 说明又走了日志层）")
    check("★ drilldown 为 False（L2 分数够，不该下钻）",
          result.metrics.get("drilldown") is False,
          f"实际 {result.metrics.get('drilldown')!r}")
    check("★ 命中记录的 layer 字段是 condensed",
          bool(result.hits) and result.hits[0].layer == LAYER_CONDENSED,
          f"实际 {[h.layer for h in result.hits]}")
    # ⚠️ 这里原来写的是 `result.retrieved` —— **写错了**。
    #    `Answer`（宿主看到的那个）只有 `hits`，它装的是 `RecallHit` 数据类，
    #    **拿不到 relevance/recency/importance 三个原始分项**。
    #    这暴露了一条真实的接缝：`main.py --show-memory` 打印的正是那三个分项，
    #    而它拿到的是 `Answer` —— 所以那条路径是坏的（已单独修，见下面第 5 节）。
    check("★ 宿主拿到的 hits 是 RecallHit（就那几个字段，不给原始记录）",
          bool(result.hits)
          and all(hasattr(h, "content") and hasattr(h, "memory_id") for h in result.hits))
    check("★ top1 纯余弦高于 L2 下钻阈值（这是'L2 够用'的量化判据）",
          float(result.metrics.get("top1_base_similarity") or 0.0)
          >= config.L2_DRILLDOWN_BASE_SIMILARITY,
          f"实际 {result.metrics.get('top1_base_similarity')} "
          f"< 阈值 {config.L2_DRILLDOWN_BASE_SIMILARITY}")

    # ★ 同形契约：三个分项必须是**数字**。
    #
    # 为什么必须单独断言（这修的是一个真 bug 的守卫）：
    # `_shape_condensed` 早先写的是 `record.setdefault("recency", None)`，
    # 而 `main.py` 的 `print_memory_hits` 用 `f"近因{hit['recency']:.3f}"` 格式化 ——
    # `None.__format__` → TypeError → **整个 CLI 崩**。
    # 它一直没被抓到，正是因为主路径从没接过浓缩层（P0-3）。
    #
    # ⚠️ 我第一版把这条断言写在 `result.hits` 上，写错了 ——
    #    `Answer.hits` 是 `RecallHit`，**根本没有这三个字段**（信息在接缝上被截掉了）。
    #    所以这里直接查 `_shape_condensed` 的产物，那才是 `main.py` 真正会格式化的东西。
    shaped = mind.retriever.retrieve_layered(TOPIC, top_k=3).get("hits") or []
    check("★ 浓缩层三种字段同形：relevance/recency/importance 都是数字（不是 None）",
          bool(shaped) and all(
              isinstance(h.get(k), (int, float)) and not isinstance(h.get(k), bool)
              for h in shaped for k in ("relevance", "recency", "importance")),
          f"实际 {[{k: (type(h.get(k)).__name__, h.get(k)) for k in ('relevance','recency','importance')} for h in shaped]} "
          "—— 有 None 的话 main.py 的 f-string 会 TypeError")

    seen = prompt_seen_by_model(mind.llm)
    mem_block = memory_block_seen_by_model(mind.llm)
    check("★★ L2 的结论文本真的出现在了喂给模型的 prompt 里（不是只躺在返回值里）",
          "换元把它化成标准形式" in seen,
          "检索到了但没注入 = 另一条接缝漏了")
    check("★ L2 命中时**记忆块里**没有 L0 原话（下钻才带原话）",
          "微分方程直接解解不出来" not in mem_block,
          "L2 够用时下钻会把又长又碎的原话带进来，违背压缩的意义")

    # ============================================================ 3
    section("3. ★ 横向展开：同原理的**其它领域**实例被带上来")

    # 这一节测“展开机制在真实 answer 路径里有没有接通”；
    # 兄弟项自己的相关性门槛由 verify_layered_retrieval 的 4b 单独测。
    # 这里的跨域兄弟余弦很低，临时关掉门槛，否则测到的是门槛而不是展开。
    saved_sib_min = config.RETRIEVAL_SIBLING_MIN_SIMILARITY
    saved_topk = config.RETRIEVAL_TOP_K
    config.RETRIEVAL_SIBLING_MIN_SIMILARITY = -1.0
    config.RETRIEVAL_TOP_K = 30

    mind, embedder = fresh_mind("seam3.db", client=MockClient())
    stream = MemoryStream(log_store=mind.log_store, embedder=embedder)
    condensed = mind.condensed_store

    anchor = condensed.add(
        "面对难以直接解的方程时，用户会改用换元把它化成标准形式再解",
        list(embedder.embed(TOPIC)), [],
        type="summary", domain="study", importance=0.8, principle="扬长避短",
    )
    # 同原理 + **不同领域** → 该被横向带出来
    sibling = condensed.add(
        "遇到强敌先避开 等对方衰弱再集中力量解决",
        list(embedder.embed("军事上避开强敌的做法")), [],
        type="summary", domain="novel", importance=0.7, principle="扬长避短",
    )
    # 不同原理 → 该**只**由相似度决定去留，**不该**被"展开"拉进来
    outsider = condensed.add(
        "先把会做的题做完 难题留后面",
        list(embedder.embed("考试时先做简单题")), [],
        type="summary", domain="study", importance=0.7, principle="分而治之",
    )
    # ⚠️ 必须有**足够多的无关记录**，否则库比 top_k 小、search() 会把全库返回，
    #    于是"某条无关记录出现在结果里"变成**库太小的假象**，测不出展开有没有边界。
    #    我第一版就是 3 条记录 + top_k=5 → search 取 10 → 全库返回，
    #    于是断言"不同原理的记录不该出现"必然失败 —— **失败的是测试设计，不是机制**。
    for i in range(8):
        condensed.add(
            f"无关记录 {i}：今天天气不错 出去散步了",
            list(embedder.embed(f"无关记录{i}散步")), [],
            type="summary", domain="study", importance=0.5,
            principle=f"无关原理{i}",
        )
    check("库比 top_k 大（否则'全库被返回'会伪装成'展开没边界'）",
          condensed.count() > 5, f"库里 {condensed.count()} 条，top_k=5")

    result = mind.answer(TOPIC, session_id="seam-s3")
    seen = prompt_seen_by_model(mind.llm)
    mem_block = memory_block_seen_by_model(mind.llm)

    check("★ 同原理的跨域实例进了 prompt（横向展开生效）",
          "遇到强敌先避开" in mem_block,
          "用户原话要求的'向上翻到原理、向下翻到例子'里的横向那一维")

    # 这一节要看**展开的机制细节**（兄弟项标注、折扣），那些字段在 `RecallHit` 里没有
    # —— 所以这里直接问 retriever。第 1 节已经证明主路径确实走到了它，
    # 所以这里不算"绕过接缝"。
    detail = mind.retriever.retrieve_layered(TOPIC, top_k=30, query_domain="study")
    by_id = {str(h.get("id")): h for h in detail.get("hits") or []}
    _sibs = condensed.list_by_principle("扬长避短")
    _anchor_rec = dict(condensed.get(anchor))
    _anchor_rec["score"] = 1.0
    _probe_expanded = mind.retriever._expand_by_principle(
        [_anchor_rec], 10, set(), embedder.embed(TOPIC)
    )
    check("前提确认：同原理兄弟存在且展开函数能带出",
          len(_sibs) >= 2 and any(h.get("via_principle") for h in _probe_expanded),
          f"records={len(_sibs)} expanded={[(h.get('id'), h.get('via_principle')) for h in _probe_expanded]} "
          f"min={config.RETRIEVAL_SIBLING_MIN_SIMILARITY} cap={config.RETRIEVAL_BY_PRINCIPLE_LIMIT}")
    check("★ 不同原理的记录**不是被展开拉进来的**（via_principle 为空）",
          str(outsider) not in by_id or not by_id[str(outsider)].get("via_principle"),
          "被展开拉进来就说明展开没按原理约束")
    check("★ 同原理的兄弟项在候选里（直接命中或展开都算）",
          str(sibling) in by_id,
          f"实际 {[(k, by_id[k].get('via_principle')) for k in by_id]}")
    check("★ 如果兄弟是展开进来的，via_principle 必须是同一个原理",
          str(sibling) not in by_id
          or not by_id[str(sibling)].get("via_principle")
          or by_id[str(sibling)].get("via_principle") == "扬长避短",
          f"实际 {by_id.get(str(sibling), {}).get('via_principle')}")
    check("兄弟项分数打了折扣（同族，弱于直接命中）",
          str(sibling) in by_id and str(anchor) in by_id
          and float(by_id[str(sibling)]["score"]) < float(by_id[str(anchor)]["score"]),
          "不打折扣会让'同族'和'直接命中'混在一起，排序失去意义")
    check("★ 直接命中项排第一（展开的兄弟项不该抢走榜首）",
          bool(detail.get("hits")) and str(detail["hits"][0].get("id")) == str(anchor),
          f"实际第一是 {detail['hits'][0].get('id') if detail.get('hits') else None}")

    # ⚠️ 这一条**如实记录一个已知缺陷**，不是在声称正确行为。
    #
    # 我最初写的是断言「无关记录**没有**被拉进来」，它红了 —— 但**红的不是展开机制**。
    # 查数据后确认：无关记录根本没带 `via_principle`（上面那条断言证明了），
    # 它进 prompt 是因为 `CondensedStore.search()` **没有分数下限**，
    # top_k 没被占满时把余弦 ≈ 0 甚至为负的记录一起返回（详见 3b 节实测数字）。
    #
    # 也就是说：**同一个现象（无关记录出现在 prompt 里）有两个不同的成因**，
    # 我第一版断言把它们混成了一个。这正是"断言看起来在测 A，实际测的是 B"。
    neg_in_prompt = "今天天气不错" in mem_block
    check("（记录现状）无关记录确实会进 prompt —— 成因是 search() 缺分数下限，不是展开",
          neg_in_prompt,
          "若这里变红，说明 search() 加了分数下限，请同步更新 3b 节与决策记录")

    # ============================================================ 3b
    section("3b. ⚠️ 新发现的缺陷（P1，待定）：零/负相似度的记录会被注入 prompt")

    # 实测（本文件跑出来的真实数字）：`CondensedStore.search()` **没有分数下限**，
    # 只要 top_k 没被占满，它就把**余弦 ≈ 0 甚至为负**的记录一起返回：
    #
    #     anchor    base=+1.0000
    #     outsider  base=-0.0114     ← 不相关（"先把会做的题做完" vs 微分方程）
    #     sibling   base=-0.0539     ← 不相关
    #
    # 余弦 ≤ 0 意味着"**正交或相反**"—— 这种记录不可能是相关的。
    # 它们会被 `_shape_condensed` 照常整理、原样进 prompt。库越小越明显。
    #
    # 这一节**如实记录现状**，不假装它已经修好。怎么修的选项见
    # `决策记录.md` 第二十一节之后的"待定"。改 `search()` 的行为要单独决定，
    # 不能顺手夹在 P0-1 里 —— 那正是"改一个已公布的行为要单独说清"的纪律。
    probe = fresh_mind("seam3b.db", client=MockClient())[0]
    from memory.memory_stream import MemoryStream as _MS3

    tiny = probe.condensed_store
    _MS3(log_store=probe.log_store, embedder=embedder).write(
        TOPIC, "user_msg", session_id="s3b", domain="study")
    tiny.add(
        "面对难以直接解的方程时，用户会改用换元把它化成标准形式再解",
        list(embedder.embed(TOPIC)), [],
        type="summary", domain="study", importance=0.8, principle="扬长避短",
    )
    tiny.add(
        "先把会做的题做完 难题留后面",
        list(embedder.embed("考试时先做简单题")), [],
        type="summary", domain="study", importance=0.7, principle="分而治之",
    )
    raw = tiny.search(embedder.embed(TOPIC), top_k=10, domain="study")
    negatives = [h for h in raw if float(h.get("base_score") or 0.0) <= 0.0]
    check("（记录现状）search() 会返回零/负相似度的记录",
          len(negatives) >= 1,
          f"实际 {[(round(h['base_score'],4)) for h in raw]} —— "
          "若这里变红，说明有人在 search() 里加了分数下限，请同步更新决策记录")

    # ============================================================ 4
    config.RETRIEVAL_SIBLING_MIN_SIMILARITY = saved_sib_min
    config.RETRIEVAL_TOP_K = saved_topk
    section("4. ★ 下钻：L2 分数不足时回溯 L0 原话")

    mind, embedder = fresh_mind("seam4.db", client=MockClient())
    stream = MemoryStream(log_store=mind.log_store, embedder=embedder)
    condensed = mind.condensed_store

    # L0 有一条**与查询强对齐**的原话
    weak_query = "我昨天在图书馆复习某门课的时候发现条件概率总是搞混"
    log_id = stream.write(weak_query, "user_msg", session_id="seam-s4", domain="study")
    # L2 只有一条**与查询完全不对齐**的结论 → 分数必然跌破下钻阈值
    condensed.add(
        "做菜的时候火候比调料更重要 先大火再小火",
        list(embedder.embed("烹饪的火候控制方法")), [],
        type="summary", domain="cook", importance=0.5, principle="扬长避短",
    )

    result = mind.answer(weak_query, session_id="seam-s4")
    seen = prompt_seen_by_model(mind.llm)
    mem_block = memory_block_seen_by_model(mind.llm)

    check("★ L2 分数不足时 layer 回落成 log",
          result.metrics.get("source_layer") == LAYER_LOG,
          f"实际 {result.metrics.get('source_layer')!r}")
    check("★ drilldown 为 True",
          result.metrics.get("drilldown") is True,
          f"实际 {result.metrics.get('drilldown')!r}")
    check("★ L0 原话真的进了 prompt（回溯生效，不是只标了个 flag）",
          "图书馆复习某门课" in mem_block)
    check("★ 下钻后不再返回 L2 的结论（下钻是**换来源**，不是'再补几条'）",
          "火候比调料更重要" not in mem_block,
          "规格：下钻是把答案来源换成原话；两套一起给会把上下文撑爆")
    check("condensed_candidates 记了当时 L2 有几条候选（排查用）",
          isinstance(result.metrics.get("condensed_candidates"), int))
    check("★ condensed_available 在**两条返回路径上都有**（不是只在其中一条）",
          isinstance(mind.retriever.retrieve_layered(weak_query, top_k=3)
                    .get("condensed_available"), int),
          "早先 L2 命中那条快路径漏了这个字段，上游拿到 None")

    # ============================================================ 5
    section("5. ★ 回归守卫：没有 condense_store 时不能崩（向后兼容）")

    from memory.memory_stream import MemoryStream as MS
    from memory.scml_mind import ScmlMind
    from store.log_store import LogStore

    store5 = LogStore(TMP_DIR / "seam5.db")
    emb5 = embedder
    mind5 = ScmlMind(
        log_store=store5,
        memory_stream=MS(log_store=store5, embedder=emb5),
        llm_client=MockClient(),
    )
    # 手动把浓缩层摘掉，模拟"宿主自己传了个裸 Retriever"这种旧用法
    mind5.retriever.condensed_store = None
    mind5.condensed_store = None
    MS(log_store=store5, embedder=emb5).write(
        "没有浓缩层的库也要能检索", "user_msg", session_id="seam-s5")

    r5 = mind5.answer("没有浓缩层", session_id="seam-s5")
    check("★ condensed_store 为 None 时 answer 不抛异常",
          r5 is not None and bool(r5.reply))
    check("★ layer 回落成 log（契约里只有 log / condensed 两个值）",
          r5.metrics.get("source_layer") == LAYER_LOG,
          f"实际 {r5.metrics.get('source_layer')!r}")

    # ============================================================ 6
    section("6. recall() 也走分层检索（第二个入口，别只修一个）")

    mind, embedder = fresh_mind("seam6.db", client=MockClient())
    condensed = mind.condensed_store
    condensed.add(
        "面对难以直接解的方程时，用户会改用换元把它化成标准形式再解",
        list(embedder.embed(TOPIC)), [],
        type="summary", domain="study", importance=0.8, principle="扬长避短",
    )

    hits = mind.recall(TOPIC, top_k=3)
    check("★ recall() 命中的是浓缩层（第二个入口也接了 L2）",
          bool(hits) and hits[0].layer == LAYER_CONDENSED,
          f"实际 {[h.layer for h in hits]}")
    check("recall() 返回的是宿主能看的 RecallHit（不是原始 row）",
          all(hasattr(h, "memory_id") and hasattr(h, "when_text") for h in hits))

    # ------------------------------------------------------------ 收尾
    print()
    # ⚠️ 这里**必须同时打两种汇总行**，别删任何一个：
    #
    #   ① 中文行「通过 N 条，失败 M 条」—— `tools/gate_runner.py:89` 的自检
    #      靠 `"失败 0 条" in out` 判断"基线本该是绿的"。
    #      我第一版只打了英文行，结果接缝自检报**"基线 [FAIL] 本该是绿的"**，
    #      明明 verify_seam.py 自己是 exit 0 的 —— 自检判据找不到它要的中文串。
    #   ② ASCII 标记 `SCML-VERIFY passed=… failed=…` —— `check-code.py` 靠它
    #      计断言数（中文进管道可能变 `�`，所以这条必须是 ASCII）。
    #
    #    两个消费者、两种格式，**职责不同**，缺一个就有一边瞎掉。
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    if _failures:
        print("失败明细：")
        for item in _failures:
            print(f"  - {item}")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
