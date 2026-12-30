"""`Mind` 协议的具体实现：把 M1 的零件包成一个宿主可直接用的对象。

它做的事**只是编排**，不重复实现任何机制：
    remember  → memory_stream.write
    recall    → retrieval.retrieve_layered（L2 优先，分层检索）
    answer    → agent.graph（LangGraph：remember → retrieve → respond）+ 把回答也写回记忆
    on_session_end → 占位（M2 填"窗口内提取"）
    open_context   → 占位（M2 填浓缩画像）

这样宿主拿到的是一个**不依赖任何 Agent 框架细节**的对象（设计原则 1）。

⚠️ **P0-3 的教训（2026-10-15 外部审查抓出，我复核成立，已修）**：
本文件早先建 `Retriever` 时**没有传 `condensed_store`**，后果是：
    · 主路径从没调用过 `retrieve_layered()` → **L2 检索是死代码**
    · `recall()` / `answer()` 都走裸 `retrieve()` → 只查日志层
    · 连带"横向展开""原理举例注入"的上游数据也没有 → 一起是死代码

结果是**用户要求的"L2 优先检索"根本不成立**，而门禁全绿 ——
因为每个模块的自测都通过，**没有一条断言跨过"主路径到底走了哪条检索"这条接缝**。
所以本文件的 `condensed_store` 是**必须**有的，不是可选装饰。
"""

from __future__ import annotations

import pathlib
from typing import Any

import config
from agent import prompts
from agent.graph import ConversationAgent, relative_time_text
from memory.consolidator import Consolidator
from memory.memory_stream import MemoryStream
from memory.mind import Answer, MemoryContext, RecallHit
from memory.retrieval import Retriever
from store.condensed_store import CondensedStore
from store.log_store import LogStore


