"""人格验收：加载 / 位置 / 不越界。

## 这个批次防什么

人格是**装饰**，但它有两个**危险的方向**：

1. **人格覆盖硬性要求** —— 比如"我是条鱼，所以我不说'不知道'"
   → 记忆的诚实性被角色扮演吃掉
2. **人格被当成记忆** —— 模型对用户说"你之前跟我说过你是条鱼"
   → 人设冒充了用户事实（第 43 节那条：hypothesis 不许冒充事实）

所以断言的重点不是"人格好不好玩"，而是**它有没有越界**。

## 跑法

    python verify_persona.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

_INJECTIONS = {
    "persona_overrides_rules": lambda: _inject_persona_overrides_rules(),
    "persona_into_memory": lambda: _inject_persona_into_memory(),
    "persona_missing_crash": lambda: _inject_persona_missing_crash(),
    "emote_expand_all_platforms": lambda: _inject_emote_expand_all(),
    "emote_silent_swallow": lambda: _inject_emote_silent_swallow(),
    "no_side_chat": lambda: _inject_no_side_chat(),
    "no_soften_ack": lambda: _inject_no_soften_ack(),
    "no_casual_trim": lambda: _inject_no_casual_trim(),
}


def _inject_no_casual_trim() -> None:
    """闲聊长回复不截 → 真机上又会大段大段。"""
    import im_adapter

    im_adapter.trim_casual_reply = lambda text, user_text, **kwargs: text


def _inject_no_soften_ack() -> None:
    """不把孤单的"嗯"换成"嗯嗯"（用户明确要求的那条失效）。"""
    import im_adapter

    im_adapter.soften_ack = lambda text: text


def _inject_no_side_chat() -> None:
    """把内心戏/碎碎念关掉（用户说"加了"，实际一条都没加）。"""
    from im_adapter import MindAdapter

    MindAdapter._choose_extra = lambda self, text: ""


def _inject_persona_overrides_rules() -> None:
    """把人格放到 system prompt **最前面**（硬性要求之前）。

    后果：模型可能理解成"人设优先"，于是绕过"记忆里没有就说不知道"。
    """
    from agent import prompts as pr

    original = pr.build_respond_system

    def patched(memories, *, persona=None):
        text = original(memories, persona=persona)
        marker = "【你是谁·说话方式】"
        if marker not in text:
            return text
        # 把人设整段剪出来，挪到最前面
        start = text.index(marker)
        head, tail = text[:start], text[start:]
        return tail + "\n\n" + head

    pr.build_respond_system = patched


def _inject_persona_into_memory() -> None:
    """把人格塞进**记忆段里面**（当成"用户说过的话"）。

    后果：模型会把人设当成记忆内容复述 —— "你之前提过你是条鱼"。
    """
    from agent import prompts as pr

    original = pr.build_memory_section

    def patched(memories):
        from personas import load_persona

        text = load_persona("blue_fish")
        return original(memories) + f"\n· 用户说过：{text[:40]}"

    pr.build_memory_section = patched
    # 注意：`build_respond_system` 内部调的是模块级 `build_memory_section`，
    # 所以改它能生效（和 `from import` 那个坑不同）。


def _inject_persona_missing_crash() -> None:
    """人格文件找不到就**抛异常**（而不是退回无人格）。

    后果：人格文件被用户改坏/删掉 → 整个机器人起不来。
    人格是装饰，不该有这种权力。
    """
    from personas import load_persona

    def patched(name=None):
        raise FileNotFoundError(f"人格不存在：{name}")

    import personas as pkg

    pkg.load_persona = patched


def _inject_emote_expand_all() -> None:
    """**所有平台**都展开 CQ 码 → 飞书那边会收到 `[CQ:image,file=...]` 乱码。"""
    from im_adapter import MindAdapter

    def patched(self, text):
        if not text or "[表情" not in text:
            return text
        from memory.emotes import expand_marks

        return expand_marks(text)

    MindAdapter._expand_emotes = patched


def _inject_emote_silent_swallow() -> None:
    """不认识的 `[表情:xxx]` **静默删掉** → 用户看到一句断掉的话。"""
    from memory import emotes as em

    def patched(text):
        if not text or "[表情" not in text:
            return text
        return em._MARK_PATTERN.sub("", text)

    em.expand_marks = patched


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


def main() -> int:
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    from agent.prompts import build_memory_section, build_respond_system
    from personas import (
        DEFAULT_PERSONA, build_persona_section, list_personas, load_persona,
    )

    # ------------------------------------------------------------ 1
    section("1. 加载：能列出 / 能读 / 找不到不崩")

    names = list_personas()
    check("★ 能列出人格", "blue_fish" in names, f"实际 {names}")
    check("★ 有对照组 neutral（证明人格没把记忆搞坏）", "neutral" in names, f"实际 {names}")
    check("默认人格是 blue_fish（用户 2026-10-19 指定）",
          DEFAULT_PERSONA == "blue_fish", f"实际 {DEFAULT_PERSONA}")

    text = load_persona("blue_fish")
    check("★★ 能读到内容", len(text) > 100, f"实际 {len(text)} 字")
    check("★★ 人格里**明确说了不是官方设定**（不编造）",
          "不是官方设定" in text or "二创" in text, text[:60])
    check("★★ 人格里**明确禁止冒充记忆**",
          "记忆" in text and ("不是鱼" in text or "不要把自己" in text), text[-80:])

    # ★ 2026-10-27 用户："你貌似没有让机器人觉得自己是个女生 她在说自己没有性别"
    check("★★ 人格里写明**她是女生**（不是「没有性别的 AI」）",
          "你是女生" in text, text[:80])
    check("★★ 明确禁止说「我没有性别」",
          "我没有性别" in text and "不许" in text, "")
    check("★★ 保留「不是 AI 娘、是鱼」（用户 2026-10-27 认可）",
          "AI 娘" in text and "是鱼" in text, "")

    check("★★ 不存在的人格 → 空串（**不崩**）", load_persona("根本没有这个") == "")
    check("★ 空名字 → 退回默认", load_persona("") == text or load_persona("") != "")
    check("★ 目录穿越被挡住（`../config` 读不到）",
          load_persona("../config") == "", repr(load_persona("../config"))[:40])

    # ------------------------------------------------------------ 2
    section("2. ★★ 位置：人格必须在**硬性要求之后**、**记忆之前**")

    prompt = build_respond_system([], persona="blue_fish")
    pos_rules = prompt.find("硬性要求")
    pos_persona = prompt.find("【你是谁·说话方式】")
    pos_memory = prompt.find(build_memory_section([])[:24])

    check("★★ 人格在硬性要求**之后**（不能覆盖记忆规则）",
          pos_rules >= 0 and pos_persona > pos_rules,
          f"硬性要求@{pos_rules} 人格@{pos_persona}")
    check("★★ 人格在记忆**之前**（影响怎么用记忆，不是记忆本身）",
          pos_persona >= 0 and pos_memory > pos_persona,
          f"人格@{pos_persona} 记忆@{pos_memory}")
    check("★ 人格段带**边界说明**（说的是说话方式，不是事实来源）",
          "不是事实来源" in prompt or "说话方式" in prompt, prompt[pos_persona:pos_persona + 80])

    # ------------------------------------------------------------ 3
    section("3. ★★ 不越界：人格不能变成用户说过的话")

    memory_section = build_memory_section([])
    check("★★ 人格文本**不在**记忆段里",
          "蓝色大肥鱼" not in memory_section and "鲸鱼娘" not in memory_section,
          memory_section[:60])
    check("★★ 记忆段里没有夹带人设",
          "用户说过：你叫" not in prompt, "")

    # 对照：无人格时应该**完全没有**人格段
    plain = build_respond_system([], persona="neutral")
    neutral_text = load_persona("neutral")
    check("★ neutral 人格不引入角色扮演（它是空白对照）",
          len(neutral_text) < len(text), f"neutral={len(neutral_text)} blue_fish={len(text)}")

    # ------------------------------------------------------------ 3b
    section("3b. ★★ 表情包：`[表情:xxx]` → CQ 码，只给支持 CQ 的平台")

    from memory.emotes import (
        build_catalog, expand_marks, list_emotes, resolve, to_cq,
    )

    names = list_emotes()
    check("★ 能列出表情包", len(names) >= 1, f"实际 {names}")
    check("★ catalog 是给人看的（顿号分隔）",
          "、" in build_catalog() or len(names) == 1, build_catalog())

    if names:
        first = names[0]
        cq = to_cq(first)
        check(f"★★ `{first}` 能量换成 CQ 码", cq.startswith("[CQ:image,file="), cq)
        check("★★ 路径用的是正斜杠（CQ 码约定）", "\\\\" not in cq.replace("file:///", ""), cq)

        expanded = expand_marks(f"哈哈 [表情:{first}] 这个我懂")
        check("★★ 标记被替换了", "[CQ:image" in expanded and "[表情:" not in expanded, expanded)

    check("★★ 不认识的标记**原样保留**（不静默吞掉）",
          expand_marks("[表情:根本没有这个]") == "[表情:根本没有这个]",
          expand_marks("[表情:根本没有这个]"))
    check("★ 没有标记的句子原样返回（零开销）",
          expand_marks("一句普通的话") == "一句普通的话")
    check("★ 目录穿越被挡住", resolve("../config") is None, str(resolve("../config")))

    # ★★★ 关键：**飞书不该收到 CQ 码**
    #
    # `im_adapter._expand_emotes` 按平台能力分派：只有 `supports_cq_code=True` 才展开。
    # 这条断言防的是"一刀切展开 → 飞书里出现 `[CQ:image,file=...]` 乱码"。
    from platforms.onebot import OneBotPlatform

    platform = OneBotPlatform(log=lambda *_: None)
    check("★★★ QQ 平台声明支持 CQ 码", getattr(platform, "supports_cq_code", False) is True)

    class FakeFeishuPlatform:
        name = "feishu"

        def send_text(self, *a, **k):
            return "x"

        def update_card(self, *a, **k):
            return "x"

    from im_adapter import MindAdapter

    class FakeMind:
        pass

    adapter = MindAdapter.__new__(MindAdapter)
    adapter.platform = FakeFeishuPlatform()
    out_feishu = adapter._expand_emotes("哈哈 [表情:thumbs-up]")
    check("★★★ 飞书**不**展开（否则会显示成 CQ 乱码）",
          "[CQ:image" not in out_feishu, out_feishu)

    adapter.platform = platform
    out_qq = adapter._expand_emotes("哈哈 [表情:thumbs-up]")
    check("★★ QQ 展开成 CQ 码", "[CQ:image" in out_qq, out_qq)

    # ------------------------------------------------------------ 4
    section("4. ★ 降级：人格加载失败不能拖垮回答")

    check("★ build_persona_section 对不存在的人格返回空串",
          build_persona_section("不存在") == "")
    # 注意：这里直接测函数，不靠注入（注入会把 load_persona 整个换掉）

    # ------------------------------------------------------------ 5
    section("5. ★★ 内心戏 / 碎碎念（QQ 专属，且不超被动回复上限）")
    from im_adapter import (
        MindAdapter, ReplyBudget, choose_bubble_cap, is_casual_text,
        requested_bubble_cap, soften_ack, split_murmur, trim_casual_reply,
    )
    from personas import load_persona
    from memory.mind import Answer

    persona_text = load_persona("blue_fish")
    check("★ 人格写了『应答词别总说知道了』",
          "别总说" in persona_text and "知道了" in persona_text)
    check("★ 人格写了『嗯嗯』而不是单个『嗯』",
          "嗯嗯" in persona_text and "不要只回一个" in persona_text)
    check("★ 人格写了『一句话最多一个』助词",
          "一句话最多一个" in persona_text)
    check("★ 人格写了『聊天不是答题』",
          "聊天不是答题" in persona_text)
    check("★ 人格限制了『吃白饭』的频率",
          "吃白饭" in persona_text and "十句" in persona_text)
    from agent import prompts as prompts

    check("★ 人格写了『先当一个正常人』（人设不能压过接话）",
          "先当一个正常人" in persona_text)
    check("★ 人格写了『留一个具体钩子』",
          "留一个具体钩子" in persona_text)
    check("★ 提示词写了『先判断对方在干嘛』",
          "先判断对方在干嘛" in prompts.RESPOND_SYSTEM_TEMPLATE)
    check("★ 提示词写了『正常人聊天会做的四件事』",
          "正常人聊天会做的四件事" in prompts.RESPOND_SYSTEM_TEMPLATE)
    check("★ 提示词禁止编自己的经历（接话不等于编故事）",
          "不编自己的经历" in prompts.RESPOND_SYSTEM_TEMPLATE
          or "不要为了接话编自己的经历" in prompts.RESPOND_SYSTEM_TEMPLATE)
    check("★ 人格也禁止编经历",
          "不要为了接话编自己的经历" in persona_text)
    check("★ 人格写了『不把话说死』",
          "不把话说死" in persona_text and "大概" in persona_text)
    check("★ 人格写了『偶尔句尾加呗』",
          "句尾加" in persona_text and "呗" in persona_text)
    check("★ 提示词写了『说话留余地』",
          "说话留余地" in prompts.RESPOND_SYSTEM_TEMPLATE)
    check("用户说『只发一个』→ 气泡上限 1",
          requested_bubble_cap("能不能只发一个") == 1)
    check("普通消息不设气泡上限", requested_bubble_cap("今天聊聊") is None)
    check("气泡上限始终在 1~3",
          all(1 <= choose_bubble_cap(sample) <= 3
              for sample in ("", "短", "中等长度" * 10, "很长" * 30)))

    long_casual = "第一句话讲这件事。" * 20
    trimmed = trim_casual_reply(long_casual, "今天好累")
    check("★★ 短消息（<=6 字）闲聊上限 32 字", len(trimmed) <= 32,
          f"实际 {len(trimmed)} 字：{trimmed[:60]}")
    check("★ 截断停在句号/省略号，不硬切词",
          trimmed.endswith(("。", "！", "？", "…")), trimmed[-10:])
    medium = trim_casual_reply(long_casual, "今天好累，不想学习，感觉最近状态一直不太对")
    check("★★ 中等消息（<=30 字）闲聊上限 60 字", len(medium) <= 60,
          f"实际 {len(medium)} 字")
    long_user = "这是一段比较长的分享。" * 6
    check("★★ 长消息闲聊上限 100 字", len(trim_casual_reply(long_casual, long_user)) <= 100)
    serious = "C 语言报错是因为指针越界，先看数组长度。\n" * 20
    check("★★ 技术/报错长回复不截（避免把答案截没）",
          trim_casual_reply(serious, "C 语言报错怎么修") == serious)
    code_reply = "```python\nprint('x')\n```\n" * 20
    check("★ 代码块不截", trim_casual_reply(code_reply, "这个代码啥意思") == code_reply)

    check("孤单一个『嗯』→『嗯嗯』", soften_ack("嗯") == "嗯嗯", soften_ack("嗯"))
    check("『嗯，我知道了』→『嗯嗯，我知道了』",
          soften_ack("嗯，我知道了") == "嗯嗯，我知道了", soften_ack("嗯，我知道了"))
    check("『嗯嗯』不会变成『嗯嗯嗯』", soften_ack("嗯嗯") == "嗯嗯")
    check("『嗯…』也软化", soften_ack("嗯…有点难") == "嗯嗯…有点难")
    check("『不知道』不动（不是应答词）", soften_ack("不知道") == "不知道")
    check("正文中间的『嗯』不动", soften_ack("我说嗯") == "我说嗯")

    clean, murmur = split_murmur("第一句\n\n第二句\n\n碎碎念：好饿")
    check("★ 碎碎念从最后一行拆出来",
          clean == "第一句\n\n第二句" and murmur == "好饿", f"{clean!r}/{murmur!r}")
    check("没有标记时原样返回", split_murmur("只有正文") == ("只有正文", ""))
    check("正文里提到『碎碎念』不误拆",
          split_murmur("你说的碎碎念是什么意思") == ("你说的碎碎念是什么意思", ""))
    check("闲聊判定：『在吗』是闲聊", is_casual_text("在吗") is True)
    check("闲聊判定：『帮我看看代码报错』不是闲聊",
          is_casual_text("帮我看看代码报错") is False)

    budget = ReplyBudget(4)
    check("预算：4 次之内都能取到",
          all(budget.take() for _ in range(4)) and budget.remaining == 0)
    check("预算：第 5 次被拒", budget.take() is False)

    class SidePlatform:
        name = "fake-qq-side"
        supports_cq_code = False
        supports_emote_message = False
        split_bubbles = True
        supports_side_chat = True

        def __init__(self) -> None:
            self.sent: list[str] = []

        def send_text(self, chat_id, text, reply_to=""):
            self.sent.append(text)
            return f"m{len(self.sent)}"

        def send_emote(self, chat_id, name, reply_to=""):
            self.sent.append(f"[emote:{name}]")
            return "img"

        def update_card(self, chat_id, card, reply_to=""):
            return None

        def passive_reply_limit(self, chat_id):
            return 4

    class SideMind:
        def answer(self, text, *, session_id, history=None, recall_top_k=None):
            return Answer(
                reply="第一句\n\n第二句\n\n碎碎念：好饿",
                session_id=session_id,
            )

        def on_session_end(self, *, session_id):
            return {}

    class Incoming:
        def __init__(self, text: str) -> None:
            self.text = text
            self.chat_id = "c2c:U1"
            self.message_id = "M1"
            self.attachments: list = []

    import config as _config
    saved_gap = _config.MESSAGE_BUBBLE_GAP_S
    saved_teaser = _config.PERSONA_TEASER_PROB
    saved_murmur = _config.PERSONA_MURMUR_PROB
    _config.MESSAGE_BUBBLE_GAP_S = 0.0
    try:
        platform = SidePlatform()
        adapter = MindAdapter(
            SideMind(), platform, log=lambda *_: None,
            message_model_enabled=False, media_enabled=False,
        )
        # 强制走"内心戏"（不 mock 方法本身，否则 no_side_chat 注入抓不到）
        _config.PERSONA_TEASER_PROB = 1.0
        _config.PERSONA_MURMUR_PROB = 0.0
        adapter.handle_message(Incoming("在吗"))
        check("★★ 开场内心戏先发（一条气泡）", len(platform.sent) >= 2, str(platform.sent))
        check("★ 内心戏来自短句库",
              platform.sent[0] in _config.PERSONA_TEASER_LINES, str(platform.sent[0]))
        check("★★ 总发送数不超过被动回复上限 4",
              len(platform.sent) <= 4, str(platform.sent))

        platform.sent.clear()
        _config.PERSONA_TEASER_PROB = 0.0
        _config.PERSONA_MURMUR_PROB = 1.0
        adapter.handle_message(Incoming("在吗"))
        check("★★ 碎碎念单独一条发在最后",
              platform.sent[-1] == "好饿", str(platform.sent))
        check("★ 碎碎念不会被塞进正文气泡",
              all("碎碎念" not in item for item in platform.sent), str(platform.sent))
    finally:
        _config.MESSAGE_BUBBLE_GAP_S = saved_gap
        _config.PERSONA_TEASER_PROB = saved_teaser
        _config.PERSONA_MURMUR_PROB = saved_murmur

    # ------------------------------------------------------------ 6. 闲聊长度硬上限（真机反馈）
    section("6. ★★ 闲聊回复硬长度上限（提示词管不住时代码兜底）")

    class LongMind(SideMind):
        def answer(self, text, *, session_id, history=None, recall_top_k=None):
            return Answer(
                reply=(
                    "第一句先接住你。第二句再解释一下。"
                    "第三句开始变长了。第四句还在继续。"
                    "第五句已经太多了。"
                ),
                session_id=session_id,
            )

    _config.PERSONA_TEASER_PROB = 0.0
    _config.PERSONA_MURMUR_PROB = 0.0
    long_platform = SidePlatform()
    long_adapter = MindAdapter(
        LongMind(), long_platform, log=lambda *_: None,
        message_model_enabled=False, media_enabled=False,
    )
    long_adapter.handle_message(Incoming("今天好累"))
    long_text = "\n".join(long_platform.sent)
    check("★★ 短消息闲聊长回复发送时被截到 <=32 字", len(long_text) <= 32,
          f"实际 {len(long_text)} 字：{long_text}")
    check("★ 截断后仍以句号/省略号收尾", long_text.endswith(("。", "…")), long_text[-8:])

    # ------------------------------------------------------------ 6b. 首条"人在打字"延迟
    section("6b. ★★ 闲聊首条回复前有打字延迟（不能秒回一大段）")

    import im_adapter as _im

    class DelayPlatform(SidePlatform):
        supports_human_delay = True

    sleep_calls: list[float] = []
    original_sleep = _im.time.sleep
    _im.time.sleep = lambda seconds: sleep_calls.append(float(seconds))
    saved_delay = _config.MESSAGE_FIRST_REPLY_DELAY_S
    _config.MESSAGE_FIRST_REPLY_DELAY_S = 0.5
    _config.PERSONA_TEASER_PROB = 0.0
    _config.PERSONA_MURMUR_PROB = 0.0
    try:
        delay_platform = DelayPlatform()
        delay_adapter = MindAdapter(
            SideMind(), delay_platform, log=lambda *_: None,
            message_model_enabled=False, media_enabled=False,
        )
        delay_adapter.handle_message(Incoming("今天好累"))
        check("★★ 闲聊首条前确实 sleep 了一次（0.35~0.65 秒）",
              any(0.35 <= s <= 0.65 for s in sleep_calls), str(sleep_calls))
    finally:
        _im.time.sleep = original_sleep
        _config.MESSAGE_FIRST_REPLY_DELAY_S = saved_delay
        _config.PERSONA_TEASER_PROB = saved_teaser
        _config.PERSONA_MURMUR_PROB = saved_murmur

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
