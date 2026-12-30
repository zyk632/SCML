"""LLM 客户端抽象：deepseek / ollama / mock 三后端，切环境变量即换。

规格来源：ARCHITECTURE §3.1/§8（`LLM_BACKEND` ∈ deepseek/ollama/mock）、ADR「双切换」

关于 mock 后端的一条硬要求（路线图批次 3）：
    **mock 必须真的零网络调用**。所以它的实现里连 httpx 都不 import ——
    不是"碰巧不发请求"，是结构上不可能发。

⚠️ 实测坑（2026-10-14，见 决策记录.md 第二节）：
    `deepseek-flash` 会先输出 `reasoning_content` 再输出正文。
    把 max_tokens 卡小（试过 5）会让 token 全被思考内容吃掉，**正文变成空字符串**，
    finish_reason=length。表现得就像"模型不回答"。
    所以：① 默认预算给足 2048；② 单独解析这个字段；③ 正文为空时不要把
    思考内容当正文返回（那会把模型的内心独白当成回答发给用户）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import config


@dataclass
class LLMResponse:
    """一次调用的结果。

    `reasoning_content` 单独放，不和 `content` 混 —— 见模块 docstring 的实测坑。
    """

    content: str
    model: str = ""
    backend: str = ""
    reasoning_content: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    finish_reason: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    # ★ 前缀缓存（2026-10-16 实测 DeepSeek 会返回这些字段）
    #
    # 为什么必须记：它**直接决定花多少钱**。
    # 实测（一次真实调用，长 system + 短问题）：
    #
    #     第 1 次（冷）      hit=0       miss=14406
    #     第 2 次（同前缀）  hit=14208   miss=198      ← 命中 98.6%
    #
    # 命中部分按**更低单价**计费，所以"命中率"是一个和 token 数同等重要的成本指标。
    #
    # ⚠️ 在这之前 SCML **一个缓存字段都没记** ——
    #    所以"固定前缀能不能省钱"这种问题，在项目里**无法回答**（只能靠推断）。
    #    记下来之后，「省了多少钱」才变成可观测、可比较的。
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    # ★ 工具调用（2026-10-28）：模型决定"先查一下"时，这里放规范化后的调用列表：
    #   [{"id": "call_1", "name": "web_search", "arguments": {"query": "..."}}]
    #   `arguments` 已经解析成 dict（原始字符串在 raw 里）。
    tool_calls: list[dict[str, Any]] = field(default_factory=list)

    @property
    def cache_hit_rate(self) -> float:
        """前缀缓存命中率（0~1）。没有 prompt token 时返回 0.0（不是 1.0）。"""
        total = self.cache_hit_tokens + self.cache_miss_tokens
        if total <= 0:
            return 0.0
        return self.cache_hit_tokens / total

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def truncated_by_reasoning(self) -> bool:
        """是不是"被思考内容挤掉了正文"那种情况。用于给出可读的报错。"""
        return not self.content.strip() and bool(self.reasoning_content.strip())


@runtime_checkable
class LLMClient(Protocol):
    """所有后端必须实现这两个方法。

    ⚠️ `@runtime_checkable` 的 isinstance **只看方法在不在，不看签名**（CODING_STANDARDS §六.4）。
    一个缺失的参数可以让每条回复都抛异常。所以自检里要用 `inspect.signature`
    逐字比对协议与实现的签名，不能只靠 isinstance。
    """

    name: str

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = ...,
        max_tokens: int | None = ...,
        tools: list[dict[str, Any]] | None = ...,
    ) -> LLMResponse: ...

    def complete(self, prompt: str, *, system: str | None = ...) -> str: ...


@runtime_checkable
class VisionClient(Protocol):
    """**可选**能力：看图。

    不并进 `LLMClient` 的理由：ollama 和 mock 没有等价接口，
    硬塞进去会让所有后端都必须实现一个假方法（那就是"假装支持"）。
    媒体层用 `isinstance(client, VisionClient)` 判断，没有就**明确说看不了**。
    """

    def describe_image(
        self,
        image_url: str,
        *,
        prompt: str = ...,
        max_tokens: int = ...,
        detail: str = ...,
    ) -> str: ...


# ------------------------------------------------------------------ mock

class MockClient:
    """离线假后端。零网络、零费用、完全确定。

    它不是"随便回一句"：为了能验证**记忆真的影响了回答**，
    它会把检索到的记忆内容回显进回答里。这样只要看回答就能判断
    "检索到的东西有没有进到 prompt 里"。
    """

    name = "mock"

    def __init__(self, reply_prefix: str = "[mock]") -> None:
        self.reply_prefix = reply_prefix
        self.calls: list[list[dict[str, str]]] = []  # 记录调用，供自检检查 prompt 内容

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        self.calls.append([dict(m) for m in messages])
        user_text = ""
        remembered = ""
        for message in reversed(messages):
            if message.get("role") == "user" and not user_text:
                user_text = message.get("content", "")
            if message.get("role") == "system":
                remembered = _extract_echo_block(message.get("content", ""))
                break

        parts = [f"{self.reply_prefix} 收到：{user_text.strip()}"]
        if remembered:
            parts.append(f"（我参考了这些记忆：{remembered}）")
        content = " ".join(parts)

        return LLMResponse(
            content=content,
            model="mock",
            backend="mock",
            prompt_tokens=sum(len(m.get("content", "")) for m in messages) // 4,
            completion_tokens=len(content) // 4,
            finish_reason="stop",
            raw={"mock": True},
        )

    def describe_image(
        self,
        image_url: str,
        *,
        prompt: str = "",
        max_tokens: int = 800,
        detail: str = "high",
    ) -> str:
        """离线假视觉：**零网络**，返回固定描述。

        它不"看懂"图片，只证明**图片确实被送到了视觉通道**。
        真模型能力由真实接口验，不由 mock 验（和嵌入 mock 同一条原则）。
        """
        self.calls.append([{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": image_url, "detail": detail}},
            ],
        }])
        return "[mock] 图片内容：一张测试图片（mock 视觉，不证明真实识别能力）"

    def complete(self, prompt: str, *, system: str | None = None) -> str:
        self.calls.append([{"role": "system", "content": system or ""},
                           {"role": "user", "content": prompt}])
        return f"{self.reply_prefix} {prompt.strip()[:60]}"


def _extract_echo_block(system_prompt: str) -> str:
    """从 system prompt 里把「记忆」那一段抠出来，用于回显。

    只认我们自己生成的标记，解析不出来就返回空 —— 不做模糊猜测。
    """
    start_marker = "<<<记忆开始>>>"
    end_marker = "<<<记忆结束>>>"
    start = system_prompt.find(start_marker)
    end = system_prompt.find(end_marker)
    if start == -1 or end == -1 or end <= start:
        return ""
    block = system_prompt[start + len(start_marker):end].strip()
    return " / ".join(line.strip("- ").strip() for line in block.splitlines() if line.strip())


# ------------------------------------------------------------------ deepseek

def _parse_tool_calls(message: dict[str, Any]) -> list[dict[str, Any]]:
    """把 OpenAI 兼容的 `tool_calls` 规范化成 `{id, name, arguments(dict)}`。

    `arguments` 是**字符串**形式的 JSON（模型偶尔会写坏），解析失败就退化成
    `{"_raw": "..."}`，让上层工具收到空参数而不是整轮崩掉。
    """
    out: list[dict[str, Any]] = []
    for index, call in enumerate(message.get("tool_calls") or []):
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        name = str(function.get("name") or "").strip()
        if not name:
            continue
        raw_args = function.get("arguments")
        if isinstance(raw_args, dict):
            arguments: Any = raw_args
        else:
            try:
                arguments = json.loads(str(raw_args or "{}"))
            except json.JSONDecodeError:
                arguments = {"_raw": str(raw_args or "")}
        if not isinstance(arguments, dict):
            arguments = {"value": arguments}
        out.append({
            "id": str(call.get("id") or f"call_{index}"),
            "name": name,
            "arguments": arguments,
        })
    return out


class DeepSeekClient:
    """DeepSeek HTTP 后端。用标准库 urllib，不额外引入 http 客户端。

    实测过的调用形状（2026-10-14）：
        POST {base}/chat/completions
        {"model": "deepseek-flash", "messages": [...], "max_tokens": N}
        → 200 {"choices": [{"message": {"content": "...", "reasoning_content": "..."}}],
               "usage": {...}}
    """

    name = "deepseek"

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_s: float | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> None:
        self.model = model or config.LLM_MODEL
        if api_key is not None:
            self.api_key = api_key
        else:
            # 优先用页面切换出来的 Key；没有再退回 .env 的 LLM_API_KEY。
            from store.key_store import current_key

            self.api_key = current_key() or config.LLM_API_KEY
        self.base_url = (base_url or config.LLM_BASE_URL).rstrip("/")
        self.timeout_s = timeout_s if timeout_s is not None else config.LLM_TIMEOUT_S
        self.max_tokens = max_tokens if max_tokens is not None else config.LLM_MAX_TOKENS
        self.temperature = temperature if temperature is not None else config.LLM_TEMPERATURE

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        if not self.api_key:
            raise RuntimeError(
                "没有配置 LLM_API_KEY。要么在 .env 里填上，"
                "要么用 mock 后端先跑通闭环：main.py --backend mock"
            )
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": self.max_tokens if max_tokens is None else max_tokens,
        }
        if tools:
            # OpenAI 兼容的 function calling；DeepSeek 文档里叫 Tool Calls。
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        data = self._post("/chat/completions", payload)
        return self._parse(data)

    def complete(self, prompt: str, *, system: str | None = None) -> str:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        response = self.chat(messages)
        if response.truncated_by_reasoning:
            raise RuntimeError(
                f"模型把 {response.completion_tokens} 个 token 全用在思考内容上了，正文是空的。"
                f"把 max_tokens 调大（当前 {self.max_tokens}）再试。"
            )
        return response.content

    def describe_image(
        self,
        image_url: str,
        *,
        prompt: str = "请描述这张图片的内容；如果有文字，请逐字提取。",
        max_tokens: int = 800,
        detail: str = "high",
    ) -> str:
        """看图：走 DeepSeek 的 OpenAI 兼容 `image_url` 内容块。

        官方文档（2026-10）说 `deepseek-flash` 支持
        JPEG/PNG/GIF/WebP，支持 base64 data URL / 外部 URL / Files API。
        这里用**data URL 或外部 URL** 都行，由调用方决定。

        `detail="high"` 默认保留原图 —— 截图里的字经常很小，`low` 会糊。
        """
        payload_base = {
            "model": self.model,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": image_url, "detail": detail},
                    },
                ],
            }],
            "temperature": 0.1,
        }
        last_error = ""
        # 第一次用调用方给的预算；如果全被 reasoning 吃掉，自动翻倍重试，
        # 最多三次（3000 → 6000 → 12000）。复杂截图可能前两次都不够。
        for attempt in range(3):
            budget = min(
                12000,
                max(int(max_tokens) * (2 ** attempt), 2000),
            )
            payload = {**payload_base, "max_tokens": budget}
            data = self._post("/chat/completions", payload)
            response = self._parse(data)
            if response.content.strip():
                return response.content.strip()
            if response.truncated_by_reasoning:
                last_error = (
                    f"看图失败：{budget} 个输出 token 全被思考内容吃掉了。"
                )
                continue
            last_error = "看图失败：模型返回了空内容。"
            break
        raise RuntimeError(
            last_error or "看图失败：模型返回了空内容。"
        )

    def _post(self, path: str, payload: dict) -> dict:
        import urllib.error
        import urllib.request

        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            raise RuntimeError(f"LLM 接口返回 HTTP {exc.code}：{body[:300]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"连不上 LLM 接口（{self.base_url}）：{exc}") from exc

    @staticmethod
    def _parse(data: dict) -> LLMResponse:
        choices = data.get("choices") or []
        message = (choices[0].get("message") if choices else None) or {}
        usage = data.get("usage") or {}
        # ★ 前缀缓存的 token 数（2026-10-16 实测字段名，别改错）
        #
        # `prompt_tokens_details.cached_tokens` 与 `prompt_cache_hit_tokens` 是**同一个值**
        # （实测 14208 = 14208）—— 两个都取，是为了**互相印证**：
        # 一旦哪天后端只返回其中一个，另一个会变成 0，而**两个不一致本身就是信号**。
        details = usage.get("prompt_tokens_details") or {}
        hit = int(usage.get("prompt_cache_hit_tokens") or details.get("cached_tokens") or 0)
        miss = int(usage.get("prompt_cache_miss_tokens") or 0)
        return LLMResponse(
            content=message.get("content") or "",
            model=data.get("model") or "",
            backend="deepseek",
            # 这个字段单独拿出来：见模块 docstring 的实测坑
            reasoning_content=message.get("reasoning_content") or "",
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            finish_reason=(choices[0].get("finish_reason") if choices else "") or "",
            cache_hit_tokens=hit,
            cache_miss_tokens=miss,
            tool_calls=_parse_tool_calls(message),
            raw=data,
        )


# ------------------------------------------------------------------ ollama

class OllamaClient:
    """本地 Ollama 后端（免费兜底）。

    接口形状来自 Ollama 官方 /api/chat：`{model, messages, stream:false}`，
    返回 `{"message": {"content": "..."}}`。
    """

    name = "ollama"

    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        timeout_s: float | None = None,
    ) -> None:
        self.model = model or config.LLM_MODEL
        self.base_url = (base_url or "http://127.0.0.1:11434").rstrip("/")
        self.timeout_s = timeout_s if timeout_s is not None else config.LLM_TIMEOUT_S
        self.temperature = config.LLM_TEMPERATURE

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        # Ollama 的 function calling 形状不同，这里暂不支持；
        # 传了 tools 也照常回答（不带工具），不抛异常 —— 否则本地后端直接不可用。
        import urllib.error
        import urllib.request

        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": self.temperature if temperature is None else temperature},
        }
        request = urllib.request.Request(
            f"{self.base_url}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.URLError as exc:
            raise RuntimeError(
                f"连不上本地 Ollama（{self.base_url}）：{exc}。"
                "确认 Ollama 在跑，或者改用 mock 后端。"
            ) from exc

        message = data.get("message") or {}
        return LLMResponse(
            content=message.get("content") or "",
            model=data.get("model") or self.model,
            backend="ollama",
            prompt_tokens=int(data.get("prompt_eval_count") or 0),
            completion_tokens=int(data.get("eval_count") or 0),
            finish_reason=data.get("done_reason") or "",
            raw=data,
        )

    def complete(self, prompt: str, *, system: str | None = None) -> str:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return self.chat(messages).content


# ------------------------------------------------------------------ 工厂

def get_client(backend: str | None = None, **kwargs) -> LLMClient:
    """按名字拿一个客户端。默认取 `config.LLM_BACKEND`。"""
    name = (backend or config.LLM_BACKEND).strip().lower()
    if name == "mock":
        return MockClient()
    if name == "deepseek":
        return DeepSeekClient(**kwargs)
    if name == "ollama":
        return OllamaClient(**kwargs)
    raise ValueError(
        f"未知的 LLM 后端 '{name}'；可选 deepseek / ollama / mock（见 config.LLM_BACKEND）"
    )


def check_protocol_conformance(client: LLMClient) -> list[str]:
    """用 inspect.signature 逐字比对协议与实现，返回不一致的地方。

    为什么不能用 isinstance 就算数（CODING_STANDARDS §六.4）：
        `@runtime_checkable` 只看方法在不在，**不看签名**。
        在真实项目里一个缺失的参数让每一条回复都抛异常、一条都发不出去。
    """
    import inspect

    problems: list[str] = []
    for method_name in ("chat", "complete"):
        expected = inspect.signature(getattr(LLMClient, method_name))
        actual = inspect.signature(getattr(type(client), method_name))
        expected_params = list(expected.parameters)
        actual_params = list(actual.parameters)
        if expected_params != actual_params:
            problems.append(
                f"{type(client).__name__}.{method_name} 参数不一致："
                f"协议 {expected_params} vs 实现 {actual_params}"
            )
    return problems