class ScmlMind:
    """SCML 记忆层。实现 `memory/mind.py` 的 Mind 协议。"""

    name = "scml"

    def __init__(
        self,
        log_store: LogStore | None = None,
        memory_stream: MemoryStream | None = None,
        retriever: Retriever | None = None,
        llm_client=None,
        condensed_store: CondensedStore | None = None,
        shared_condensed_store=None,
        candidate_store=None,
        message_store=None,
        persona: str | None = None,
        extra_prompt: str = "",
    ) -> None:
        self.log_store = log_store or LogStore()
        self.memory_stream = memory_stream or MemoryStream(log_store=self.log_store)
        # 浓缩层与日志层**同库不同表**（规格 §5.3 注：物理上仍只有两级存储）。
        # 不传时按 LogStore 的库路径建 —— 测试传临时库时两层自动落在同一个临时库里，
        # 不会污染生产库（这一点很重要：早先测试直接用 config.LOG_DB_PATH 写过生产库）。
        if condensed_store is None:
            db_path = getattr(self.log_store, "db_path", None)
            condensed_store = CondensedStore(db_path) if db_path else CondensedStore()
        self.condensed_store = condensed_store
        # 共享基类库（只读）；TenantRouter 会让所有用户指向同一个共享库。
        self.shared_condensed_store = shared_condensed_store
        # ★ P1-11：原理候选的持久化位置。同库不同表（与上面同一个理由）。
        #   不建它的话，"待人工确认的原理候选"就只活在内存里、跑完即丢。
        if candidate_store is None:
            from store.principle_store import PrincipleCandidateStore

            db_path = getattr(self.log_store, "db_path", None)
            candidate_store = (
                PrincipleCandidateStore(db_path) if db_path
                else PrincipleCandidateStore()
            )
        self.candidate_store = candidate_store

        if retriever is None:
            # ⚠️ 必须把 condensed_store 传进去 —— 不传就是 P0-3（L2 检索变死代码）。
            retriever = Retriever(
                log_store=self.log_store,
                embedder=self.memory_stream.embedder,
                condensed_store=self.condensed_store,
                shared_condensed_store=shared_condensed_store,
            )
        self.retriever = retriever
        self.llm = llm_client
        # 一个 agent 实例服务多个会话：每次 answer() 显式传 session_id 与 history，
        # 所以实例可以复用（这样嵌入模型只加载一次 —— 见 巩固与并发架构.md 第三节）
        self.agent = ConversationAgent(
            log_store=self.log_store,
            memory_stream=self.memory_stream,
            retriever=self.retriever,
            llm_client=llm_client,
            condensed_store=self.condensed_store,
        )
        # ★ P1-11 接缝：**巩固器在这里装配**。
        #
        # ⚠️ 这里修的是一个"模块存在但主程序不用"的缺陷（和 P0-3 同一类）：
        #    之前 `candidate_store` 在 `ScmlMind` 里被创建，**但从来没被用过** ——
        #    而 `Consolidator` 在生产代码里**一处都没被构造过**
        #    → 原理候选表**永远是空的**，那套"待人工确认"的治理闭环是死的。
        #
        #    所以装配放在这里：巩固器拿到**同一个** `candidate_store`
        #    （不是各建一个靠"碰巧指向同一个库文件"才通——那是隐式耦合，不是接线）。
        self.consolidator = Consolidator(
            log_store=self.log_store,
            condensed_store=self.condensed_store,
            embedder=self.memory_stream.embedder,
            llm_client=llm_client,
            candidate_store=self.candidate_store,
        )
        # ★ 对话内压缩（2026-10-23）：同库两张表；页面由已有 L2 卡生成，
        # 不额外调 LLM。主进程只读已就绪页。
        from memory.compression import ContextCompressor
        from store.compression_store import CompressionStore

        db_path = getattr(self.log_store, "db_path", None)
        self.compression_store = CompressionStore(db_path)
        self.compressor = ContextCompressor(
            log_store=self.log_store,
            condensed_store=self.condensed_store,
            compression_store=self.compression_store,
            embedder=self.memory_stream.embedder,
        )
        # ★ 跨会话时间线（2026-10-23）：L2 卡按真实发生时间排一条线。
        from memory.timeline import Timeline
        from store.timeline_store import TimelineStore

        self.timeline_store = TimelineStore(db_path)
        self.timeline = Timeline(
            log_store=self.log_store,
            condensed_store=self.condensed_store,
            timeline_store=self.timeline_store,
        )
        # ★ 工作集/图展开（2026-10-25，用户拍板的"乙"）：
        #   消息与话题线也归记忆层持有，于是"回顾型问题摊开工作集"能在层内完成，
        #   宿主只需多告诉它一个 chat_id —— 渲染留在记忆层，
        #   派生数据仍由 `Nodes.respond` 作为**带边界的数据块**注入（审计 P0-2）。
        self.message_store = message_store
        # ★ 按用户覆盖（2026-10-27）：人格名 + 管理页面手写的补充要求。
        #   每个租户一个 ScmlMind 实例，所以这里存的就是"这个用户"的设置。
        self.persona = persona
        self.extra_prompt = str(extra_prompt or "")

    # ------------------------------------------------------------ remember
    def remember(
        self,
        text: str,
        *,
        session_id: str,
        kind: str = "user_msg",
        domain: str | None = None,
        importance: float | None = None,
    ) -> str:
        if not (text or "").strip():
            raise ValueError("要记的内容是空的")
        return self.memory_stream.write(
            text,
            kind,
            session_id=session_id,
            domain=domain,
            importance=importance,
        )

    # ------------------------------------------------------------ recall
    def recall(
        self,
        query: str,
        *,
        session_id: str | None = None,
        top_k: int | None = None,
        exclude_ids: set[str] | list[str] | None = None,
    ) -> list[RecallHit]:
        """检索记忆。走**分层检索**（L2 优先 → 分数不足才下钻 L0）。

        为什么这里必须是 `retrieve_layered` 而不是 `retrieve`：
        用户的核心要求是"**优先从经验层开始检索**"，而裸 `retrieve()` 只查日志层 ——
        用它就等于把 L2 整个跳过了（这正是 P0-3）。
        两者返回形状不同：`retrieve()` 返回 list，`retrieve_layered()` 返回
        `{"hits": [...], "layer": ..., "drilldown": ..., "principle": ...}`。

        ⚠️ 签名**必须与 `memory/mind.py` 的协议逐字一致**（`check_mind_conformance` 会查）。
        我第一版在这里加了个 `query_domain` 参数，`verify_interfaces` 立刻报
        "recall 参数不一致" —— 那个报错是对的：`Mind` 是**唯一对外接口**，
        为了让内部方便去加参数，就是"接线接错层"（P0-3 的同一类错误）。
        领域的推断放在内部做，不外泄成接口参数。
        """
        # 领域门控（§6.1）：判不出来就不启用（缺 domain 的记录本就不降权）。
        # 这里**不传 llm_client** —— recall 是轻量召回，不该为一次召回付 LLM 的钱；
        # 规则推断足够，判断不出来时门控自动关掉（保守放行）。
        from memory import domain as domain_mod

        query_domain, _how = domain_mod.infer_domain(query)

        result = self.retriever.retrieve_layered(
            query,
            top_k=top_k,
            exclude_ids=exclude_ids,
            query_domain=query_domain,
        )
        rows = result.get("hits") or []
        return [
            RecallHit(
                content=(row.get("content") or ""),
                score=float(row.get("score") or 0.0),
                when_text=relative_time_text(row.get("timestamp")),
                layer=str(row.get("layer") or "log"),
                memory_id=str(row.get("id") or ""),
            )
            for row in rows
        ]

    # ------------------------------------------------------------ answer
    def recent_history(
        self, session_id: str, limit: int = 6, thread_id: str | None = None
    ) -> list[dict[str, str]]:
        """从 L0 重建最近原文；进程重启/按话题线取上下文时用。

        `thread_id` 非空时**优先只取这条线的消息**，而且是**跨 session** 取的：
        Session 只是上下文 epoch（"这段对话从哪天开始"），它不限制 Thread。
        老数据（这一列还是空的那批）取不到线时退回整个 session，不让历史直接消失。

        两个细节值得记：

        * 取的是这条线**最近** `limit` 条，不是最早 —— 旧实现先按时间升序
          取 1000 条再切尾巴，线一长，进 prompt 的就成了"很久以前"，
          而且**不报错**（2026-10-25 修）。
        * `types` 过滤下沉到 SQL：否则最近 24 条会被 `reflection` 这类
          非对话行占掉名额，用户觉得"它怎么不记得刚才的话"。
        """
        limit = int(limit)
        if limit <= 0:
            return []
        want_types = ("user_msg", "assistant_msg")
        try:
            if thread_id:
                records = self.log_store.query_by_thread(
                    str(thread_id), limit, types=want_types
                )
                if not records:
                    records = self.log_store.query_by_session(session_id, 1000)
            else:
                records = self.log_store.query_by_session(session_id, 1000)
        except Exception:  # noqa: BLE001
            return []
        if thread_id:
            tagged = [
                r for r in records
                if str((r.get("meta") or {}).get("thread_id") or "") == str(thread_id)
            ]
            if tagged:
                records = tagged
        out: list[dict[str, str]] = []
        for record in records:
            kind = str(record.get("type") or "")
            content = str(record.get("content") or "").strip()
            if not content:
                continue
            if kind == "user_msg":
                out.append({"role": "user", "content": content})
            elif kind == "assistant_msg":
                out.append({"role": "assistant", "content": content})
        return out[-limit:]

    def answer(
        self,
        text: str,
        *,
        session_id: str,
        history: list[dict[str, str]] | None = None,
        recall_top_k: int | None = None,
        thread_id: str | None = None,
        chat_id: str | None = None,
    ) -> Answer:
        """一轮对话：写记忆 → 召回 → 生成回答 → 把回答也写回记忆。

        为什么回答也要写回记忆：助手说过的话是**上下文的一部分**。
        不写回去，下次再问同一个问题时它不知道自己上次答过什么，
        会出现自我矛盾（而用户对矛盾极其敏感 —— 见 用户习惯手册.md C3）。

        `recall_top_k`：本轮检索取几条。**请求级参数，透传进 state，不碰全局 config**（P1-5）。
        """
        # P1-5 之前这里是"临时改 config.RETRIEVAL_TOP_K、finally 恢复"。
        # 那个写法在并发下是错的（两个请求互相覆盖，恢复时还可能写回别人的值）。
        # 现在只是把值传给 `_run_turn` → 进 state → 由 `Nodes.retrieve` 读取。
        import time as _time
        import uuid as _uuid

        trace_id = _uuid.uuid4().hex[:16]
        started_at = _time.time()
        try:
            result = self._run_turn(
                text, session_id, history, recall_top_k=recall_top_k,
                thread_id=thread_id, chat_id=chat_id,
            )
        except Exception as exc:
            # ★ 失败也要留痕（管理页面要能看出停在哪一步），然后把异常照旧抛出去
            # 失败时也要记下"用户实际会看到什么"，否则控制台只显示空回复，
            # 看不出当时到底有没有兜底（2026-11-03 实测：用户以为机器人闹情绪）。
            from agent.prompts import FAILURE_REPLY

            self._write_trace(
                trace_id, chat_id or "", session_id,
                started_at=started_at, status="error", stage="answer",
                error=f"{type(exc).__name__}: {exc}",
                input_text=text, thread_id=thread_id or "",
                reply_text=FAILURE_REPLY,
            )
            raise

        # 把助手回答也写进日志层（kind=assistant_msg）
        #
        # ⚠️ 入库前必须**清洗**，不能写原文（独立复验报告提出的观察，我复核后确认）：
        #    回复里混着内部分隔标记和**置信度标注**（"（我在这件事上记得不清楚…）"）。
        #    标注是**给用户看的诚实性提示**，不是助手"说过的话" ——
        #    存进去之后下一轮会被检索出来，显示成"你之前说过…"，荒谬。
        #
        # 注意：**用户看到的回复不变**（`result.reply` 原样返回），
        #       只有存进记忆的那一份被清洗。两件事分开。
        reply_ids: list[str] = []
        retrieved_texts = [str(row.get("content") or "") for row in result.retrieved]
        storable = prompts.clean_reply_for_memory(result.reply, retrieved_texts)
        if storable:
            reply_ids.append(
                self.memory_stream.write(
                    storable, "assistant_msg", session_id=session_id,
                    extra={"thread_id": thread_id} if thread_id else None,
                )
            )

        self._write_trace(
            trace_id, chat_id or "", session_id,
            started_at=started_at, status="ok", stage="",
            input_text=text, reply_text=result.reply,
            thread_id=str(result.state.get("thread_id") or thread_id or ""),
            answer_state=result.state, metrics=result.metrics,
            retrieved=list(result.retrieved),
        )
        hits = [
            RecallHit(
                content=(row.get("content") or ""),
                score=float(row.get("score") or 0.0),
                when_text=str(row.get("when_text") or ""),
                layer=str(row.get("layer") or "log"),
                memory_id=str(row.get("id") or ""),
            )
            for row in result.retrieved
        ]

        return Answer(
            reply=result.reply,
            session_id=session_id,
            hits=hits,
            confidence=result.confidence,
            memory_ids=[*result.memory_ids, *reply_ids],
            metrics=result.metrics,
            # 逐轮追踪：把"当时发给模型的 messages / 检索分解 / 人格"一起交出去
            prompt_messages=list(result.state.get("prompt_messages") or []),
            retrieved_raw=list(result.retrieved),
            persona=str(self.persona or ""),
            extra_prompt=str(self.extra_prompt or ""),
            working_set_block=str(result.state.get("working_set_block") or ""),
            trace_id=trace_id,
        )

    # ------------------------------------------------------------ 用户画像
    #
    # 2026-10-27：画像（关于这个人的事实）和常驻规则（指令）分开存、分开注入。
    # 这里只做一件事：把"这个人的画像"渲染成一段受预算约束的文本。
    # 读不出来就不注入（**绝不因为画像坏了影响回答**）。

    def _profile_section(self, chat_id: str) -> str:
        if not chat_id:
            return ""
        try:
            from store.profile_store import ProfileStore

            return ProfileStore().render(chat_id)
        except Exception:  # noqa: BLE001
            return ""

    # ------------------------------------------------------------ 逐轮追踪
    #
    # 记录放在**记忆层**（不是宿主）：`verify_interfaces` 有一条硬约束
    # "宿主不该知道存储实现"，追踪落盘属于存储。
    # 分工：生成结束先记一条（状态/耗时/prompt/检索/配置）；宿主发完回复后
    # 调 `note_sent()` 补"实际发出了哪几个气泡"。

    def _trace_store(self):
        if not bool(getattr(config, "TURN_TRACE_ENABLED", True)):
            return None
        if getattr(self, "_traces", None) is not None:
            return self._traces
        try:
            from store.trace_store import TraceStore

            db_path = getattr(self.log_store, "db_path", None)
            # ⚠️ 必须是真实路径。测试里常用 MagicMock 当 log_store，
            #    它的 `db_path` 也是个 Mock —— 直接传给 `Path()` 会在工作目录里
            #    造出一个 `MagicMock/` 目录（踩过：根目录多出 9 个 .db）。
            if not isinstance(db_path, (str, pathlib.Path)) or not str(db_path):
                return None
            self._traces = TraceStore(db_path)
            return self._traces
        except Exception:  # noqa: BLE001 —— 追踪坏了不能影响回答
            return None

    def _write_trace(self, trace_id: str, chat_id: str, session_id: str, *,
                     started_at: float, status: str, stage: str = "",
                     error: str = "", input_text: str = "", reply_text: str = "",
                     thread_id: str = "", answer_state: dict | None = None,
                     metrics: dict | None = None,
                     retrieved: list | None = None) -> None:
        """落一条 trace。**永不抛异常**（旁路失败只影响诊断，不影响回答）。"""
        store = self._trace_store()
        if store is None:
            return
        try:
            import time as _time

            state = dict(answer_state or {})
            metrics = dict(metrics or {})
            usage = dict(metrics.get("token_usage") or {})
            summary = {
                "session_id": session_id,
                "thread_id": thread_id,
                "status": status,
                "stage": stage,
                "error": error,
                "input_text": input_text,
                "reply_text": reply_text,
                "latency_ms": round((_time.time() - started_at) * 1000, 1),
                "llm_calls": int(metrics.get("llm_calls") or 0),
                "prompt_tokens": int(usage.get("prompt") or 0),
                "completion_tokens": int(usage.get("completion") or 0),
                "cache_hit_tokens": int(metrics.get("cache_hit_tokens") or 0),
                "cache_miss_tokens": int(metrics.get("cache_miss_tokens") or 0),
                "confidence": str(state.get("confidence") or ""),
                "source_layer": str(metrics.get("source_layer") or ""),
                "memory_route": str(metrics.get("memory_route") or ""),
                "memory_route_reason": str(metrics.get("memory_route_reason") or ""),
                "persona": str(self.persona or ""),
                "extra_prompt": str(self.extra_prompt or ""),
                "git_version": _short_git_version(),
            }
            blobs = {
                "prompt": list(state.get("prompt_messages") or []),
                "retrieval": list(retrieved or []),
                "working_set": str(state.get("working_set_block") or ""),
                "config": _safe_config(),
                "trim": {"reply_len": len(reply_text or "")},
                "bubbles": [],
                # 这一轮调了哪些工具（页面"这一轮发生了什么"要用）
                "tools": list(state.get("tool_calls") or []),
            }
            store.record(trace_id, chat_id, summary=summary, blobs=blobs)
        except Exception:  # noqa: BLE001
            pass

    def note_sent(self, trace_id: str, bubbles: list[str] | None = None, *,
                  status: str = "ok", stage: str = "") -> bool:
        """宿主发完回复后补"实际发出了什么"。永不抛。"""
        store = self._trace_store()
        if store is None or not trace_id:
            return False
        try:
            return store.update_send(
                str(trace_id), bubbles=list(bubbles or []),
                status=status, stage=stage,
            )
        except Exception:  # noqa: BLE001
            return False

    def _run_turn(
        self,
        text: str,
        session_id: str,
        history,
        *,
        recall_top_k: int | None = None,
        thread_id: str | None = None,
        chat_id: str | None = None,
    ):
        """跑一轮图。history 由宿主提供（宿主自己存会话历史，记忆层不替它管）。

        `recall_top_k` 放进 state（请求级），**不改全局 config**（P1-5）。
        """
        state = {
            "session_id": session_id,
            "thread_id": thread_id or "",
            "chat_id": chat_id or "",
            # 按用户覆盖：没有就用全局默认（prompts 里会回落到 config.SCML_PERSONA）
            "persona": str(self.persona or ""),
            "extra_prompt": self.extra_prompt,
            # ★ 用户画像（事实）：每轮按预算渲染一次（很便宜：一次小表查询）
            "profile_section": self._profile_section(chat_id or ""),
            # 工具按用户定制：这一轮用"这个 chat"的启用列表
            "tools_user": chat_id or "",
            "user_text": text,
            "messages": list(history or []),
            "metrics": {},
            "session_ended": False,
            "retrieval_top_k": recall_top_k,
        }
        # 审计 P0-3：用一个 Context Plan 决定所有历史渠道，
        # 不能只让 route 短路向量检索、压缩页却照旧注入。
        try:
            from memory.routing import context_plan

            plan = context_plan(text)
            state["metrics"]["context_plan"] = plan
        except Exception:  # noqa: BLE001
            plan = {"compressed_page": True}

        # 只注入已就绪、连续覆盖的压缩页；自足问题连压缩页都不带。
        if getattr(config, "COMPRESSION_ENABLED", True) and plan.get("compressed_page", True):
            try:
                compressed = self.compressor.build_context(session_id)
            except Exception:  # noqa: BLE001 —— 压缩读取失败退回原文
                compressed = {"block": "", "covered_upto": 0, "pages": 0, "ready": False}
            if compressed.get("ready") and compressed.get("block"):
                state["compressed_context"] = compressed["block"]
                state["metrics"]["compressed_context_pages"] = int(compressed.get("pages") or 0)
                state["metrics"]["compressed_covered_upto"] = int(
                    compressed.get("covered_upto") or 0
                )
        # 只有“上次/之前/最近”这类连续性问题才带时间线。
        try:
            from memory.timeline import is_continuity_query

            if getattr(config, "TIMELINE_ENABLED", True) and is_continuity_query(text):
                timeline = self.timeline.block()
                if timeline.get("block"):
                    state["timeline_context"] = timeline["block"]
                    state["metrics"]["timeline_events"] = int(timeline.get("events") or 0)
        except Exception:  # noqa: BLE001
            pass

        # ★ 回顾型问题（"我这几天是不是有点乱"）：摊开**工作集**。
        #
        # 为什么在这里判、在这里拼：用户 2026-10-25 拍板的"乙"方案 ——
        # 消息/线那份数据归记忆层持有，所以"哪些线在圈内、圈内取哪几个点"
        # 全在层内决定；宿主只多告诉它一个 chat_id。
        #
        # ⚠️ 取点靠**步长**，不靠时间（时间的半衰期被 GPT 否决过，见
        #    `决策记录.md` 37.2 + `memory/working_set.py` 的说明）。
        # ⚠️ 拼出来的这段是**派生数据**，交给 `Nodes.respond` 当带边界的数据块注入，
        #    不能当 system 指令（审计 P0-2）。
        if self.message_store is not None and chat_id:
            try:
                from memory.working_set import (
                    build_working_set, is_review_query, render_working_set,
                )

                threads = self.message_store.list_threads(chat_id)
                known = [
                    str(entity)
                    for thread in threads
                    for entity in (thread.get("entities") or [])
                ]
                if threads and is_review_query(text, known=known):
                    block = render_working_set(
                        build_working_set(self.message_store, chat_id)
                    )
                    if block:
                        state["working_set_block"] = block
                        state["metrics"]["working_set_lines"] = block.count("\n") + 1
                        state["metrics"]["working_set_threads"] = len(threads)
            except Exception as exc:  # noqa: BLE001 —— 补充材料失败不影响回答
                state["metrics"]["working_set_error"] = f"{type(exc).__name__}: {exc}"

        import time

        started = time.perf_counter()
        final = self.agent.graph.invoke(state)
        metrics = dict(final.get("metrics") or {})
        metrics["total_ms"] = round((time.perf_counter() - started) * 1000.0, 2)

        from agent.graph import TurnResult

        # T2.5：检索命中 = 这条 L2 卡"还在被用"，刷新 last_validated、α 回到 1。
        # 注意用 `retrieved_condensed_ids`，不能用 `memory_ids` ——
        # 后者是本轮新写入的 L0 原话 ID（2026-10-20 审计抓到的接线错误）。
        if getattr(config, "DENOISE_ALPHA_ENABLED", True):
            from memory.retrieval import split_scoped_ref

            for condensed_ref in final.get("retrieved_condensed_ids") or []:
                scope, raw_id = split_scoped_ref(str(condensed_ref))
                store = (
                    self.shared_condensed_store
                    if scope == "shared" else self.condensed_store
                )
                touch = getattr(store, "touch_usage", None) if store is not None else None
                if touch is None:
                    continue
                try:
                    touch(raw_id)
                except Exception:  # noqa: BLE001 —— 维护动作不影响回答
                    pass

        return TurnResult(
            session_id=session_id,
            user_text=text,
            reply=final.get("reply", ""),
            retrieved=final.get("retrieved") or [],
            source_layer=final.get("source_layer", "log"),
            confidence=final.get("confidence", "high"),
            memory_ids=final.get("memory_ids") or [],
            metrics=metrics,
            state=dict(final),
        )

    # ------------------------------------------------------------ 生命周期钩子
    def consolidate_once(self, *, session_id: str | None = None):
        """手动跑一次巩固（把未巩固的材料提炼成经验卡 + 记原理候选）。

        ★ P1-11 接缝：这个方法存在，才说明"巩固真的被接上了"。
        之前 `Consolidator` 在生产代码里**一处都没被构造过** ——
        所以原理候选表永远是空的，那套"待人工确认"的治理闭环是死的
        （和 P0-3「L2 检索变死代码」是同一类错误：模块存在但主程序不用）。

        返回 `ConsolidationReport`（可以直接 `.lines()` 打印给用户看）。
        """
        if session_id:
            report = self.consolidator.consolidate_window(session_id)
            self.compress_once(session_id)
            if getattr(config, "TIMELINE_ENABLED", True):
                try:
                    self.timeline.refresh()
                except Exception:  # noqa: BLE001 —— 时间线失败不影响对话
                    pass
            return report
        return self.consolidator.consolidate_recent()

    def compress_once(self, session_id: str):
        """把较早的会话压成上下文页（复用已有 L2 卡，不额外调 LLM）。"""
        from memory.compression import CompressionReport

        if not getattr(config, "COMPRESSION_ENABLED", True):
            return CompressionReport(
                session_id=session_id, reason="压缩已关闭（COMPRESSION_ENABLED=0）"
            )
        try:
            return self.compressor.compress_session(session_id)
        except Exception as exc:  # noqa: BLE001 —— 压缩失败不影响对话
            return CompressionReport(
                session_id=session_id,
                reason=f"压缩失败（已吞掉）：{type(exc).__name__}: {exc}",
            )

    def maintain_alpha(self) -> int:
        """T2.5：按"多久没被验证"衰减 L2 的 α；返回被更新的条数。

        只在会话结束/空闲巩固时跑，不放在每轮回答里：
        检索是热路径，衰减是维护动作；而且 α 只影响"排序权重"，
        不需要每条消息都精确到秒。
        """
        if not getattr(config, "DENOISE_ALPHA_ENABLED", True):
            return 0
        try:
            return self.condensed_store.apply_alpha_decay()
        except Exception:  # noqa: BLE001 —— 维护失败不能影响对话/巩固
            return 0

    def consolidate_clusters_once(self, *, mark: bool = True, backend: str = "auto"):
        """T2.2：手动跑一次**跨会话聚类**巩固。

        和 `consolidate_once` 的区别：它不看会话边界，按语义把不同会话里
        相似的未巩固记录聚成簇，再按簇提取。返回同一个 `ConsolidationReport`。

        ⚠️ 当前是**手动入口**，没有挂到定时调度上。原因：
        窗口内提取（会话结束/空闲）会先把 pending 标记掉；如果自动先跑聚类，
        可能把另一个**还在聊**的会话的半段材料提前总结。这个取舍要单独决定。
        """
        return self.consolidator.consolidate_cross_session(mark=mark, backend=backend)

    def pending_candidates(self, limit: int = 50) -> list[dict]:
        """列出**待确认**的原理候选（按出现次数降序）。

        ★ 这是 P1-11 治理闭环的"入口"。
        `propose()` 负责往里写（巩固时自动），这里负责**看得见**。
        没有这个入口的话，候选写进去了也没人知道（等于没有治理闭环）。

        ⚠️ 注意它是**给你自己偶尔翻一下**用的，**不是用户流程里的一步** ——
        所以它不弹窗、不问问题、也不需要用户回答任何东西。
        """
        return self.candidate_store.pending(limit=limit)

    def on_session_end(self, *, session_id: str) -> dict[str, Any]:
        """会话结束钩子。

        ## ⚠️ 契约（**已修正，之前写错了**）

        外部审查（2026-10-16）指出：这个 docstring 原来同时写了两条**互相矛盾**的契约 ——
        既写"**不许阻塞**"，又在下面承认"**会花几秒到几十秒**"，
        然后用"现实折中"糊过去。**不能靠注释同时维持两个相反的契约。**

        现在明确成两条，不再含糊：

        | 契约 | 状态 |
        |---|---|
        | **不抛异常** | ✅ **真的成立**（下面 try/except 吞掉并如实返回） |
        | **不阻塞** | ❌ **不成立** —— 实现是**同步**的 |

        **本方法会同步跑完巩固**（要调 LLM），**耗时几秒到几十秒**。
        这是**已知妥协**，不是"设计如此"。

        **为什么先承认同步、而不改成入队**：
        入队方案（只投递任务后立即返回、由 worker 跑）才真正不阻塞，
        但它**依赖任务调度**，而调度**还没接**（`进度台账` T2.8）。
        在调度接上之前，任何"立刻返回"的写法都只是把阻塞挪到别处
        （队列没人消费 = 任务永远不会被巩固，比阻塞更糟：**静默丢材料**）。

        **谁受影响**：
        · CLI 场景 —— 无所谓（用户已经退出对话，等几十秒可接受）
        · 长驻宿主（飞书那种）—— **必须改**，否则会卡住回复
          （`store/job_store.py` 就是为这个准备的，接上后这里改成"只入队"）

        ## 它做什么

        跑一次"窗口内提取"（`巩固与并发架构.md` 第二节路径 A）：
        把未巩固的材料提炼成经验卡 + 记原理候选。

        **为什么挂在这里而不是每轮都跑**：巩固要调 LLM，
        每轮跑等于把成本乘以轮数；**会话结束只跑一次**。
        这是规格附录 I 的设计（即时巩固挂在会话结束钩子上）。
        """
        if not config.CONSOLIDATE_ON_SESSION_END:
            return {
                "session_id": session_id,
                "consolidated": False,
                "reason": "巩固已关闭（CONSOLIDATE_ON_SESSION_END=0）",
                "alpha_decayed": self.maintain_alpha(),
            }
        try:
            report = self.consolidate_once(session_id=session_id)
        except Exception as exc:  # noqa: BLE001
            return {
                "session_id": session_id,
                "consolidated": False,
                "error": f"{type(exc).__name__}: {exc}",
                "reason": "巩固出错，已吞掉（不影响对话）",
                "alpha_decayed": self.maintain_alpha(),
            }
        return {
            "session_id": session_id,
            "consolidated": report.segments > 0,
            "reason": "；".join(report.lines()) if report.segments else "本次没有需要巩固的材料",
            "segments": report.segments,
            "cards": report.cards,
            "marked": report.marked,
            "candidates_created": report.candidates_created,
            "candidates_updated": report.candidates_updated,
            "alpha_decayed": self.maintain_alpha(),
            "errors": list(report.errors),
        }

    def open_context(self, *, session_id: str) -> MemoryContext:
        """新会话开场上下文（P6）。

        M1 返回空 —— 因为还没有浓缩层，硬凑一段"画像"就是编造。
        M2 落地后这里会读：
            · 用户习惯手册（L2）相关片段
            · 哲学原则（L3）
            · 近期高重要性摘要
        """
        return MemoryContext()


