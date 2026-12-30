"""媒体理解层：把用户分享的图片/链接变成**可读的文字**，再交给记忆层。

## 为什么需要它（2026-10-19 真机首测）

用户给机器人发图片/链接时，它原来**完全看不到附件**（`attachments` 没解析），
却会嘴硬说"图片我能看"——这是典型的"自信地错"。
所以这一层做三件事：

1. **图片** → DeepSeek 视觉（`deepseek-flash` 支持 `image_url`）→ OCR/描述；
2. **链接** → 抓标题/描述（抖音用 Googlebot UA 能拿到 SSR 的 `ld+json`）；
3. **视频** → 明确说"看不了视频"，不装懂（视频要抽帧/ASR，另开一批）。

## 设计原则

- **只在有附件/链接时才动**：普通文字消息零额外请求、零额外费用；
- **缓存**：同一 URL 不重复下载/重复看图（`data/media_cache/`，默认 7 天）；
- **失败要说话**：下载失败/模型没看懂 → 在回复里如实说，不静默丢；
- **不越权**：只抓 http(s) 公网地址，挡掉 localhost/内网（防 SSRF）；
- **来源可追踪**：每条 digest 带 `provider` / `source`，回答里能看到"这是从哪来的"。
"""

from __future__ import annotations

import base64
import hashlib
import html as html_lib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import config

# 抖音/很多站点的反爬会看 UA；Googlebot 能拿到 SSR 元数据（实测 2026-10-19）
_GOOGLEBOT_UA = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

_URL_PATTERN = re.compile(r"https?://[^\s<>\"'）)】\]]+", re.I)
_META_PATTERN = re.compile(
    r"<meta\s+[^>]*(?:property|name)=[\"'](?P<key>[^\"']+)[\"'][^>]*content=[\"'](?P<value>.*?)[\"']",
    re.I | re.S,
)
_TITLE_PATTERN = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


class MediaError(RuntimeError):
    """媒体处理失败（网络/反爬/模型没看懂）。"""


@dataclass
class MediaDigest:
    """一条媒体内容的处理结果。"""

    kind: str                      # image / link / video
    title: str = ""
    text: str = ""
    source: str = ""
    provider: str = ""
    ok: bool = True
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MediaDigest":
        allowed = {k: data.get(k) for k in cls.__dataclass_fields__ if k in data}
        return cls(**allowed)

    def as_note(self) -> str:
        """变成可以拼进对话的一小段"转述"。"""
        if not self.ok:
            what = {"image": "这张图片", "link": "这个链接", "video": "这个视频"}.get(
                self.kind, "这个内容"
            )
            return f"（{what}我没读出来：{self.error}）"
        if self.kind == "image":
            return f"（图片内容：{self.text.strip()}）"
        if self.kind == "link":
            title = f"《{self.title.strip()}》" if self.title.strip() else ""
            text = self.text.strip()
            if len(text) > 600:
                text = text[:599] + "…"
            return f"（链接{title}内容：{text}）"
        if self.kind == "video":
            return "（用户发来一段视频；我暂时看不了视频内容，能截图或说一句吗）"
        return f"（{self.kind}：{self.text.strip()}）"


