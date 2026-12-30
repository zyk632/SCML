"""批次 3 验收：接上 LLM，闭环跑起来。

交付物（路线图批次 3）：
    `python main.py --backend mock` 完成 3 轮以上对话，记忆自动写入

⚠️ 这批的边界，必须说清：
    mock 后端不产生真实回答，哈希向量也不含语义。
    这批验的是**管线连通**：写进去了没有、检索到的东西有没有真的进 prompt、
    会话分不分得开、状态有没有串。**不是**在验"回答质量"。

直接跑：  python verify_batch3.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

# 机器可读结果行标记（纯 ASCII），供门禁解析；中文一旦进管道就可能变成 `�`
RESULT_MARKER = "SCML-VERIFY"

TMP_DIR = Path(tempfile.gettempdir()) / "scml_batch3_check"

# 故障注入：只给 tools/gate_selfcheck_batch3.py 用（CODING_STANDARDS §六.6）。
# 注入的都是"不抛异常、只会让行为悄悄变错"的那几类：
# 协议签名不一致、正文被思考内容顶掉、刚写的记忆没排除、空输入偷偷调 LLM。
_INJECTIONS = {
    # 让 DeepSeek 客户端少一个参数 —— 真实事故就是"每条回复都抛异常"，
    # 而 isinstance 看不出来（§六.4）
    "protocol": lambda: _inject_bad_signature(),
    # 让 mock 变成真后端：这会撞上"禁止联网"的探针，于是 mock 的零网络断言失效
    "mock_is_real": lambda: _inject_mock_is_real(),
    # 把空正文改用 reasoning_content 顶替 —— 正文和内心独白就混了
    "reasoning_as_content": lambda: _inject_reasoning_as_content(),
    # 检索时不排除本轮刚写的那条
    "no_exclude": lambda: _inject_no_exclude(),
    # 空输入也照样调 LLM（白花钱）
    "empty_calls_llm": lambda: _inject_empty_calls_llm(),
    # 把"高置信"门槛降到 0 —— 相当于关掉置信度分级
    "always_high_confidence": lambda: setattr(__import__("config"), "CONFIDENCE_HIGH_MIN", 0.0),
    # ★ 丢掉前缀缓存字段（退回"看不到省了多少钱"的状态）
    "drop_cache_fields": lambda: _inject_drop_cache_fields(),
    # ★ 助手自己的话被标成"用户之前说"（2026-10-19 真机首测的真缺陷）
    "speaker_label_wrong": lambda: _inject_speaker_label_wrong(),
}


def _inject_drop_cache_fields() -> None:
    """复现"缓存字段没被记"的旧状态：解析时丢掉缓存字段。

    为什么这条重要（用户 2026-10-16 关心成本）：
      SCML 原本**一个缓存字段都没记** —— 于是"固定前缀能不能省钱"
      在项目里**无法回答**。注入之后第 3b 节的断言应当变红。

    ⚠️ 别写 `llm.DeepSeekClient._parse.__func__` ——
    `_parse` 是 staticmethod，取到的是**普通函数**，没有 `__func__`，
    会 `AttributeError`（我踩过）。直接引用即可。
    """
    import llm

    original = llm.DeepSeekClient._parse

    def patched(data):
        response = original(data)
        # 旧行为：这两个字段根本不存在（取不到 → 永远是 0）
        response.cache_hit_tokens = 0
        response.cache_miss_tokens = 0
        return response

    llm.DeepSeekClient._parse = staticmethod(patched)

def _inject_speaker_label_wrong() -> None:
    """把助手自己的消息标成"用户之前说"（真机首测的缺陷原样复现）。"""
    from agent import prompts

    original = prompts._speaker_label

    def patched(memory):
        if str(memory.get("type") or "") == "assistant_msg":
            return "用户之前说："
        return original(memory)

    prompts._speaker_label = patched


_INJECTED = ""


def _inject_bad_signature() -> None:
    import llm

    def chat(self, messages):  # 少了 temperature / max_tokens
        raise NotImplementedError

    llm.DeepSeekClient.chat = chat


def _inject_mock_is_real() -> None:
    import llm

    llm.MockClient = llm.DeepSeekClient  # type: ignore[assignment]


def _inject_reasoning_as_content() -> None:
    import llm

    original = llm.DeepSeekClient._parse.__func__

    def patched(data):
        result = original(data)
        if not result.content and result.reasoning_content:
            result.content = result.reasoning_content
        return result

    llm.DeepSeekClient._parse = staticmethod(patched)


def _inject_no_exclude() -> None:
    from memory.retrieval import Retriever

    original = Retriever.retrieve

    def patched(self, query, top_k=None, include_archived=None, now=None, exclude_ids=None):
        return original(self, query, top_k=top_k, include_archived=include_archived,
                        now=now, exclude_ids=None)

    Retriever.retrieve = patched


def _inject_empty_calls_llm() -> None:
    from agent.graph import Nodes

    original = Nodes.respond

    def patched(self, state):
        if not (state.get("user_text") or "").strip():
            # 模拟"没挡空输入"：真去调一次 LLM
            self.llm.chat([{"role": "user", "content": ""}])
        return original(self, state)

    Nodes.respond = patched


def _apply_injection() -> str:
    """按环境变量 SCML_INJECT 注入一个错值。"""
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


# ⚠️ 必须在**模块导入时**就调用，不能等 main() 里再调。
# 原因：下面 `from llm import DeepSeekClient, MockClient` 这种 from-import
# 会在导入时就把对象绑到本模块的命名空间上，之后再改 llm 模块的属性，
# 本模块看到的还是老对象 —— 注入就白注了。
_INJECTED = _apply_injection()
if _INJECTED:
    print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

_passed = 0
_failed = 0
_failures: list[str] = []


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


def main() -> int:
    reset_tmp()

    import config
    from agent.graph import ConversationAgent, relative_time_text
    from agent.prompts import MEMORY_BLOCK_END, MEMORY_BLOCK_START
    from llm import (
        DeepSeekClient,
        LLMClient,
        MockClient,
        OllamaClient,
        _extract_echo_block,
        check_protocol_conformance,
        get_client,
    )
    from embedding import MockEmbedder
    from memory.memory_stream import MemoryStream
    from memory.retrieval import Retriever
    from store.log_store import LogStore

    # ------------------------------------------------------------ 1. 协议一致性
    section("1. LLM 客户端：协议与实现逐字一致（§六.4）")
    # 为什么不能只靠 isinstance：@runtime_checkable 只看方法在不在，不看签名。
    # 真实事故是一个缺失的参数让每条回复都抛异常、一条都发不出去。
    for name, client in (("mock", MockClient()), ("deepseek", DeepSeekClient()),
                         ("ollama", OllamaClient())):
        problems = check_protocol_conformance(client)
        check(f"{name} 客户端的签名与协议一致", not problems, f"；".join(problems))
        check(f"{name} 满足 LLMClient 协议（isinstance 兜底）", isinstance(client, LLMClient))

    check("未知后端报错并列出可选项",
          _raises_value_error(lambda: get_client("no_such_backend")))

    # 模型名必须跟着 config 的默认值，且**不能**是 config.py 源码字面量比对
    # （那样改了 config 签名而没同步会漏掉）
    check("DeepSeek 客户端默认模型 = config.LLM_MODEL",
          DeepSeekClient().model == config.LLM_MODEL,
          f"客户端 {DeepSeekClient().model} vs 配置 {config.LLM_MODEL}")
    check("默认模型是 deepseek-flash（不是已停用的 deepseek-chat）",
          config.LLM_MODEL == "deepseek-flash")

    # ------------------------------------------------------------ 2. mock 真的零网络
    section("2. mock 后端真的零网络调用（结构上保证，不靠自觉）")
    import urllib.request
    from unittest.mock import patch

    mock_client = MockClient()
    # 一旦有任何代码走到 urlopen，就抛 URLError —— 因为真实网络故障就是抛这个。
    with patch.object(urllib.request, "urlopen", side_effect=urllib.error.URLError("禁止联网")):
        try:
            response = mock_client.chat([{"role": "user", "content": "你好"}])
            net_ok = True
            detail = ""
        except Exception as exc:  # noqa: BLE001
            net_ok = False
            detail = f"{type(exc).__name__}: {exc}"
    check("mock 后端在 urlopen 被禁的情况下照常工作", net_ok, detail)
    if net_ok:
        check("mock 返回了内容且标明了后端", response.backend == "mock" and response.content)

    # 反向兜底：证明这个"禁止联网"的探针真的有效 —— 拿真后端试，它必须失败。
    # 否则上面的"通过"可能只是因为探针根本没生效（那才是真正的假绿）。
    with patch.object(urllib.request, "urlopen", side_effect=urllib.error.URLError("禁止联网")):
        probe_effective = _raises_runtime_error(
            lambda: DeepSeekClient(api_key="sk-fake").chat([{"role": "user", "content": "x"}])
        )
    check("同一探针下真后端确实会失败（证明探针有效，上面的通过不是假绿）", probe_effective)

    # ------------------------------------------------------------ 3. 回答里的思考内容
    section("3. deepseek-flash 的 reasoning_content 处理（实测坑）")
    parsed = DeepSeekClient._parse({
        "model": "deepseek-flash",
        "choices": [{"message": {"content": "", "reasoning_content": "我在思考"},
                     "finish_reason": "length"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    })
    check("思考内容单独放，不混进正文", parsed.content == "" and parsed.reasoning_content == "我在思考")
    check("能识别出「正文被思考内容挤空」这种情况", parsed.truncated_by_reasoning)
    check("token 统计正确", parsed.prompt_tokens == 10 and parsed.completion_tokens == 5
          and parsed.total_tokens == 15)

    parsed_ok = DeepSeekClient._parse({
        "choices": [{"message": {"content": "正式回答", "reasoning_content": "想了一下"},
                     "finish_reason": "stop"}],
    })
    check("有正文时不误判为被挤空", not parsed_ok.truncated_by_reasoning)
    check("max_tokens 默认给足（不给小值，否则正文会被思考内容吃掉）",
          config.LLM_MAX_TOKENS >= 512, f"实际 {config.LLM_MAX_TOKENS}")

    # ------------------------------------------------------------ 3b. 前缀缓存
    section("3b. ★ 前缀缓存：这是「省了多少钱」的唯一度量")

    # 为什么必须把它测住（用户 2026-10-16 关心成本）：
    #   命中缓存的那部分按**更低单价**计费 —— 所以"命中率"和 token 数同等重要。
    #   ⚠️ 在这之前 SCML **一个缓存字段都没记**，于是"固定前缀能不能省钱"
    #      在项目里**无法回答**（只能推断，而推断可能错）。
    #
    # 下面用的字段名与数字都来自**一次真实调用**的实测（2026-10-16）：
    #     第 1 次（冷）      hit=0       miss=14406
    #     第 2 次（同前缀）  hit=14208   miss=198
    cache_parsed = DeepSeekClient._parse({
        "model": "deepseek-flash",
        "choices": [{"message": {"content": "甲"}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 14406, "completion_tokens": 10, "total_tokens": 14416,
            "prompt_cache_hit_tokens": 14208, "prompt_cache_miss_tokens": 198,
            "prompt_tokens_details": {"cached_tokens": 14208},
        },
    })
    check("★ 从 usage 里取到 cache_hit_tokens",
          cache_parsed.cache_hit_tokens == 14208,
          f"实际 {cache_parsed.cache_hit_tokens}")
    check("★ 从 usage 里取到 cache_miss_tokens",
          cache_parsed.cache_miss_tokens == 198,
          f"实际 {cache_parsed.cache_miss_tokens}")
    check("★ 命中率算得对（14208/14406）",
          abs(cache_parsed.cache_hit_rate - 14208 / 14406) < 1e-9,
          f"实际 {cache_parsed.cache_hit_rate}")

    # 冷启动：全 miss
    cold = DeepSeekClient._parse({
        "choices": [{"message": {"content": "x"}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 1,
                  "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 100},
    })
    check("冷启动时命中率为 0（不是 1.0）", cold.cache_hit_rate == 0.0,
          f"实际 {cold.cache_hit_rate}")

    # 兼容：后端只给 prompt_tokens_details.cached_tokens 时也要能取到
    # （两个字段互为印证 —— 实测 14208 = 14208；缺一个时另一个顶上）
    only_details = DeepSeekClient._parse({
        "choices": [{"message": {"content": "x"}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 1,
                  "prompt_tokens_details": {"cached_tokens": 80}},
    })
    check("★ 只给 cached_tokens 时也能取到命中数（两个字段互为印证）",
          only_details.cache_hit_tokens == 80,
          f"实际 {only_details.cache_hit_tokens}")

    # 完全没有缓存字段时：不许崩、也不许假装命中
    no_cache = DeepSeekClient._parse({
        "choices": [{"message": {"content": "x"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 1},
    })
    check("后端不给缓存字段时：取 0 且命中率 0（不假装命中）",
          no_cache.cache_hit_tokens == 0 and no_cache.cache_miss_tokens == 0
          and no_cache.cache_hit_rate == 0.0)

    # 端到端：一轮对话后，指标里必须真的带上缓存字段
    #
    # ⚠️ 用 `ConversationAgent.turn()`（本文件已有的用法），不要用 `build_mind` ——
    #    那是 verify_interfaces 里的辅助函数，这里没有。
    # ⚠️ 嵌入器要**在这里自己建**：第 4 节的 `test_embedder` 定义在后面，
    #    直接引用会 `UnboundLocalError`（我踩过）。
    from embedding import MockEmbedder as _CacheEmbedder

    _cache_emb = _CacheEmbedder()
    cache_store = LogStore(TMP_DIR / "cache_metrics.db")
    cache_stream = MemoryStream(log_store=cache_store, embedder=_cache_emb)
    cache_agent = ConversationAgent(
        log_store=cache_store, memory_stream=cache_stream,
        retriever=Retriever(log_store=cache_store, embedder=_cache_emb),
        llm_client=MockClient(), session_id="session-cache",
    )
    cache_turn = cache_agent.turn("这一轮用来验证缓存字段有没有进指标")
    check("★ 一轮对话的 metrics 里有 cache_hit_tokens / cache_miss_tokens",
          {"cache_hit_tokens", "cache_miss_tokens"} <= set(cache_turn.metrics),
          f"实际字段 {sorted(cache_turn.metrics)}")
    check("★ 也有 cache_hit_rate（一眼能看省了多少）",
          "cache_hit_rate" in cache_turn.metrics)
    check("mock 后端没有缓存概念时取 0（不编造）",
          int(cache_turn.metrics.get("cache_hit_tokens") or 0) == 0
          and int(cache_turn.metrics.get("cache_miss_tokens") or 0) == 0,
          f"实际 hit={cache_turn.metrics.get('cache_hit_tokens')} "
          f"miss={cache_turn.metrics.get('cache_miss_tokens')}")

    # ------------------------------------------------------------ 4. 图闭环
    section("4. 闭环：对话 → 写记忆 → 检索 → 回答")
    store = LogStore(TMP_DIR / "store.db")
    mock = MockClient()
    # ⚠️ 显式钉住 mock 嵌入，**不要依赖 config 的默认值**。
    # 默认值已经改成 local（真模型）了，不钉住的话这个自检会去加载 500 MB 模型、
    # 每次跑多花几十秒，而且不再是"纯离线、秒级"。测试不该受默认值变化影响。
    test_embedder = MockEmbedder()
    stream = MemoryStream(log_store=store, embedder=test_embedder)
    retriever = Retriever(log_store=store, embedder=test_embedder)
    agent = ConversationAgent(
        log_store=store, memory_stream=stream, retriever=retriever,
        llm_client=mock, session_id="session-A",
    )

    turns = [
        "我叫示例用户，正在准备考试",
        "我某科较弱，尤其是某门课",
        "我决定每天晚上十点之后不再看新内容",
    ]
    results = [agent.turn(text) for text in turns]

    check("跑完了 3 轮以上对话", len(results) == 3)
    check("每轮都有回答", all(r.reply.strip() for r in results),
          f"空回答：{[i for i, r in enumerate(results) if not r.reply.strip()]}")
    check("3 轮对话写进了 3 条记忆", store.count() == 3, f"实际 {store.count()} 条")
    check("记忆类型正确", all(m["type"] == "user_msg" for m in store.query_recent(9)))
    check("记忆都带 session_id 且是同一个会话",
          all(m["session_id"] == "session-A" for m in store.query_recent(9)))
    check("每轮都返回了写入的记忆 id", all(len(r.memory_ids) == 1 for r in results))
    check("检索结果带三个分项与 layer",
          all({"relevance", "recency", "importance"} <= set(h) and h["layer"] == "log"
              for r in results for h in r.retrieved))

    # State 必须带 session_id（路线图批次 3 明确要求）
    check("State 里带 session_id", results[-1].state.get("session_id") == "session-A")
    check("State 里带 messages 且含本轮往返",
          len(results[-1].state.get("messages", [])) >= 2)
    check("State 里带 metrics", isinstance(results[-1].state.get("metrics"), dict))

    # ------------------------------------------------------------ 5. 记忆真的进了 prompt
    section("5. 检索到的记忆真的进了 prompt（不靠猜回答）")

    # 反向兜底 1：**第 1 轮**时库里什么都没有（本轮写的那条被排除掉了），
    # 所以必须明确说"没有记忆"，不能瞎编一段。
    first_system = next(m["content"] for m in mock.calls[0] if m["role"] == "system")
    check("第 1 轮（库里为空）prompt 明确说没有记忆（不编造）",
          "没有检索到相关的既往记忆" in first_system)
    check("第 1 轮记忆块确实为空", _extract_echo_block(first_system) == "")
    check("第 1 轮置信度判为 low（不知道就别装知道）",
          results[0].confidence == "low", f"实际 {results[0].confidence}")

    # 反向兜底 2：**第 2 轮**时库里已经有第 1 轮的话，所以必须检索得到
    second_system = next(m["content"] for m in mock.calls[1] if m["role"] == "system")
    check("第 2 轮 prompt 里有记忆块标记",
          MEMORY_BLOCK_START in second_system and MEMORY_BLOCK_END in second_system)
    check("记忆块解析得出来（自检依赖它，所以单独验一下）",
          _extract_echo_block(second_system) != "")
    check("第 1 轮说的话出现在第 2 轮的 prompt 里",
          "示例用户" in second_system or "考试" in second_system,
          "检索到的东西没进 prompt，说明检索或拼装那一步断了")
    check("记忆块里带了「多久以前」（近因信号要让人看得见）",
          "前" in second_system or "刚刚" in second_system)

    # 置信度分级：直接喂分数验三档边界（不绕图跑，边界才测得准）。
    # 注意**不用 mock 的哈希向量去验"高分必然不是 low"** —— 哈希向量与查询近似正交，
    # 相关度是随机小数（实测 0.06），那样测的是噪声，不是机制。
    nodes = agent.nodes
    check("置信度边界：0.70 → 高", nodes.grade_score(0.70) == "high")
    check("置信度边界：0.699 → 中", nodes.grade_score(0.699) == "mid")
    check("置信度边界：0.35 → 中", nodes.grade_score(0.35) == "mid")
    check("置信度边界：0.349 → 低", nodes.grade_score(0.349) == "low")
    check("置信度边界：0（无命中）→ 低", nodes.grade_score(0.0) == "low")
    check("L2 置信度用纯余弦阈值：0.6 → 高",
          nodes.grade_score(0.6, layer="condensed") == "high")
    check("L2 置信度用纯余弦阈值：0.4 → 中",
          nodes.grade_score(0.4, layer="condensed") == "mid")
    check("L2 置信度用纯余弦阈值：0.2 → 低",
          nodes.grade_score(0.2, layer="condensed") == "low")
    check("三档阈值来自配置而非硬编码",
          nodes.grade_score(config.CONFIDENCE_HIGH_MIN) == "high"
          and nodes.grade_score(config.DRILLDOWN_SCORE_THRESHOLD) == "mid")

    # 用一条**构造出高分**的记忆，验"高置信 → 不加任何提示语"。
    # 这里另开一个库，免得给主库塞进一条会把后面几条计数断言搅乱的数据。
    probe_store = LogStore(TMP_DIR / "probe.db")
    probe_store.add({"content": "构造的高分记忆", "type": "observation", "session_id": "session-A",
                     "importance": 1.0, "embedding": [1.0] + [0.0] * 255})
    probe = ConversationAgent(
        log_store=probe_store,
        memory_stream=MemoryStream(log_store=probe_store, embedder=_OneHotEmbedder()),
        retriever=Retriever(log_store=probe_store, embedder=_OneHotEmbedder()),
        llm_client=MockClient(), session_id="session-A",
    )
    probe_result = probe.turn("你还记得之前那条构造查询吗")
    top_score = probe_result.retrieved[0]["score"] if probe_result.retrieved else None
    check("顶层分数足够高时置信度判为高（≥0.7）",
          probe_result.confidence == "high",
          f"实际 {probe_result.confidence}，top1={top_score}")
    check("高置信时回答里不加任何提示语",
          "基于既往经验" not in probe_result.reply and "记得不清楚" not in probe_result.reply)

    # ---------------------------------------------------------------- 记忆来源标注
    # 2026-10-19 真机首测的真缺陷：助手自己的回答被检索出来后，
    # 提示词把它标成"用户以前说过这句话"，于是模型说"你刚说'蹭饭的来了'"。
    from agent import prompts as _prompts

    section_text = _prompts.build_memory_section([
        {"type": "user_msg", "content": "我叫示例用户", "when_text": "10 分钟前"},
        {"type": "assistant_msg", "content": "蹭饭的来了，有饭吗", "when_text": "9 分钟前"},
        {"type": "summary", "content": "他考试压力大", "when_text": "昨天"},
    ])
    check("★ 用户消息标成『用户之前说』",
          "用户之前说：我叫示例用户" in section_text, section_text)
    check("★★ 助手自己的消息标成『你（助手）之前说』",
          "你（助手）之前说：蹭饭的来了，有饭吗" in section_text, section_text)
    check("★★ 助手消息**不能**被标成用户说的",
          "用户之前说：蹭饭的来了" not in section_text, section_text)
    check("经验卡有其自己的来源标签（不是用户原话）",
          "（经验卡）：他考试压力大" in section_text, section_text)
    check("★★ 提示词明确要求区分『用户说』和『助手说』",
          "不要把" in section_text and "你自己" in section_text, section_text)

    # 反向：顶层分数不足时必须加提示语（否则置信度机制是个摆设）
    weak_store = LogStore(TMP_DIR / "weak.db")
    weak_store.add({"content": "低分记忆", "type": "observation", "session_id": "s",
                    "importance": 0.0, "embedding": [0.0] * 256})
    weak_agent = ConversationAgent(
        log_store=weak_store,
        memory_stream=MemoryStream(log_store=weak_store, embedder=_OneHotEmbedder()),
        retriever=Retriever(log_store=weak_store, embedder=_OneHotEmbedder()),
        llm_client=MockClient(), session_id="s",
    )
    weak_result = weak_agent.turn("构造查询")
    check("顶层分数不足时判为低置信", weak_result.confidence == "low",
          f"实际 {weak_result.confidence}")
    check("低置信时**默认不**在回复里显示提示语（2026-10-19 真机首测要求去掉）",
          "记得不清楚" not in weak_result.reply)

    # 但能力还在：打开开关就应该显示（否则"去掉"变成了"删掉机制"）。
    # ⚠️ 必须**新开一个库/agent**：复用 weak_agent 时，上一轮的回答已进了记忆，
    #    第二轮检索会捞到它，置信度可能变成 mid（提示语不是"记得不清楚"那句）。
    old_visible = config.CONFIDENCE_NOTE_VISIBLE
    config.CONFIDENCE_NOTE_VISIBLE = True
    try:
        visible_store = LogStore(TMP_DIR / "weak_visible.db")
        visible_store.add({"content": "低分记忆", "type": "observation", "session_id": "v",
                           "importance": 0.0, "embedding": [0.0] * 256})
        visible_agent = ConversationAgent(
            log_store=visible_store,
            memory_stream=MemoryStream(log_store=visible_store, embedder=_OneHotEmbedder()),
            retriever=Retriever(log_store=visible_store, embedder=_OneHotEmbedder()),
            llm_client=MockClient(), session_id="v",
        )
        visible_result = visible_agent.turn("构造查询")
        visible_note = any(
            text and text in visible_result.reply
            for text in ("基于既往经验", "记得不清楚")
        )
        check("打开 CONFIDENCE_NOTE_VISIBLE 后，低置信提示才出现",
              visible_result.confidence in {"mid", "low"} and visible_note,
              f"confidence={visible_result.confidence}, reply={visible_result.reply!r}")
    finally:
        config.CONFIDENCE_NOTE_VISIBLE = old_visible

    # ★ 专门验本轮写入的那条被排除掉了（这是修掉的一个真实缺陷）：
    #   不排除的话，"用户刚说的这句话"会以相关度 1.0 恒占榜首，
    #   还会被当成既往记忆注入 prompt。
    for index, result in enumerate(results, start=1):
        own_ids = set(result.memory_ids)
        hit_ids = {h["id"] for h in result.retrieved}
        check(f"第 {index} 轮的检索结果里没有本轮刚写入的那条",
              not (own_ids & hit_ids), f"撞上了 {own_ids & hit_ids}")

    last_system = next(m["content"] for m in mock.calls[-1] if m["role"] == "system")
    check("最后一轮的系统提示词里也没有本轮原话被当成记忆",
          "不再看新内容\n" not in last_system)
    check("检索结果都带 id（否则上面那条断言无从谈起）",
          all(h.get("id") for r in results for h in r.retrieved))

    # 直接单测 exclude_ids 这个参数本身
    check("exclude_ids 传空集合时等效于不排除",
          len(retriever.retrieve("示例用户 考试", top_k=9, exclude_ids=set())) == store.count())
    check("exclude_ids 能真的排除指定的 id",
          len(retriever.retrieve("示例用户 考试", top_k=9,
                                 exclude_ids=[m["id"] for m in store.query_recent(9)])) == 0)

    # ------------------------------------------------------------ 6. 会话隔离
    section("6. 两个会话分得开")
    agent_b = ConversationAgent(
        log_store=store,
        memory_stream=MemoryStream(log_store=store, embedder=test_embedder),
        retriever=Retriever(log_store=store, embedder=test_embedder),
        llm_client=MockClient(), session_id="session-B",
    )
    agent_b.turn("我是另一个人，我在学日语")
    check("会话 A 仍有 3 条", len(store.query_by_session("session-A", 99)) == 3)
    check("会话 B 有 1 条", len(store.query_by_session("session-B", 99)) == 1)
    check("总数 4 条", store.count() == 4)
    check("会话 B 的检索能同时看到 A 的记忆（记忆层是跨会话共享的，§3.1）",
          len(retriever.retrieve("示例用户 考试", top_k=9)) == 4)

    # ------------------------------------------------------------ 7. 可复现与健壮性
    section("7. 可复现性与健壮性")
    same_a = MockClient().chat([{"role": "user", "content": "同一句话"}]).content
    same_b = MockClient().chat([{"role": "user", "content": "同一句话"}]).content
    check("mock 回答可复现（同输入同输出）", same_a == same_b)

    check("相对时间说法正确（刚刚）", relative_time_text(_now_iso(), None) == "刚刚")
    check("时间戳为空时返回空串（不崩）", relative_time_text(None, None) == "")
    check("时间戳是垃圾时返回空串（不崩）", relative_time_text("不是时间", None) == "")

    # ⚠️ 分档曾经把"90 秒内"全叫"刚刚"，真后端实测时几分钟前的记忆也显示"刚刚"，
    #    把真实时间差抹掉了 —— 而这个字段存在的意义正是传达时间差。
    #    下面几条钉住分档，防止退回。
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz

    base = _dt(2026, 10, 14, 12, 0, 0, tzinfo=_tz.utc)
    check("30 秒前 → '30 秒前'（不能说'刚刚'，那会抹掉时间差）",
          relative_time_text((base - _td(seconds=30)).isoformat(), base) == "30 秒前",
          f"实际 {relative_time_text((base - _td(seconds=30)).isoformat(), base)}")
    check("5 分钟前 → '5 分钟前'",
          relative_time_text((base - _td(minutes=5)).isoformat(), base) == "5 分钟前",
          f"实际 {relative_time_text((base - _td(minutes=5)).isoformat(), base)}")
    check("3 小时前 → '3 小时前'",
          relative_time_text((base - _td(hours=3)).isoformat(), base) == "3 小时前")
    check("40 天前 → '1 个月前'",
          relative_time_text((base - _td(days=40)).isoformat(), base) == "1 个月前")
    check("只有真的几秒内才说'刚刚'",
          relative_time_text((base - _td(seconds=2)).isoformat(), base) == "刚刚")

    check("会话结束钩子是占位、但要说清为什么",
          "M2" in agent.on_session_end()["reason"])
    check("会话结束钩子不谎称做了巩固", agent.on_session_end()["consolidated"] is False)

    check("空输入不写记忆也不崩",
          agent.turn("").memory_ids == [] and store.count() == 4)
    check("空输入时不调 LLM（省一次钱）", len(mock.calls) == 3, f"实际调了 {len(mock.calls)} 次")

    # 指标字段齐全（§7 的六个字段在批次 4 才全，这里先看已有的）
    metrics = results[-1].metrics
    check("指标里有 retrieval_ms / latency_ms / llm_calls / token_usage",
          {"retrieval_ms", "latency_ms", "llm_calls", "token_usage"} <= set(metrics))
    check("指标里有 top1_score / topk_mean_score",
          {"top1_score", "topk_mean_score"} <= set(metrics))

    # ------------------------------------------------------------ 8. 开关不破坏数据
    section("8. 开关切换不破坏数据（CODING_STANDARDS §二.3）")
    config.FEATURE_CONFIDENCE = False
    try:
        no_conf_agent = ConversationAgent(
            log_store=store,
            memory_stream=MemoryStream(log_store=store, embedder=test_embedder),
            retriever=Retriever(log_store=store, embedder=test_embedder),
            llm_client=MockClient(), session_id="session-C",
        )
        r = no_conf_agent.turn("关掉置信度分级后再问一句")
        check("关掉 FEATURE_CONFIDENCE 后仍能正常回答", bool(r.reply.strip()))
        check("关掉后置信度恒为 high（不加任何提示）", r.confidence == "high")
        check("关掉后数据没被删（反而多了一条）", store.count() == 5, f"实际 {store.count()}")
    finally:
        config.FEATURE_CONFIDENCE = True

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 1 if _failed else 0


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _raises_value_error(fn) -> bool:
    try:
        fn()
    except ValueError:
        return True
    except Exception:
        return False
    return False


def _raises_runtime_error(fn) -> bool:
    try:
        fn()
    except RuntimeError:
        return True
    except Exception:
        return False
    return False


class _OneHotEmbedder:
    """测试替身：任何输入都返回 [1, 0, 0, ...]。

    用途：构造一个**已知分数**的场景来验置信度分级。
    和库里那条 `embedding=[1,0,0,...]` 的记忆相关度正好是 1.0，
    顶层分数就是 0.5·1 + 0.3·1 + 0.2·1 = 1.0，稳稳落在"高置信"那一档。

    为什么不用 mock 的哈希向量来测这个：哈希向量与查询近似正交（实测相关度 0.06），
    分数主要由近因项决定，测出来的是噪声，不是分级逻辑。
    """

    name = "one_hot"

    def __init__(self, dim: int = 256) -> None:
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        return [1.0] + [0.0] * (self.dim - 1)

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self.embed(t) for t in texts]


if __name__ == "__main__":
    sys.exit(main())
