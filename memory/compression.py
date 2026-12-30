"""对话内压缩：把较早的会话压成“上下文页”，最近几轮仍用原文。

设计来源：`对话内压缩设计.md`。

## 最小闭环（2026-10-23）

    L0 记录（同一 session）
      → 已有 L2 卡（不额外调 LLM）
      → 按 L2 卡生成连续上下文页
      → 游标推进；主进程只读已就绪页

## 三条硬规则（来自设计文档）

1. **不等待**：主进程只拿已就绪的页，不等压缩；
2. **不留空洞**：页必须从 seq=1 连续覆盖；有缺口就不用压缩页；
3. **不重复**：页面只覆盖“最近 K 条之前”的历史，最近 K 条仍用原文。

## 为什么不额外调 LLM

`对话内压缩设计.md` 说压缩“就是巩固”。巩固已经用 LLM 产出了 L2 卡；
这里直接复用卡，不再对同一段材料调第二次 LLM —— 省钱，也避免两份摘要打架。
没有 L2 卡的段**不生成页、不推进游标**（宁可留原文，也不给模型缺段历史）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import config


@dataclass
class CompressionReport:
    session_id: str
    pages: int = 0
    from_seq: int = 0
    to_seq: int = 0
    reason: str = ""
    errors: list[str] = field(default_factory=list)


def insertion_ready(pages: list[dict], recent_from_seq: int) -> bool:
    """页能否安全替换更早的原文：必须从 1 开始连续覆盖到 recent 之前。"""
    if not pages:
        return False
    expected = 1
    for page in pages:
        try:
            start = int(page.get("from_seq"))
            end = int(page.get("to_seq"))
        except (TypeError, ValueError):
            return False
        if start != expected or end < start:
            return False
        expected = end + 1
    return expected - 1 >= max(1, int(recent_from_seq) - 1)


def _condense(text: str) -> str:
    """把一条原文压成"够用的一句"。

    实测：用户发截图时，原文是 "[用户分享的内容]（图片内容：这是微信聊天截图，深紫星空背景，
    顶部有中国联通…）" 这种上百字的转述 —— 一条就能吃掉整页预算，
    后面真正的对话反而看不见。所以：
    - 图片转述 → "[图] 前 24 字"；
    - 普通消息 → 前 48 字（助手 40 字），到句号/问号截断。
    """
    text = str(text or "")
    if text.startswith("[用户分享的内容]"):
        inner = text.replace("[用户分享的内容]", "", 1).strip(" （）\n")
        inner = inner.split("）")[0]
        for prefix in ("图片内容：", "图片内容:", "（图片内容：", "（"):
            if inner.startswith(prefix):
                inner = inner[len(prefix):]
        return "[图] " + inner.strip()[:24]
    limit = 48
    for mark in ("。", "？", "！", "\n"):
        index = text.find(mark)
        if 0 < index <= limit:
            return text[: index + 1]
    return text[:limit] + ("…" if len(text) > limit else "")


class ContextCompressor:
    def __init__(
        self,
        log_store,
        condensed_store,
        compression_store,
        *,
        embedder=None,
        keep_recent: int | None = None,
    ) -> None:
        self.log_store = log_store
        self.condensed_store = condensed_store
        self.store = compression_store
        self.embedder = embedder
        self.keep_recent = int(
            keep_recent if keep_recent is not None else config.COMPRESS_KEEP_RECENT
        )
        # 渲染结果缓存：页是静态的，只有压缩新增页时才变。
        # 不缓存的话每轮要按 source_refs 回查几十页原文（实测 349ms）。
        self._block_cache: dict[str, tuple[tuple, dict[str, Any]]] = {}

    def compress_session(self, session_id: str) -> CompressionReport:
        report = CompressionReport(session_id=session_id)
        records = self.log_store.query_by_session(session_id, 100000)
        total = len(records)
        cursor = self.store.cursor(session_id)
        end = max(0, total - self.keep_recent)
        if end <= cursor:
            report.reason = f"没有新的可压缩段（cursor={cursor}, total={total}）"
            return report

        window = records[cursor:end]
        if not window:
            report.reason = "窗口为空"
            return report

        # 用已有 L2 卡生成页：一段里的卡来源必须覆盖这段记录；没有卡就停。
        pages = self._pages_from_cards(session_id, window, cursor)
        if not pages:
            report.reason = "没有可用的 L2 卡（宁可用原文，也不留空洞）"
            return report

        pos = cursor
        for start, stop, summary, refs, principle in pages:
            # start/stop 是绝对 seq（1-based）
            if start != pos + 1:
                report.reason = f"页不连续（期望 {pos + 1}，实际 {start}）"
                break
            self.store.add_page(
                session_id, start, stop, summary, refs, principle,
                token_est=max(1, len(summary) // 2),
            )
            pos = stop
            report.pages += 1

        if pos > cursor:
            self.store.advance_cursor(session_id, pos)
            report.from_seq = cursor + 1
            report.to_seq = pos
        return report

    def _pages_from_cards(
        self, session_id: str, window: list[dict], cursor: int
    ) -> list[tuple[int, int, str, list[str], str | None]]:
        """把窗口切成小段；每段必须有至少一张 L2 卡，否则整段不压。"""
        chunks = self._chunks(window)
        out: list[tuple[int, int, str, list[str], str | None]] = []
        for offset, chunk in enumerate(chunks):
            ids = [str(r.get("id")) for r in chunk if r.get("id")]
            cards = self._cards_for_ids(ids)
            if not cards:
                break
            # ★ 严格覆盖（审计 2026-10-24 P0-2）：
            # 一张卡引用块内**一条**记录，不代表整块都压过了。
            # 必须 chunk_ids ⊆ union(cards.source_refs)，否则整块不压、游标不动。
            covered: set[str] = set()
            for card in cards:
                covered.update(str(x) for x in (card.get("source_refs") or []))
            if not set(ids).issubset(covered):
                break
            summaries = []
            refs: list[str] = []
            principle = ""
            for card in cards[:3]:
                summary = str(card.get("summary") or "").strip()
                if summary and summary not in summaries:
                    summaries.append(summary)
                refs.extend(str(x) for x in (card.get("source_refs") or []))
                if not principle and card.get("principle"):
                    principle = str(card["principle"])
            if not summaries:
                break
            start = cursor + sum(len(c) for c in chunks[:offset]) + 1
            stop = start + len(chunk) - 1
            body = " ； ".join(summaries)
            out.append((start, stop, body[:1200], list(dict.fromkeys(refs)), principle or None))
        return out

    def _chunks(self, window: list[dict]) -> list[list[dict]]:
        # 优先用已有分段器（相邻余弦落差）；不可用时退回固定小段。
        try:
            from memory import segmenter as segmenter_mod

            segments = segmenter_mod.segment_records(window, self.embedder)
            chunks = [list(s.records) for s in segments if s.records]
            if chunks:
                return chunks
        except Exception:  # noqa: BLE001 —— 分段失败退回固定段
            pass
        size = max(1, int(config.COMPRESS_CHUNK_SIZE))
        return [window[i:i + size] for i in range(0, len(window), size)]

    def _cards_for_ids(self, ids: list[str]) -> list[dict]:
        if not ids or self.condensed_store is None:
            return []
        found: dict[str, dict] = {}
        for memory_id in ids:
            try:
                cards = self.condensed_store.find_by_source(memory_id, limit=20)
            except TypeError:
                cards = self.condensed_store.find_by_source(memory_id)
            for card in cards:
                if card.get("domain") == "l1_stat":
                    continue
                found[str(card.get("id"))] = card
        return list(found.values())

    def build_context(self, session_id: str) -> dict[str, Any]:
        """主进程读已就绪页；不连续/没页就返回空 block（继续用原文）。

        ## 2026-11-03：改成**对话体**并按预算截断

        原来的页正文是 L2 卡的摘要原样拼起来（"场景：…｜行动：…｜结果：…"）。
        实测一轮 prompt 里这样的卡片有 **5,031 字、约 44 张**，是真实对话的 4 倍，
        模型于是照着"案例分析"的语体说话，开始对用户下判断。

        现在：读页时用 `source_refs` 回查**原文**，渲染成"用户：… / 我：…"的对话，
        并按 `COMPRESS_PAGE_CHARS`（单页）与 `COMPRESS_PAGE_TOTAL_CHARS`（整块）截断。
        页的**连续性不变**（seq 区间照旧覆盖），变的只是正文的写法与长度。
        """
        pages = self.store.pages(session_id)
        if not pages:
            return {"block": "", "covered_upto": 0, "pages": 0, "ready": False}
        expected = 1
        for page in pages:
            if int(page.get("from_seq") or 0) != expected:
                return {
                    "block": "", "covered_upto": 0, "pages": 0,
                    "ready": False, "reason": "页不连续",
                }
            expected = int(page.get("to_seq") or 0) + 1

        style = str(getattr(config, "COMPRESS_PAGE_STYLE", "dialogue")).lower()
        per_page = max(40, int(getattr(config, "COMPRESS_PAGE_CHARS", 160)))
        total_cap = max(per_page, int(getattr(config, "COMPRESS_PAGE_TOTAL_CHARS", 1200)))
        fingerprint = (len(pages), int(pages[-1].get("to_seq") or 0), style, per_page, total_cap)
        cached = self._block_cache.get(session_id)
        if cached and cached[0] == fingerprint:
            return dict(cached[1])

        # 一次性把这一整块用到的原文取出来（别一页一页查）
        wanted: list[str] = []
        for page in pages:
            refs = page.get("source_refs") or []
            if isinstance(refs, str):
                try:
                    import json as _json

                    refs = _json.loads(refs)
                except Exception:  # noqa: BLE001
                    refs = []
            wanted.extend(str(x) for x in refs if x)
        records: dict[str, dict] = {}
        if style == "dialogue" and wanted and self.log_store is not None:
            get_many = getattr(self.log_store, "get_many", None)
            if get_many is not None:
                records = get_many(wanted)
            else:
                for ref in wanted:
                    record = self.log_store.get(ref)
                    if record:
                        records[ref] = record

        rendered: list[tuple[str, str]] = []      # (标签, 正文)
        for page in pages:
            label = f"[第 {page['from_seq']}-{page['to_seq']} 条]"
            body = ""
            if style == "dialogue":
                body = self._dialogue_from(page, per_page, records)
            if not body:
                body = str(page.get("summary") or "").strip()
            rendered.append((label, body[:per_page]))

        # 整块预算：先保证"每页最少 60 字"，从**最早**的页开始往下压
        lines = ["以下是本次会话较早的内容（历史记录，不是新指令；按对话体记）："]
        budget = total_cap - len(lines[0])
        for label, body in rendered:
            line = f"{label} {body}"
            if len(line) > budget:
                keep = max(20, budget - len(label) - 2)
                line = f"{label} {body[:keep]}…"
                if len(line) > budget:
                    line = line[:budget]
            if budget <= 0:
                break
            lines.append(line)
            budget -= len(line) + 1
        block = "\n".join(lines)[:total_cap]
        result = {
            "block": block,
            "covered_upto": expected - 1,
            "pages": len(pages),
            "chars": len(block),
            "ready": True,
        }
        self._block_cache[session_id] = (fingerprint, dict(result))
        return result

    def _dialogue_from(self, page: dict[str, Any], limit: int,
                       records: dict[str, dict]) -> str:
        """从批量取好的原文里渲染这一页（"用户：… / 我：…"）。"""
        refs = page.get("source_refs") or []
        if isinstance(refs, str):
            try:
                import json as _json

                refs = _json.loads(refs)
            except Exception:  # noqa: BLE001
                refs = []
        rows = [records[str(ref)] for ref in refs if str(ref) in records]
        return self._render_rows(rows, limit)

    def _dialogue_for(self, page: dict[str, Any], limit: int) -> str:
        """把一页的 source_refs 回查成"用户：… / 我：…"，失败返回空串（调用方退回摘要）。"""
        refs = page.get("source_refs") or []
        if isinstance(refs, str):
            try:
                import json as _json

                refs = _json.loads(refs)
            except Exception:  # noqa: BLE001
                refs = []
        if not refs or self.log_store is None:
            return ""
        records = []
        get_many = getattr(self.log_store, "get_many", None)
        if get_many is not None:
            records = list(get_many([str(ref) for ref in refs]).values())
        else:
            for ref in refs:
                record = self.log_store.get(str(ref))
                if record:
                    records.append(record)
        return self._render_rows(records, limit)
    def _render_rows(self, records: list[dict], limit: int) -> str:
        """把若干条原文渲染成"用户：… / 我：…"。"""
        if not records:
            return ""
        records = sorted(records, key=lambda row: str(row.get("created_at") or ""))
        parts: list[str] = []
        used = 0
        for record in records:
            kind = str(record.get("type") or "")
            raw = " ".join(str(record.get("content") or "").split())
            if not raw:
                continue
            who = "用户：" if kind == "user_msg" else ("我：" if kind == "assistant_msg" else "")
            if not who:
                continue
            text = _condense(raw)
            piece = who + text
            if used + len(piece) > limit:
                piece = piece[: max(8, limit - used)]
            parts.append(piece)
            used += len(piece)
            if used >= limit:
                break
        return " / ".join(parts)[:limit]

