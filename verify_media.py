"""媒体理解验收：图片 OCR / 链接元数据 / 缓存 / 失败降级。

## 这个批次防什么

媒体层最容易"看起来能用，其实没接上"：

- **图片根本没送进视觉模型**（只说"我看得到"，其实是编的）；
- **同一张图反复下载/反复花钱**（缓存没生效）；
- **链接抓不到标题**（反爬/选择器变了，静默返回空）；
- **失败静默**（用户发图，机器人当没看见）。

## 跑法

    python verify_media.py
"""

from __future__ import annotations

import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

_INJECTIONS = {
    "no_vision": lambda: _inject_no_vision(),
    "no_cache": lambda: _inject_no_cache(),
    "link_dropped": lambda: _inject_link_dropped(),
    "vision_budget_too_low": lambda: _inject_vision_budget_too_low(),
}


def _inject_vision_budget_too_low() -> None:
    """视觉预算退回 600（reasoning 吃光，正文为空）。"""
    import config

    config.MEDIA_VISION_MAX_TOKENS = 600


def _inject_no_vision() -> None:
    """看图返回空（假装看了，其实没看）。"""
    from media_understanding import MediaDigest, MediaResolver

    MediaResolver.describe_image = lambda self, url: MediaDigest(
        kind="image", text="", source=url, ok=True
    )


def _inject_no_cache() -> None:
    """缓存永远 miss（同一张图反复下载/反复收费）。"""
    from media_understanding import MediaCache

    MediaCache.get = lambda self, key: None


def _inject_link_dropped() -> None:
    """链接解析永远失败（用户分享的链接被静默丢掉）。"""
    from media_understanding import MediaDigest, MediaResolver

    MediaResolver.resolve_link = lambda self, url: MediaDigest(
        kind="link", source=url, ok=False, error="injected"
    )


def _apply_injection() -> str:
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


_INJECTED = _apply_injection()


def check(label: str, ok: bool, detail: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"  [FAIL] {label} {detail}".rstrip())


def section(title: str) -> None:
    print(f"\n=== {title} ===")


# ---------------------------------------------------------------- 替身

class FakeResponse:
    def __init__(
        self, content: bytes = b"", *, status: int = 200,
        headers: dict | None = None, url: str = "",
    ) -> None:
        self.content = content
        self.status_code = status
        self.headers = headers or {}
        self.url = url


class FakeHTTP:
    def __init__(self, routes: dict[str, FakeResponse | Exception]) -> None:
        self.routes = routes
        self.calls: list[str] = []

    def get(self, url: str, **_kwargs) -> FakeResponse:
        self.calls.append(url)
        item = self.routes.get(url)
        if isinstance(item, Exception):
            raise item
        if item is None:
            return FakeResponse(status=404, url=url)
        if not item.url:
            item.url = url
        return item


class FakeVision:
    name = "fake-vision"

    def __init__(self, text: str = "图片里写着：大肥鱼，一条蹭饭的鱼") -> None:
        self.text = text
        self.calls: list[dict] = []

    def describe_image(self, image_url, *, prompt="", max_tokens=800, detail="high"):
        self.calls.append({
            "image_url": image_url, "prompt": prompt,
            "max_tokens": max_tokens, "detail": detail,
        })
        return self.text


@dataclass
class FakeIncoming:
    text: str = ""
    chat_id: str = "c2c:U1"
    message_id: str = "M1"
    attachments: list[dict] = field(default_factory=list)


IMAGE_URL = "https://example.com/a.png"
LINK_URL = "https://example.com/note"
HTML = """<html><head>
<script type="application/ld+json">
{"@context":"https://schema.org","@type":"article",
 "headline":"大肥鱼","description":"一条蹭饭的蓝色胖鱼。"}
</script></head><body></body></html>"""