_VERSION_CACHE: str | None = None


def _short_git_version() -> str:
    """git 短 hash（带缓存）。拿不到就返回空串 —— 追踪少一个字段不算错。"""
    global _VERSION_CACHE
    if _VERSION_CACHE is not None:
        return _VERSION_CACHE
    try:
        import pathlib
        import subprocess

        root = pathlib.Path(__file__).resolve().parent.parent
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=3, creationflags=flags,
        )
        _VERSION_CACHE = (out.stdout or "").strip()
    except Exception:  # noqa: BLE001
        _VERSION_CACHE = ""
    return _VERSION_CACHE


def _safe_config() -> dict:
    try:
        from store.trace_store import safe_config

        return safe_config(config)
    except Exception:  # noqa: BLE001
        return {}


def build_mind(
    db_path: str | None = None,
    llm_client=None,
    embedder=None,
    shared_condensed_store=None,
    seed_base_rules: bool = False,
    message_store=None,
    persona: str | None = None,
    extra_prompt: str = "",
) -> ScmlMind:
    """工厂：按需组装一个可用的记忆层。

    `db_path` 传 None 时用 `config.LOG_DB_PATH`。
    这样可以方便地开多个**互不干扰**的实例（测试、或将来多进程各跑一份）。

    ⚠️ 这里**不再自己建 `Retriever`**，装配全部交给 `ScmlMind.__init__`。
    原因：早先这个工厂自己写了 `Retriever(log_store=store, ...)` —— 同样漏了
    `condensed_store`，即**同一个 P0-3 缺陷在这里有第二份拷贝**。
    装配逻辑只留一处，才不会"修了一个入口、漏了另一个入口"。
    """
    store = LogStore(db_path) if db_path else LogStore()
    if seed_base_rules:
        try:
            from memory.standing_rules import seed_base_rules as _seed

            _seed(store)
        except Exception:  # noqa: BLE001 —— 基类规则失败不能拖垮启动
            pass
    stream = MemoryStream(log_store=store, embedder=embedder)
    # 注意：这里**不传 retriever** —— 让 ScmlMind 用它自己的装配逻辑
    # （会带上 condensed_store）。传了就等于绕过刚修好的那条路。
    return ScmlMind(
        log_store=store,
        memory_stream=stream,
        llm_client=llm_client,
        shared_condensed_store=shared_condensed_store,
        message_store=message_store,
        persona=persona,
        extra_prompt=extra_prompt,
    )