class MediaCache:
    """按 URL 哈希缓存媒体结果（JSON 文件）。"""

    def __init__(
        self,
        directory: Path,
        *,
        ttl_s: int,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.ttl_s = max(0, int(ttl_s))
        self.clock = clock

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def get(self, key: str) -> MediaDigest | None:
        path = self._path(key)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        cached_at = float(data.get("cached_at") or 0.0)
        if self.ttl_s and self.clock() - cached_at > self.ttl_s:
            return None
        payload = data.get("digest")
        if not isinstance(payload, dict):
            return None
        return MediaDigest.from_dict(payload)

    def put(self, key: str, digest: MediaDigest) -> None:
        path = self._path(key)
        data = {"cached_at": self.clock(), "digest": digest.to_dict()}
        try:
            path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            # 缓存写失败不影响主流程（只是下次多花一次钱）
            pass


def extract_urls(text: str) -> list[str]:
    """从文本里抠 http(s) 链接，去掉尾部的中文标点。"""
    urls: list[str] = []
    for match in _URL_PATTERN.findall(text or ""):
        url = match.rstrip(".,;:!?，。；：！？、")
        if url and url not in urls:
            urls.append(url)
    return urls


def is_public_url(url: str) -> bool:
    """只允许 http(s) 公网地址；挡掉 localhost/内网（防 SSRF）。"""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if host in {"localhost", "0.0.0.0", "::1"}:
        return False
    if host.startswith(("127.", "10.", "192.168.", "169.254.")):
        return False
    if host.startswith("172."):
        parts = host.split(".")
        if len(parts) >= 2:
            try:
                if 16 <= int(parts[1]) <= 31:
                    return False
            except ValueError:
                pass
    return True


def _meta_value(html: str, keys: set[str]) -> str:
    for match in _META_PATTERN.finditer(html):
        key = match.group("key").strip().lower()
        if key in keys:
            return html_lib.unescape(match.group("value")).strip()
    return ""


def parse_link_html(html: str) -> tuple[str, str]:
    """从 HTML 里取 (title, description)。先 ld+json，再 og/meta，最后 <title>。"""
    title = ""
    description = ""

    for block in re.findall(
        r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
        html, re.I | re.S,
    ):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("@type") or "")
            if kind.lower() not in {"article", "newsarticle", "videoobject", "note"}:
                continue
            title = title or str(item.get("headline") or item.get("name") or "").strip()
            description = description or str(item.get("description") or "").strip()
            if title or description:
                break
        if title or description:
            break

    if not title:
        title = _meta_value(html, {"og:title", "twitter:title"})
    if not description:
        description = _meta_value(
            html, {"og:description", "twitter:description", "description"}
        )
    if not title:
        match = _TITLE_PATTERN.search(html)
        if match:
            title = html_lib.unescape(re.sub(r"\s+", " ", match.group(1))).strip()
    return title.strip(), description.strip()