def main() -> int:
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    from media_understanding import (
        MediaDigest, MediaResolver, extract_urls, is_public_url, parse_link_html,
    )

    # ------------------------------------------------------------ 1
    section("1. 纯函数：链接提取 / SSRF 拦截 / HTML 解析")
    check("能从一句话里抠出链接",
          extract_urls("看这个 https://example.com/a 很好笑") == ["https://example.com/a"])
    check("去掉链接尾部的句号", extract_urls("看 https://example.com/a。") == ["https://example.com/a"])
    check("公网 http(s) 放行", is_public_url("https://www.douyin.com/note/1"))
    check("localhost 拦截", not is_public_url("http://localhost:8000/x"))
    check("127.x 拦截", not is_public_url("http://127.0.0.1/x"))
    check("192.168.x 拦截", not is_public_url("http://192.168.1.2/x"))
    check("file:// 拦截", not is_public_url("file:///C:/x"))
    title, desc = parse_link_html(HTML)
    check("ld+json 里能取到标题", title == "大肥鱼", title)
    check("ld+json 里能取到描述", "蹭饭" in desc, desc)
    title2, desc2 = parse_link_html(
        '<html><head><meta property="og:title" content="OG 标题"/>'
        '<meta name="description" content="OG 描述"/></head></html>'
    )
    check("没有 ld+json 时回退到 og/meta",
          title2 == "OG 标题" and "OG 描述" in desc2, f"{title2}/{desc2}")

    # ------------------------------------------------------------ 2
    section("2. ★★ 图片：下载 → base64 data URL → 视觉模型")
    vision = FakeVision()
    http = FakeHTTP({IMAGE_URL: FakeResponse(
        b"\x89PNG\r\n\x1a\nfake", headers={"content-type": "image/png"}
    )})
    with tempfile.TemporaryDirectory() as tmp:
        resolver = MediaResolver(
            llm_client=vision, http=http, cache_dir=Path(tmp),
            log=lambda *_: None, clock=lambda: 1000.0, enabled=True,
        )
        incoming = FakeIncoming(
            "看看这个",
            attachments=[{"content_type": "image/png", "url": IMAGE_URL}],
        )
        enriched = resolver.enrich(incoming)
        check("★★ 图片被真的送进视觉通道（不是嘴硬）",
              len(vision.calls) == 1, f"视觉调用 {len(vision.calls)} 次")
        check("★ 送的是 base64 data URL",
              vision.calls[0]["image_url"].startswith("data:image/png;base64,"),
              vision.calls[0]["image_url"][:40])
        check("★ 图片描述被拼进对话", "图片内容" in enriched and "大肥鱼" in enriched, enriched)
        check("★ 原文保留", "看看这个" in enriched, enriched)

        # 第二次：缓存命中，不再下载/不再调视觉
        enriched2 = resolver.enrich(incoming)
        check("★★ 同一图片第二次走缓存（不重复花钱）",
              len(vision.calls) == 1 and len(http.calls) == 1,
              f"视觉 {len(vision.calls)} 次，HTTP {len(http.calls)} 次")
        check("缓存结果仍然可用", "大肥鱼" in enriched2)

    # ------------------------------------------------------------ 2b
    section("2b. ★★ 视觉预算被 reasoning 吃光 → 自动翻倍重试")

    from llm import DeepSeekClient
    import config

    client = DeepSeekClient(api_key="test")
    budgets: list[int] = []

    def fake_post(path, payload):
        budgets.append(int(payload["max_tokens"]))
        if len(budgets) <= 2:
            return {
                "choices": [{
                    "message": {"content": "", "reasoning_content": "先想很久"},
                    "finish_reason": "length",
                }],
                "usage": {},
            }
        return {
            "choices": [{
                "message": {"content": "看清了：SCML 测试 123", "reasoning_content": ""},
                "finish_reason": "stop",
            }],
            "usage": {},
        }

    client._post = fake_post
    text = client.describe_image("data:image/png;base64,x", max_tokens=3000)
    check("★★ 前两次空、第三次成功", "123" in text, text)
    check("★★ 自动翻倍重试（第三次预算 >= 12000）",
          len(budgets) == 3 and budgets[2] >= 12000, str(budgets))
    check("★ 默认视觉预算给足（>=2000）",
          config.MEDIA_VISION_MAX_TOKENS >= 2000,
          str(config.MEDIA_VISION_MAX_TOKENS))

    # ------------------------------------------------------------ 3
    section("3. ★★ 链接：抓标题/描述（抖音那类 SSR 元数据）")
    vision2 = FakeVision()
    http2 = FakeHTTP({LINK_URL: FakeResponse(
        HTML.encode("utf-8"), headers={"content-type": "text/html; charset=utf-8"}
    )})
    with tempfile.TemporaryDirectory() as tmp:
        resolver2 = MediaResolver(
            llm_client=vision2, http=http2, cache_dir=Path(tmp),
            log=lambda *_: None, clock=lambda: 1000.0, enabled=True,
        )
        digest = resolver2.resolve_link(LINK_URL)
        check("★ 链接解析成功", digest.ok is True, digest.error)
        check("★ 标题抓到了", digest.title == "大肥鱼", digest.title)
        check("★ 描述抓到了", "蹭饭" in digest.text, digest.text)
        enriched = resolver2.enrich(FakeIncoming(f"分享 {LINK_URL}"))
        check("★ 链接元数据拼进了对话", "链接" in enriched and "大肥鱼" in enriched, enriched)

    # ------------------------------------------------------------ 4
    section("4. ★ 视频/失败：如实说，不装懂")
    with tempfile.TemporaryDirectory() as tmp:
        resolver3 = MediaResolver(
            llm_client=FakeVision(), http=FakeHTTP({}), cache_dir=Path(tmp),
            log=lambda *_: None, clock=lambda: 1000.0, enabled=True,
        )
        video = resolver3.enrich(FakeIncoming(
            "", attachments=[{"content_type": "video/mp4", "url": "https://example.com/v.mp4"}]
        ))
        check("★★ 视频明确说看不了（不假装能看）",
              "看不了视频" in video, video)

        failed = MediaResolver(
            llm_client=FakeVision(),
            http=FakeHTTP({IMAGE_URL: FakeResponse(status=500)}),
            cache_dir=Path(tmp), log=lambda *_: None,
            clock=lambda: 1000.0, enabled=True,
        )
        note = failed.enrich(FakeIncoming(
            "", attachments=[{"content_type": "image/png", "url": IMAGE_URL}]
        ))
        check("★★ 图片下载失败要在回复里说出来（不静默）",
              "没读出来" in note, note)
        check("★★ 拦截内网链接要留痕",
              "不是公网链接" in failed.enrich(FakeIncoming("http://127.0.0.1/x")),
              failed.enrich(FakeIncoming("http://127.0.0.1/x")))

    # ------------------------------------------------------------ 5
    section("5. ★★★ 接缝：MindAdapter 真的把图片转述交给了记忆层")
    from im_adapter import MindAdapter
    from memory.mind import Answer

    class FakeMind:
        def __init__(self) -> None:
            self.seen: list[str] = []

        def answer(self, text, *, session_id, history=None, recall_top_k=None):
            self.seen.append(text)
            return Answer(reply="收到", session_id=session_id)

        def on_session_end(self, *, session_id):
            return {}

    class FakePlatform:
        name = "fake"
        supports_cq_code = False
        supports_emote_message = False
        split_bubbles = False

        def __init__(self) -> None:
            self.sent: list[str] = []

        def send_text(self, chat_id, text, reply_to=""):
            self.sent.append(text)
            return "mid"

        def update_card(self, chat_id, card, reply_to=""):
            return None

    vision3 = FakeVision()
    http3 = FakeHTTP({IMAGE_URL: FakeResponse(
        b"\x89PNG", headers={"content-type": "image/png"}
    )})
    with tempfile.TemporaryDirectory() as tmp:
        resolver4 = MediaResolver(
            llm_client=vision3, http=http3, cache_dir=Path(tmp),
            log=lambda *_: None, clock=lambda: 1000.0, enabled=True,
        )
        mind = FakeMind()
        platform = FakePlatform()
        adapter = MindAdapter(
            mind, platform, log=lambda *_: None,
            message_model_enabled=False, media_resolver=resolver4,
        )
        adapter.handle_message(FakeIncoming(
            "", attachments=[{"content_type": "image/png", "url": IMAGE_URL}]
        ))
        check("★★★ 记忆层收到的是图片转述（不是空文本）",
              bool(mind.seen) and "大肥鱼" in mind.seen[0], str(mind.seen))
        check("★ 用户收到了回复", platform.sent == ["收到"], str(platform.sent))

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 52}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"SCML-VERIFY passed={_passed} failed={_failed}")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
