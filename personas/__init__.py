"""人格（persona）：让"回答的人"有稳定的说话方式。

## 为什么要单独一层

用户 2026-10-19：

> 测试也是要人格的。默认用**蓝色大肥鱼**的人格。人格支持**一键切换**。

人格和记忆是**两件事**：

| | 管什么 | 存在哪 |
|---|---|---|
| **记忆** | "这个人说过什么" | `store/`（库） |
| **人格** | "**回答的人**怎么说话" | `personas/*.md`（文件） |

人格**绝不能进记忆** —— 否则会被当成"用户的信念"存下来（第 43 节那条：
`status=hypothesis` 的东西不许冒充用户事实）。

## 为什么是 Markdown 文件而不是代码

- 用户要能**自己改**（"我觉得这句太油了"）
- 改完不用重启代码逻辑，重载就行
- 版本管理里能看到"人格是怎么演变的"

## 一键切换

```bash
python launch_qq.py --persona neutral      # 换一个人格
```

或者改 `.env` 里的 `SCML_PERSONA=...`。
"""

from __future__ import annotations

from pathlib import Path

# 人格文件目录
PERSONA_DIR = Path(__file__).resolve().parent

# 默认人格（用户指定的）
DEFAULT_PERSONA = "blue_fish"


def list_personas() -> list[str]:
    """列出所有可用人格（文件名去掉 `.md`）。"""
    if not PERSONA_DIR.exists():
        return []
    return sorted(p.stem for p in PERSONA_DIR.glob("*.md"))


def load_persona(name: str | None = None) -> str:
    """读一个人格文件，返回它的文本；**找不到就返回空串**（不崩）。

    ## 为什么"找不到"不抛异常

    人格是**装饰**，不是关键路径。人格文件坏了/名字写错了，
    正确的行为是"用无人格的默认提示词继续回答"，不是"整个机器人起不来"。

    **但静默失败不行** —— 所以调用方要 log 一句"人格没找到"。
    """
    target = (name or DEFAULT_PERSONA).strip() or DEFAULT_PERSONA
    # 防目录穿越：只允许字母数字下划线连字符
    safe = "".join(ch for ch in target if ch.isalnum() or ch in "-_")
    if not safe:
        return ""
    path = PERSONA_DIR / f"{safe}.md"
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def build_persona_section(name: str | None = None) -> str:
    """把人格包装成 system prompt 里的一段；没有就返回空串。

    包装里带一句**边界说明**（"人格是说话方式，不是事实来源"）——
    防止模型把自己的设定（"我是条鱼"）当成用户的记忆说出来。
    """
    text = load_persona(name)
    if not text:
        return ""

    # ★ 动态列表情包（用户随时往 `emotes/` 里加，这里自动跟着变）
    emote_section = ""
    try:
        from memory.emotes import build_catalog

        catalog = build_catalog()
        if catalog:
            emote_section = (
                "\n\n【表情包】\n"
                f"你可以发这些表情：{catalog}\n"
                "用法：在回复里写 `[表情:名字]`，它会被换成真正的图片。\n"
                "⚠️ **别每句都发** —— 一条回复最多一个，而且只在真的合适时。\n"
                "⚠️ 不要为了发图而发图；文字说不清时才用。\n"
            )
    except Exception:  # noqa: BLE001
        emote_section = ""

    return (
        "\n\n【你是谁·说话方式】\n"
        "下面这段描述的是**你怎么说话**，不是事实来源：\n"
        "它不能覆盖上面对记忆的要求，也不能变成'你记得的事'。\n\n"
        f"{text}\n"
        f"{emote_section}"
    )
