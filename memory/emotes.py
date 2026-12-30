"""表情包：把 `[表情:名字]` 变成平台认识的写法。

## 两种平台，两条路

| 平台 | 做法 | 为什么 |
|---|---|---|
| OneBot 11（旧） | 拼 CQ 码进**同一条文本** | OneBot 的 `message` 字段支持 CQ 码 |
| QQ 官方 API v2 | **文字一条、图片一条**（`msg_type=7`） | 官方接口不认 CQ 码，图片必须先上传拿 `file_info` |

所以这里只负责**认出标记、找到文件**，怎么发由平台决定：

- `expand_marks(text)` → 给 OneBot 用（`[CQ:image,file=...]`）
- `split_marks(text)  → (干净文字, [表情名])` → 给官方接口用（文字和图片分开发）

## 表情包从哪来

`emotes/` 目录，**用户自己往里丢就行**：

```
emotes/
  thinking.gif
  thumbs-up.gif
  gaming.gif
  (你想加什么就加什么：.gif / .png / .jpg)
```

## ⚠️ 文件名约定

`[表情:thumbs-up]` 里的名字 = **文件名（不带扩展名）**。
所以文件名要**能看懂、不含空格**（`thumbs-up` 而不是 `thumbs up`）。
"""

from __future__ import annotations

import re
from pathlib import Path

# 表情包目录（和 personas/ 并列）
EMOTE_DIR = Path(__file__).resolve().parent.parent / "emotes"

# 支持的图片扩展名
_IMAGE_SUFFIXES = (".gif", ".png", ".jpg", ".jpeg", ".webp")

# 标记格式：`[表情:thumbs-up]`
_MARK_PATTERN = re.compile(r"\[表情[:：]\s*([A-Za-z0-9_\-]+)\s*\]")

# OneBot 的 CQ 码（`file` 用绝对路径）
_CQ_TEMPLATE = "[CQ:image,file={path}]"


def list_emotes() -> list[str]:
    """列出可用表情的名字（文件名去扩展名）。目录不存在就返回空列表。"""
    if not EMOTE_DIR.exists():
        return []
    names = {
        p.stem for p in EMOTE_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in _IMAGE_SUFFIXES
    }
    return sorted(names)


def resolve(name: str) -> Path | None:
    """按名字找文件；**找不到返回 None**（不崩）。

    防目录穿越：只允许字母数字下划线连字符（和 `personas` 一个规矩）。
    """
    safe = "".join(ch for ch in (name or "") if ch.isalnum() or ch in "-_")
    if not safe or not EMOTE_DIR.exists():
        return None
    for suffix in _IMAGE_SUFFIXES:
        candidate = EMOTE_DIR / f"{safe}{suffix}"
        if candidate.is_file():
            return candidate
    return None


def to_cq(name: str) -> str:
    """`"thumbs-up"` → `"[CQ:image,file=file:///E:/.../thumbs-up.gif]"`。

    找不到文件时返回**空串**（调用方据此决定"那就不发图"）。
    """
    path = resolve(name)
    if path is None:
        return ""
    # Windows 路径里的反斜杠要转成正斜杠（CQ 码的约定）
    uri = path.as_posix()
    return _CQ_TEMPLATE.format(path=uri)


def expand_marks(text: str) -> str:
    """把文本里的 `[表情:xxx]` 替换成 CQ 码。

    - 认识的 → 换成 CQ 码
    - **不认识的 → 原样保留**（不假装成功，也不静默吞掉）
    - 没有标记 → 原样返回（零开销）
    """
    if not text or "[表情" not in text:
        return text

    def _replace(match: re.Match[str]) -> str:
        cq = to_cq(match.group(1))
        return cq if cq else match.group(0)

    return _MARK_PATTERN.sub(_replace, text)


def split_marks(text: str) -> tuple[str, list[str]]:
    """把文本里的 `[表情:xxx]` 摘出来，返回 `(干净文字, [名字, ...])`。

    - **认识的、不认识的都摘** —— 认不认识由平台去判断（`resolve` 找不到就不发图）。
      这样平台侧不会把标记原样发出去（`[表情:xxx]` 显示给用户很难看）。
    - 没有标记 → `(原样, [])`，零开销。

    ⚠️ 只删标记本身，不动其它文字；标记留下的连续空格会压成一个。
    """
    if not text or "[表情" not in text:
        return text, []

    names: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        names.append(match.group(1))
        return ""

    cleaned = _MARK_PATTERN.sub(_replace, text)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
    return cleaned, names


def build_catalog() -> str:
    """给 prompt 用的表情清单（没人格/没表情时返回空串）。"""
    names = list_emotes()
    if not names:
        return ""
    return "、".join(names)