class MediaResolver:
    """把附件/链接变成文字。"""

    def __init__(
        self,
        *,
        llm_client: Any = None,
        http: Any = None,
        cache_dir: str | Path | None = None,
        log: Callable[[str], None] = print,
        clock: Callable[[], float] = time.time,
        enabled: bool | None = None,
        timeout: float | None = None,
        max_images: int | None = None,
        max_image_bytes: int | None = None,
        max_links: int = 2,
    ) -> None:
        self.enabled = (
            config.MEDIA_UNDERSTANDING_ENABLED if enabled is None else bool(enabled)
        )
        self.log = log
        self.clock = clock
        self.timeout = config.MEDIA_HTTP_TIMEOUT_S if timeout is None else timeout
        self.max_images = config.MEDIA_MAX_IMAGES if max_images is None else max_images
        self.max_image_bytes = (
            config.MEDIA_MAX_IMAGE_BYTES if max_image_bytes is None else max_image_bytes
        )
        self.max_links = max(0, int(max_links))
        self.vision = llm_client if hasattr(llm_client, "describe_image") else None
        if self.vision is None:
            self.log("[media] ⚠️ 当前 LLM 客户端不支持看图；图片会如实说『看不了』")

        if http is None:
            import httpx

            http = httpx.Client(follow_redirects=True, timeout=self.timeout)
        self._http = http
        self.cache = MediaCache(
            Path(cache_dir) if cache_dir else config.DATA_DIR / "media_cache",
            ttl_s=config.MEDIA_CACHE_TTL_S,
            clock=clock,
        )

    # ------------------------------------------------------------ 对外

    def enrich(self, incoming: Any) -> str:
        """把入站消息的附件/链接转述拼到原文后面；没有就原样返回。"""
        if not self.enabled:
            return str(getattr(incoming, "text", "") or "")

        text = str(getattr(incoming, "text", "") or "")
        notes: list[str] = []
        attachments = getattr(incoming, "attachments", None) or []
        if not isinstance(attachments, list):
            attachments = []

        image_count = 0
        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue
            content_type = str(attachment.get("content_type") or "").lower()
            url = str(attachment.get("url") or "")
            if content_type.startswith("image/"):
                if image_count >= self.max_images:
                    notes.append("（图片太多，后面的我没看）")
                    break
                image_count += 1
                notes.append(self.describe_image(url).as_note())
            elif content_type.startswith("video/"):
                notes.append(MediaDigest(kind="video").as_note())
            elif url:
                filename = str(attachment.get("filename") or "文件")
                notes.append(f"（用户发来一个文件：{filename}；我暂时读不了文件内容）")

        # 链接：代码块里的 URL 不抓（那多半是示例/文档，不是分享）
        if (
            config.MEDIA_LINK_METADATA_ENABLED
            and self.max_links > 0
            and "```" not in text
        ):
            for url in extract_urls(text)[: self.max_links]:
                notes.append(self.resolve_link(url).as_note())

        if not notes:
            return text
        body = "\n".join(notes)
        if not text.strip():
            return f"[用户分享的内容]\n{body}"
        return f"{text}\n\n[用户分享的内容]\n{body}"

    def describe_image(self, url: str) -> MediaDigest:
        """下载 + 视觉识别一张图。"""
        if not url:
            return MediaDigest(kind="image", ok=False, error="没有图片地址")
        key = self._key("image", url)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        if self.vision is None:
            return MediaDigest(
                kind="image", source=url, ok=False,
                error="当前没有可用的视觉模型（我不会假装看过）",
            )

        try:
            data, content_type, final_url = self._get(url, max_bytes=self.max_image_bytes)
        except MediaError as exc:
            return MediaDigest(kind="image", source=url, ok=False, error=str(exc))

        if not content_type.startswith("image/"):
            # QQ 的 CDN 有时不给 content-type；按 URL 后缀兜底
            suffix = Path(urlparse(final_url).path).suffix.lower()
            content_type = {
                ".png": "image/png", ".gif": "image/gif",
                ".webp": "image/webp",
            }.get(suffix, "image/jpeg")
        data_url = f"data:{content_type};base64,{base64.b64encode(data).decode('ascii')}"
        prompt = (
            "请用中文描述这张图片；如果有文字，逐字提取（不要漏关键数字）。"
            "看不清的地方说不确定，不要编造。"
            "不超过 200 字，不要分点、不要加粗、不要标题，像随口转述一样。"
        )
        try:
            description = self.vision.describe_image(
                data_url,
                prompt=prompt,
                max_tokens=config.MEDIA_VISION_MAX_TOKENS,
                detail="high",
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"[media] 看图失败：{type(exc).__name__}: {exc}")
            return MediaDigest(kind="image", source=url, ok=False, error=str(exc))

        # 再兜一层：即使模型超字数，也不要把长描述塞进记忆（后续每轮都会带 token）
        description = description.strip()
        if len(description) > 600:
            description = description[:599] + "…"

        digest = MediaDigest(
            kind="image", text=description, source=url,
            provider=getattr(self.vision, "name", "vision"),
        )
        if digest.text:
            self.cache.put(key, digest)
        return digest

    def resolve_link(self, url: str) -> MediaDigest:
        """抓链接的标题/描述。"""
        if not url:
            return MediaDigest(kind="link", ok=False, error="没有链接地址")
        key = self._key("link", url)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        if not is_public_url(url):
            return MediaDigest(kind="link", source=url, ok=False, error="不是公网链接")

        try:
            data, _content_type, final_url = self._get(
                url, max_bytes=2 * 1024 * 1024, user_agent=_GOOGLEBOT_UA
            )
            page = data.decode("utf-8", "replace")
        except MediaError as exc:
            return MediaDigest(kind="link", source=url, ok=False, error=str(exc))

        title, description = parse_link_html(page)
        if not title and not description:
            return MediaDigest(
                kind="link", source=final_url, ok=False,
                error="页面没有可读的标题/描述（可能需要登录或被反爬）",
            )
        digest = MediaDigest(
            kind="link", title=title, text=description or title,
            source=final_url, provider="link-metadata",
        )
        self.cache.put(key, digest)
        return digest

    # ------------------------------------------------------------ 内部

    @staticmethod
    def _key(kind: str, url: str) -> str:
        return hashlib.sha256(f"{kind}:{url}".encode("utf-8")).hexdigest()[:32]

    def _get(
        self,
        url: str,
        *,
        max_bytes: int,
        user_agent: str = _BROWSER_UA,
    ) -> tuple[bytes, str, str]:
        if not is_public_url(url):
            raise MediaError("不是公网链接（已拦截）")
        try:
            response = self._http.get(
                url,
                headers={"User-Agent": user_agent, "Accept-Language": "zh-CN,zh;q=0.9"},
                timeout=self.timeout,
                follow_redirects=True,
            )
        except Exception as exc:  # noqa: BLE001
            raise MediaError(f"下载失败（{type(exc).__name__}）") from exc

        status = int(getattr(response, "status_code", 0))
        if status >= 400:
            raise MediaError(f"下载失败（HTTP {status}）")
        content = getattr(response, "content", b"") or b""
        if len(content) > max_bytes:
            raise MediaError(f"内容太大（{len(content) // 1024} KB > 上限）")
        headers = getattr(response, "headers", {}) or {}
        content_type = str(headers.get("content-type") or "").split(";")[0].strip().lower()
        final_url = str(getattr(response, "url", url) or url)
        return content, content_type, final_url
