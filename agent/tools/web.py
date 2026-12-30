"""DeepSeek 官方搜索 / 抓取（2026-10-28 接入）。

## 接口（实测文档：api-docs.deepseek.com/zh-cn/guides/search）

```
POST https://api.deepseek.com/v1/tools/search
  {query, count(1~50, 默认10), ori_question, localization, need_content}
  → {results: [{rerank_score, title, url, snippet, summary, content,
                site_name, site_icon, date, authority}]}
POST https://api.deepseek.com/v1/tools/fetch
  {url} → {title, content}
```

- 鉴权：**同一个** `Bearer` Key（所以页面切 Key 之后，搜索也跟着换 Key）；
- 计费：**按成功请求** 5 元 / 1000 次（≈0.005 元一次），与返回条数无关；
- 限速：Search 100 QPS / Fetch 25 QPS；429 要等；
- 402 = 余额不足；404 = 抓不到正文；403 = 被安全策略拒。

## 为什么封装成"返回精简结构"

`summary` 600~800 字、`content` 可能几千字。直接把原始 JSON 塞给模型，
一次搜索就能吃掉半个上下文。这里默认只回 `summary`，正文按需/截断。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import config

DEFAULT_BASE = "https://api.deepseek.com"
_MAX_FETCH_CHARS = 4000
_MAX_SUMMARY_CHARS = 700


class ToolError(RuntimeError):
    """工具执行失败。`code` 给模型/页面看（如 `rate_limited` / `no_balance`）。"""

    def __init__(self, code: str, message: str, *, status: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.status = int(status or 0)


def _api_base() -> str:
    return str(getattr(config, "SEARCH_API_BASE", DEFAULT_BASE) or DEFAULT_BASE).rstrip("/")


def _api_key() -> str:
    """优先用页面切出来的 Key，其次 `.env`（和聊天用同一套）。"""
    try:
        from store.key_store import current_key

        key = current_key()
    except Exception:  # noqa: BLE001
        key = ""
    return key or str(getattr(config, "LLM_API_KEY", "") or "")


def _post(path: str, payload: dict, *, timeout: float) -> dict:
    key = _api_key()
    if not key:
        raise ToolError("no_key", "没有可用的 DeepSeek API Key（页面「API Key」页里加一个）")
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        _api_base() + path,
        data=body,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            return json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001
            detail = ""
        code = {
            400: "bad_request", 401: "unauthorized", 402: "no_balance",
            403: "blocked", 404: "not_found", 408: "timeout",
            413: "too_large", 429: "rate_limited", 500: "server_error",
            504: "upstream_timeout",
        }.get(int(exc.code), f"http_{exc.code}")
        raise ToolError(code, f"{detail or exc.reason}（HTTP {exc.code}）",
                        status=int(exc.code)) from exc
    except urllib.error.URLError as exc:
        raise ToolError("network", f"连不上搜索服务：{exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise ToolError("bad_response", f"搜索服务返回的不是 JSON：{exc}") from exc


def _shorten(text: str, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 1)] + "…"


def web_search(query: str, *, count: int = 5, need_content: bool = False,
               timeout: float = 15.0, ori_question: str = "") -> dict:
    """搜网页，返回精简结果（默认只要 `summary`，不带正文）。"""
    text = str(query or "").strip()
    if not text:
        raise ToolError("bad_request", "query 不能为空")
    payload = {
        "query": text[:128],
        "count": max(1, min(50, int(count or 5))),
        "need_content": bool(need_content),
    }
    if ori_question:
        payload["ori_question"] = str(ori_question)[:128]
    data = _post("/v1/tools/search", payload, timeout=timeout)
    results = []
    for item in (data.get("results") or [])[: int(payload["count"])]:
        results.append({
            "title": str(item.get("title") or "")[:120],
            "url": str(item.get("url") or ""),
            "summary": _shorten(str(item.get("summary") or item.get("snippet") or ""),
                                _MAX_SUMMARY_CHARS),
            "date": str(item.get("date") or ""),
            "site": str(item.get("site_name") or ""),
            "score": round(float(item.get("rerank_score") or 0), 2),
        })
    return {"query": text, "count": len(results), "results": results}


def web_fetch(url: str, *, timeout: float = 20.0) -> dict:
    """抓一个网页，返回截断后的 Markdown 正文。"""
    target = str(url or "").strip()
    if not target.startswith(("http://", "https://")):
        raise ToolError("bad_request", "url 必须是 http(s) 地址")
    data = _post("/v1/tools/fetch", {"url": target[:8192]}, timeout=timeout)
    content = str(data.get("content") or "")
    return {
        "url": target,
        "title": str(data.get("title") or "")[:120],
        "content": _shorten(content, _MAX_FETCH_CHARS),
        "truncated": len(content) > _MAX_FETCH_CHARS,
    }
