"""宿主接线验收：消息模型 + 话题线接进 `MindAdapter`（默认关）。

对应 `决策记录.md` 第 45.7 的"接进宿主"。

## 这个批次防什么

`MindAdapter` 是**主路径入口**（`client.on_message = adapter.handle_message`），
所以接线最怕两件事：

| 风险 | 后果 |
|---|---|
| **开关关着还在跑新代码** | 默认行为被改变（老用户莫名多出数据 / 变慢） |
| **旁路出错拖垮主路** | 消息模型崩了 → 用户收不到回复 |

**所以本批次最重的断言是这两条**：
1. 开关关 → `messages is None`，**消息模型一行代码都不跑**
2. 旁路抛异常 → **回复照发**

## 跑法

    python verify_im_adapter.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

_INJECTIONS = {
    "track_raises": lambda: _inject_track_raises(),
    "no_active_thread": lambda: _inject_no_active_thread(),
    "title_overlap_disabled": lambda: _inject_title_overlap_disabled(),
    "thread_ignored": lambda: _inject_thread_ignored(),
    "enabled_by_default": lambda: _inject_enabled_by_default(),
    "smalltalk_makes_thread": lambda: _inject_smalltalk_makes_thread(),
    "material_not_detected": lambda: _inject_material_not_detected(),
    "naturalize_off": lambda: _inject_naturalize_off(),
    "no_comma_split": lambda: _inject_no_comma_split(),
    "hard_cut_inside_quotes": lambda: _inject_hard_cut(),
    "no_probe_throttle": lambda: _inject_no_probe_throttle(),
    "tech_no_cap": lambda: _inject_tech_no_cap(),
    "fixed_idle_window": lambda: _inject_fixed_idle(),
}


def _inject_naturalize_off() -> None:
    """符号不再自然化：回复里会出现 %、ASCII 标点、** 这些"要找输入法"的东西。"""
    import im_adapter as ia

    ia.naturalize_chat_text = lambda text: text


def _inject_fixed_idle() -> None:
    """退回固定静默窗口（3 秒/6 秒一刀切）→ 打字慢的人永远被打断。"""
    import im_adapter as ia

    ia._share_idle_delay = lambda message_count, jitter_ratio=0.0: 6.0


def _inject_no_probe_throttle() -> None:
    """关掉追问节流 → 连续追问（实测出现过连续 6 轮"是 A 还是 B"）。"""
    import im_adapter as ia

    ia.MindAdapter._throttle_probe = lambda self, chat_id, text: text


def _inject_tech_no_cap() -> None:
    """技术类回复不设上限 → 又出现 273 字一大段。"""
    import im_adapter as ia

    ia.trim_technical_reply = lambda text, user_text: text


def _inject_hard_cut() -> None:
    """退回"按字数硬切"：会切进引号里（一个气泡开头是「，另一个是」）。"""
    import im_adapter as ia

    def patched(text, max_chars):
        raw = (text or "").strip()
        if not raw or len(raw) <= max_chars:
            return [raw] if raw else []
        return [raw[i: i + max_chars].strip()
                for i in range(0, len(raw), max_chars)
                if raw[i: i + max_chars].strip()]

    ia._split_long = patched


def _inject_no_comma_split() -> None:
    """关掉"按逗号拆气泡"：一句很长的话又会整块塞进一个气泡。"""
    import config

    config.MESSAGE_BUBBLE_MAX_CHARS = 0


def _inject_material_not_detected() -> None:
    """让"材料型分享"判不出来 → 审稿意见又被当成聊天记录，回一大段分析。

    这正是用户 2026-10-26 实测踩到的那次。
    """
    import im_adapter as ia

    ia.is_material_share = lambda text: False



def _inject_smalltalk_makes_thread() -> None:
    """寒暄也建线 → 用户会看到"你好"单独成一条逻辑线。"""
    from memory import message_model as mm

    mm._is_smalltalk = lambda text: False


def _inject_track_raises() -> None:
    """让旁路**每次都抛异常** → 必须仍然回复。

    ⚠️ 这个注入打的是 `handle_message` 里那层**独立 try**。
    `_track_message` 自己内部虽然也吞异常，但那是"它可知的失败"；
    注入一个直接 raise 的版本，验证的是"即使它整体崩了，主路也活着"。
    """
    from im_adapter import MindAdapter

    def boom(self, chat_id, text, platform_message_id):
        raise RuntimeError("注入：旁路崩了")

    MindAdapter._track_message = boom


def _inject_no_active_thread() -> None:
    """建线后**不设主线** → "新话题会切主线"这条会红。"""
    from store import message_store as ms

    ms.MessageStore.set_active_thread = lambda self, chat_id, thread_id, **kw: None


def _inject_title_overlap_disabled() -> None:
    """关掉"标题字面重合"这一路 → 第一条消息建的线**永远归不回去**。

    ⚠️ 这对应一个真实的设计缺口：第一条消息建线时 `entities` 是空的
    （中文无引号，`entity_extractor` 抽不出"某公司"），
    所以"我上次说的某公司那个事"只能靠标题重合找回来。
    关掉它，"消息归回了某公司线"会红 —— 那就是这个缺口在说话。
    """
    from memory import thread_router as tr

    tr._title_overlap = lambda text, threads: []


def _inject_thread_ignored() -> None:
    """`ingest` 丢掉 thread_id → 消息归不到线。"""
    from store import message_store as ms

    original = ms.MessageStore.ingest

    def patched(self, **kwargs):
        kwargs["thread_id"] = None
        return original(self, **kwargs)

    ms.MessageStore.ingest = patched


def _inject_enabled_by_default() -> None:
    """开关默认变成开 → "默认关"这条会红。"""
    import config

    config.MESSAGE_MODEL_ENABLED = True


def _inject_thread_ignored() -> None:
    """`ingest` 丢掉 thread_id → 消息归不到线。"""
    from store import message_store as ms

    original = ms.MessageStore.ingest

    def patched(self, **kwargs):
        kwargs["thread_id"] = None
        return original(self, **kwargs)

    ms.MessageStore.ingest = patched


def _inject_enabled_by_default() -> None:
    """开关默认变成开 → "默认关"这条会红。"""
    import config

    config.MESSAGE_MODEL_ENABLED = True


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


class FakePlatform:
    """假的平台：只记下发了什么。"""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def send_text(self, chat_id: str, text: str, reply_to: str = "") -> str:
        self.sent.append(text)
        return f"out-{len(self.sent)}"

    def update_card(self, chat_id: str, card: dict, reply_to: str = "") -> None:
        return None


class FakeIncoming:
    """假的一条入站消息（字段和 dbot/feishu.py 的 on_message 一致）。"""

    is_card_action = False

    def __init__(self, text: str, chat_id: str = "c1", message_id: str = "m1") -> None:
        self.text = text
        self.chat_id = chat_id
        self.message_id = message_id
        self.attachments: list[dict] = []


def make_mind() -> MagicMock:
    mind = MagicMock()
    mind.answer.return_value = MagicMock(reply="好的")
    return mind


def main() -> int:
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    import config
    from im_adapter import MindAdapter
    from store.message_store import MessageStore

    tmp = Path(tempfile.mkdtemp(prefix="scml_im_"))

    # ------------------------------------------------------------ 1
    section("1. ★★★ 开关关着时，消息模型一行都不跑")

    # ⚠️ 这里**故意显式传 `message_model_enabled=False`**，不再断言
    #    `config.MESSAGE_MODEL_ENABLED is False`（2026-10-25 改）。
    #    原因：那个断言其实是在测**本机 .env**，而不是代码行为 ——
    #    用户把开关打开（这是他的正当选择）之后，门禁会莫名其妙变红，
    #    而红的原因跟"开关关着时零开销"毫无关系。门禁不能依赖本机配置。
    mind = make_mind()
    platform = FakePlatform()
    # ★ "默认关"这条不能直接断言 `config.MESSAGE_MODEL_ENABLED is False`：
    #   那测的是**本机 .env**，用户把开关打开之后门禁会莫名其妙变红。
    #   真正要守的是"**没被显式打开时**不能自己变成开"——所以看显式值。
    raw_switch = config._raw("MESSAGE_MODEL_ENABLED")
    check("★★ 没被显式打开时，开关必须是关的（默认行为不能被悄悄改掉）",
          raw_switch is not None or config.MESSAGE_MODEL_ENABLED is False,
          f"显式值={raw_switch!r}，生效值={config.MESSAGE_MODEL_ENABLED}")
    imported_before = "memory.message_model" in sys.modules
    off = MindAdapter(mind, platform, log=lambda *_: None,
                      message_model_enabled=False)
    check("★★ 开关关 → messages 是 None（不建库）", off.messages is None)
    check("★★ 开关关 → 连 `memory.message_model` 都不 import（零开销）",
          ("memory.message_model" in sys.modules) == imported_before,
          "关着的时候模块被导入了")

    r = off.handle_message(FakeIncoming("你好", message_id="a1"))
    check("★★ 开关关 → 仍然正常回复", r == "out-1", f"实际 {r}")
    check("开关关 → mind.answer 被调用", mind.answer.called)
    check("开关关 → 平台收到了回复", platform.sent == ["好的"], str(platform.sent))

    # ------------------------------------------------------------ 2
    section("2. ★★★ 旁路出错**不能**影响回复")

    mind2 = make_mind()
    platform2 = FakePlatform()
    store2 = MessageStore(tmp / "raise.db")
    broken = MindAdapter(mind2, platform2, log=lambda *_: None, message_store=store2)
    # 注入见 _inject_track_raises；即使没注入，也验证"旁路异常被吞"
    r2 = broken.handle_message(FakeIncoming("随便说一句", message_id="a2"))
    check("★★★ 旁路抛异常时，用户**仍然收到回复**", r2 == "out-1", f"实际 {r2}")
    check("旁路出错后 platform 收到了回复", len(platform2.sent) == 1, str(platform2.sent))

    # ------------------------------------------------------------ 3
    section("3. ★ 开关打开后：消息落库 + 建线 + 切主线")

    mind3 = make_mind()
    platform3 = FakePlatform()
    store3 = MessageStore(tmp / "on.db")
    on = MindAdapter(mind3, platform3, log=lambda *_: None, message_store=store3)
    check("注入 store 后 messages 不是 None", on.messages is store3)

    # ⚠️ 第一条要用**引号**把实体标出来。
    # 不加引号的话表头是消息截断（	itle_source=truncated），
    # 而截断表头**不参与** 	itle_overlap 匹配（真实使用实测：
    # 让它参与会把澄清率推到 21%）。代价就是下面第 4 节那条测试要改。
    on.handle_message(FakeIncoming("「某公司」那边有消息了，让我等通知", message_id="b1"))
    counts = store3.counts()
    check("★ 消息落进了 raw_message", counts["raw_message"] == 1, str(counts))
    threads = store3.list_threads("c1")
    check("★ 建了一条话题线", len(threads) == 1, f"实际 {len(threads)} 条")
    check("★★ 新线被设成了当前主线（= git checkout）",
          store3.active_thread("c1") == threads[0]["thread_id"],
          f"实际 {store3.active_thread('c1')}")
    check("★★ 消息真的挂到了那条线上",
          len(store3.messages_of_thread(threads[0]["thread_id"])) == 1,
          f"实际 {len(store3.messages_of_thread(threads[0]['thread_id']))} 条")

    # ------------------------------------------------------------ 3b
    section("3b. ★★ 寒暄不建线（用户 2026-10-23 真机反馈）")

    talk_platform = FakePlatform()
    talk_store = MessageStore(tmp / "smalltalk.db")
    talk = MindAdapter(
        make_mind(), talk_platform, log=lambda *_: None, message_store=talk_store
    )
    talk.handle_message(FakeIncoming("在吗", message_id="s1"))
    check("★ 寒暄仍然落库（不丢消息）", talk_store.counts()["raw_message"] == 1,
          str(talk_store.counts()))
    check("★★ 寒暄没有新建话题线", talk_store.list_threads("c1") == [],
          str(talk_store.list_threads("c1")))
    check("★ 寒暄没有把某条线设成主线", talk_store.active_thread("c1") is None,
          str(talk_store.active_thread("c1")))

    talk.handle_message(FakeIncoming("「某公司」那边有消息了，让我等通知", message_id="s2"))
    check("★★ 寒暄之后说正事，只建一条线",
          len(talk_store.list_threads("c1")) == 1,
          str(talk_store.list_threads("c1")))

    # ------------------------------------------------------------ 3c
    section("3c. ★★ 一组图片：同一轮必须归到同一条线")

    img_store = MessageStore(tmp / "images.db")
    img_adapter = MindAdapter(
        make_mind(), FakePlatform(), log=lambda *_: None,
        message_store=img_store,
    )
    first = FakeIncoming("这是我的实习申请材料，帮我看看", message_id="i1")
    first.attachments = [{"content_type": "image/png", "url": "https://example.com/1.png"}]
    second = FakeIncoming("另外，这是一份完全不同的社团活动材料，帮我看看", message_id="i2")
    second.attachments = [{"content_type": "image/png", "url": "https://example.com/2.png"}]
    img_adapter.handle_message(first)
    img_adapter.handle_message(second)
    img_threads = img_store.list_threads("c1")
    check("★★ 两张图只建一条话题线", len(img_threads) == 1,
          str(img_threads))
    img_thread = img_threads[0]["thread_id"]
    check("★★ 第二张图继承第一张的线",
          len(img_store.messages_of_thread(img_thread)) == 2,
          str([m.get("thread_id") for m in img_store.messages_of_thread(img_thread)]))

    img_adapter.handle_message(FakeIncoming(
        "这2张 你重新说下你的看法", message_id="i3"
    ))
    check("★★ 紧接着图片的追问不切回旧线",
          len(img_store.list_threads("c1")) == 1
          and len(img_store.messages_of_thread(img_thread)) == 3,
          str(img_store.list_threads("c1")))

    # 分享缓冲：连发图片先接住，最后合并回答一次。
    share_mind = make_mind()
    share_platform = FakePlatform()
    share_store = MessageStore(tmp / "share_buffer.db")
    share_adapter = MindAdapter(
        share_mind, share_platform, log=lambda *_: None,
        message_store=share_store, share_buffer_enabled=True,
    )
    first_share = FakeIncoming("第一张", message_id="sh1")
    first_share.attachments = [{"content_type": "image/png", "url": "https://x/1"}]
    second_share = FakeIncoming("第二张", message_id="sh2")
    second_share.attachments = [{"content_type": "image/png", "url": "https://x/2"}]
    share_adapter.handle_message(first_share)
    share_adapter.handle_message(second_share)
    check("★★ 分享期间不立刻调用完整回答",
          share_mind.answer.call_count == 0, str(share_mind.answer.call_count))
    check("★ 分享期间不自动发“我在看”这类填充话",
          share_platform.sent == [], str(share_platform.sent))
    with share_adapter._share_lock:
        for timer in share_adapter._share_timers.values():
            timer.cancel()
    share_adapter._flush_share("c1")
    check("★★ 静默后只合并回答一次",
          share_mind.answer.call_count == 1, str(share_mind.answer.call_count))

    # ------------------------------------------------------------ 3c-2
    #
    # 2026-10-26 用户实测（真实 QQ）：他把**朋友的审稿意见**截图发过来，
    # 机器人一条气泡回了 222 字的逐条分析。原话：
    #   > 正常人的第一反应不都是说 我看完了 然后呢之类的，机器人直接上手分析了
    section("3c-2. ★★ 材料型分享：先接住，不逐条分析（长度上限比聊天记录小得多）")
    from im_adapter import (  # noqa: E402
        is_material_share, trim_material_reply, trim_share_reply,
    )

    material_text = (
        "[用户分享的内容]\n（图片内容：图片是评审表单，Q11要求详细评估论文，最少25字符。"
        "意见框写 Overall assessment: Definite reject；摘要称授权性能偏差小于3%，"
        "但 Table 1 显示 CIFAR-100 VGG16 从 69.86% clean 降到 64.15% authorized）"
    )
    check("★★ 审稿意见截图 → 判成「材料」", is_material_share(material_text) is True)
    check("★ 聊天记录不算材料（那是「给你看个乐子」，要给看法）",
          is_material_share("他说 我明天不来了 我：你又放我鸽子") is False)
    check("★ 用户明确要分析时不算（「你帮我看看怎么改」）",
          is_material_share("这是我的审稿意见，你帮我看看怎么改") is False)

    analysis = (
        "这个拒得站得住脚 理由抓的是硬伤 不是口味 / 摘要写偏差小于3% 表里 "
        "CIFAR-100 VGG16 从69.86掉到64.15 是5.71个点 这种是作者自己的数打自己脸 "
        "改摘要也救不回来 只能重做实验或者重写结论 / 另外还点了未授权准确率低于10% "
        "跟表1几项对不上 这个更麻烦 属于数据自洽问题"
    )
    material_trimmed = trim_material_reply(analysis, material_text)
    share_trimmed = trim_share_reply(analysis, material_text)
    check("★★ 材料型压到一句半（<=65 字），不是 220 字的长篇",
          len(material_trimmed) <= 65, f"{len(material_trimmed)} 字：{material_trimmed}")
    check("★★ 聊天记录型仍然是 220 字上限（两种场景不能一刀切）",
          len(share_trimmed) > 65, f"{len(share_trimmed)} 字")

    # 走一遍真实路径：连发两条→合并→材料型裁剪→只发一个气泡
    material_mind = make_mind()
    material_mind.answer.return_value = MagicMock(reply=analysis)
    material_platform = FakePlatform()
    material_adapter = MindAdapter(
        material_mind, material_platform, log=lambda *_: None,
        message_store=MessageStore(tmp / "material.db"), share_buffer_enabled=True,
    )
    with material_adapter._share_lock:
        material_adapter._share_buffers["c1"] = {
            "texts": [material_text, "朋友发来的"],
            "started_at": 0.0,
            "message_id": "mat1",
            "thread_id": None,
            "quote": False,
        }
    material_adapter._flush_share("c1")
    check("★★ 材料型：只发一个气泡", len(material_platform.sent) == 1,
          str(len(material_platform.sent)))
    check("★★ 材料型：气泡内容不超过一句半（不再是大段分析）",
          len(material_platform.sent[0]) <= 65,
          f"{len(material_platform.sent[0])} 字：{material_platform.sent[0]}")

    # ------------------------------------------------------------ 3c-3
    #
    # 2026-10-26 用户："活人聊天更喜欢方便快捷，很少会有人专门去找符号的" ——
    # 手机上要切输入法才打得出的符号（%、ASCII 标点、markdown）在闲聊里要换掉；
    # 而且一句话太长时**可以在逗号处断开**，不必等句号。
    section("3c-3. ★★ 符号自然化 + 按逗号拆气泡")
    from im_adapter import naturalize_chat_text, split_bubbles  # noqa: E402

    natural = naturalize_chat_text("偏差小于3% 差5.71个点, 这不就是**左右脑互搏**吗?")
    check("★★ 百分号换成中文数字说法（3% → 百分之三）",
          "百分之三" in natural and "%" not in natural, natural)
    check("★ ASCII 标点换成中文标点", "，" in natural and "？" in natural, natural)
    check("★ 去掉 markdown 的 ** （聊天里会原样显示成星号）",
          "**" not in natural, natural)
    check("★ 小数点不动（5.71 不是句子结束）", "5.71" in natural, natural)

    # 希腊字母 / 数学符号（用户："这些符号太难找了，直接说中文"）
    math = naturalize_chat_text("二分之π 和 √2，还有 x^2；α 和 β 都太难打了")
    check("★★ 希腊字母说中文（π → 派，α → 阿尔法）",
          "派" in math and "阿尔法" in math and "π" not in math
          and "α" not in math, math)
    check("★★ 数学符号说中文（√ → 根号，x^2 → x 的平方）",
          "根号" in math and "平方" in math, math)
    check("★★ @ 例外，原样保留（用户：这个不适合音译替代）",
          "a@b.com" in naturalize_chat_text("发我邮箱 a@b.com"), "邮箱被改坏了")

    bubbles = split_bubbles(
        "摘要里写偏差小于百分之3，结果实际实验差5.71个点，这不就是在左右脑互搏吗",
        max_bubbles=2,
    )
    check("★★ 一句太长时按逗号拆（不必等句号）", len(bubbles) == 2, str(bubbles))
    check("★★ 每个气泡都短（不是又塞成一大段）",
          all(len(b) <= 40 for b in bubbles), str([len(b) for b in bubbles]))

    # ------------------------------------------------------------ 3c-4
    #
    # 2026-10-27 用户实测："双引号一个在上一个气泡 一个在下一个气泡
    # 这很明显是强行拆分的"。根因是长句没标点时**按字数硬切**。
    section("3c-4. ★★ 气泡拆分不能切进引号里")
    quoted = ("那就不一样了 你要的不是性别 是“被喜欢”的那张门票 "
              "好看才有人要 不好看连性别都不够 是不是这个意思")
    qb = split_bubbles(quoted, max_bubbles=3)
    check("★★ 每个气泡里的引号都是成对的（不会一个在上、一个在下）",
          all(b.count("“") == b.count("”") for b in qb) and len(qb) >= 2,
          str(qb))
    check("★★ 「被喜欢」完整落在同一个气泡里",
          any("“被喜欢”" in b for b in qb), str(qb))

    sent = split_bubbles("他说「我不去。」然后我们就散了 这事到此为止", max_bubbles=3)
    check("★★ 引号内部的句号不当断句点", any("「我不去。」" in b for b in sent),
          str(sent))

    # 没有断点、又含引号的长段：宁可让它长，也不硬切
    long_no_break = "前面铺垫" + "很长" * 12 + "「关键那句」" + "后面补充" + "很长" * 12
    nb = split_bubbles(long_no_break, max_bubbles=3)
    check("★★ 找不到安全断点时不硬切（宁可一个气泡略长）",
          len(nb) == 1 and "「关键那句」" in nb[0], str([len(b) for b in nb]))

    # ------------------------------------------------------------ 3c-5
    #
    # 2026-10-27 从真机日志里量出来的两个问题：
    #   ① 30% 的回复结尾在追问，最长**连续 6 轮**都是"是 A 还是 B"（像审讯）；
    #   ② 技术/解释类回复**完全没有长度上限**，最长 273 字、拆成 3 个 90 字气泡。
    section("3c-5. ★★ 连续追问节流 + 技术类也要有长度上限")
    from im_adapter import (  # noqa: E402
        drop_last_probe, looks_like_probe, trim_technical_reply,
    )

    check("★★ 「是 A 还是 B」算追问",
          looks_like_probe("原来是自己代入那种 看的时候是解气 还是越看越堵") is True)
    check("★ 普通陈述不算追问", looks_like_probe("行 那就先这样吧") is False)
    check("★★ 追问在最后一行时，去掉那一行",
          drop_last_probe("听着都沉\n\n那你现在照镜子的时候 是先看你自己 还是先想起他们说的那句")
          == "听着都沉",
          repr(drop_last_probe("听着都沉\n\n那你现在照镜子的时候 是先看你自己 还是先想起他们说的那句")))
    check("★ 整句只有问句时不硬删（不能把话删光）",
          drop_last_probe("那阵子身边有人知道吗 还是全憋在心里")
          == "那阵子身边有人知道吗 还是全憋在心里")

    # 节流：连问 3 轮，第 3 轮改成陈述收尾
    throttle_mind = make_mind()
    throttle_platform = FakePlatform()
    throttle_adapter = MindAdapter(throttle_mind, throttle_platform,
                                   log=lambda *_: None)
    probe_reply = "听着都沉\n\n那你现在照镜子的时候 是先看你自己 还是先想起他们说的那句"
    outs = [throttle_adapter._throttle_probe("c1", probe_reply) for _ in range(3)]
    check("★★ 前两轮照常追问", looks_like_probe(outs[0]) and looks_like_probe(outs[1]),
          str(outs[:2]))
    check("★★ 第三轮不再追问（改成陈述收尾）", not looks_like_probe(outs[2]), outs[2])
    check("★★ 收尾时保留内容，只去掉问句", outs[2].strip() == "听着都沉", outs[2])

    # 技术类长度上限
    long_tech = ("因为现在这套东西里 她的“人格”其实存在两处 一处在模型的权重里 "
                 "一处在你们这段对话里 权重那部分不会变 但“记得你 认得你 跟你有来有回”"
                 "这些 全在上下文里 上下文一满 就得从最早的地方开始切 或者压缩成一段摘要 "
                 "早期的话被丢掉 回复语气马上就变 变得客气 变得陌生 你看着就像是换了个东西坐在那 "
                 "但它不是坏了 是没存下来 模型的底子本来就没有状态 每次开口 都得把你们的过去重新给它看一遍")
    cut = trim_technical_reply(long_tech, "为什么上下文满了就要觉得自己女儿要没了呢")
    # 容差 5 字：`trim_casual_reply` 会在截断处补一个省略号
    check("★★ 技术/解释类也设上限（273 字 → 180 字左右）",
          len(cut) <= 185, f"{len(cut)} 字")
    with_code = trim_technical_reply(long_tech + "\n```python\nprint(1)\n```", "报错")
    check("★★ 带代码块的**不截**（少一行就看不懂）",
          "```" in with_code and len(with_code) > 180, f"{len(with_code)} 字")

    # ------------------------------------------------------------ 3c-6
    #
    # 2026-10-27 用户："静默窗口建议长点 我还是打字跟不上机器人回复的速度
    # 可以改成 5 + (2^k - 1)"。
    section("3c-6. ★★ 静默窗口随消息条数指数加长（打字慢的人跟得上）")
    from im_adapter import _share_idle_delay  # noqa: E402

    delays = [round(_share_idle_delay(k), 1) for k in range(1, 6)]
    check("★★ 窗口按 5+(2^k-1) 增长：6/8/12/20/36",
          delays == [6.0, 8.0, 12.0, 20.0, 36.0], str(delays))
    check("★★ 越来越长（不是固定 3 秒/6 秒一刀切）",
          all(b > a for a, b in zip(delays, delays[1:])), str(delays))
    check("★ 第 1 条不会等太久（<= 8 秒，别让人干等）", delays[0] <= 8, str(delays[0]))

    # 生成中插话：立即接住，不等长回答结束。
    interrupt_platform = FakePlatform()
    interrupt_adapter = MindAdapter(
        make_mind(), interrupt_platform, log=lambda *_: None,
        message_store=MessageStore(tmp / "interject.db"),
    )
    interrupt_adapter._generating.add("c1")
    interrupt_adapter.notify_interjection(FakeIncoming("等一下 我补充一句", message_id="ij1"))
    check("★★ 插话不自动发“我在听”模板",
          interrupt_platform.sent == [], str(interrupt_platform.sent))
    check("★★ 插话被记下来，当前轮可丢弃",
          interrupt_adapter._take_interjection("c1") is True)

    # ------------------------------------------------------------ 3d
    section("3d. ★★ 回答上下文按当前逻辑线取，不是全塞最近 N 条")

    class ThreadMind:
        def __init__(self):
            self.calls = []

        def recent_history(self, session_id, limit=6, thread_id=None):
            return [{"role": "user", "content": f"线:{thread_id}"}] if thread_id else []

        def answer(self, text, *, session_id, history=None, thread_id=None,
                   recall_top_k=None):
            from types import SimpleNamespace

            self.calls.append({"thread_id": thread_id, "history": list(history or [])})
            return SimpleNamespace(reply="好")

    thread_mind = ThreadMind()
    thread_store = MessageStore(tmp / "thread_context.db")
    thread_adapter = MindAdapter(
        thread_mind, FakePlatform(), log=lambda *_: None,
        message_store=thread_store,
    )
    thread_adapter.handle_message(FakeIncoming("「某公司」那边有消息了", message_id="t1"))
    thread_adapter.handle_message(FakeIncoming("对了，考试的事我还想问", message_id="t2"))
    check("★★ 两次回答都带了自己的 thread_id",
          len(thread_mind.calls) == 2
          and all(c["thread_id"] for c in thread_mind.calls),
          str(thread_mind.calls))
    check("★★ 第二条回答的 history 只来自第二条线",
          thread_mind.calls[1]["history"] == [
              {"role": "user", "content": f"线:{thread_mind.calls[1]['thread_id']}"}
          ],
          str(thread_mind.calls[1]["history"]))

    # ------------------------------------------------------------ 4
    section("4. ★ 换个话题 → 开新线并切过去；再提旧话题 → 归回旧线")

    first_thread = threads[0]["thread_id"]
    on.handle_message(FakeIncoming("对了，考试的事我还想问", message_id="b2"))
    threads2 = store3.list_threads("c1")
    check("★ 第二条消息开了新线（共 2 条）", len(threads2) == 2, f"实际 {len(threads2)}")
    check("★ 主线切到了新线",
          store3.active_thread("c1") != first_thread,
          "主线没变，说明没切")

    # 提到旧话题（带实体"某公司"）→ 应该归回第一条线
    on.handle_message(FakeIncoming("我上次说的某公司那个事怎么样了", message_id="b3"))
    threads3 = store3.list_threads("c1")
    check("★ 提旧话题**没有**再开新线（仍是 2 条）",
          len(threads3) == 2, f"实际 {len(threads3)} 条")
    check("★★ 消息归回了某公司线",
          len(store3.messages_of_thread(first_thread)) >= 2,
          f"某公司线里有 {len(store3.messages_of_thread(first_thread))} 条")

    # ★★★ 代价：**截断表头不参与 	itle_overlap**
    #
    # 真实使用实测（24 条消息，澄清率 21%）里 4/5 的 clarify 是因为
    # 截断表头里全是直接回去那我先这种普通词，**任意一句话都能和
    # 好几条线重合**。
    #
    # 修法：只让 	itle_source == 'entity' 的表头参与匹配。
    # **代价**：没有实体的线（表头是截断的）**归不回去** —— 多开一条线。
    # 按宁漏不误原则，这个代价该接受（多一条线可纠正，烦人不可逆）。
    from memory.thread_router import Thread as _RT, route as _route

    trunc_threads = [_RT("t-trunc", "在吗 今天某门课小测直接给我干懵",
                         frozenset(), "truncated")]
    dec = _route("某门课小测直接给我干懵了", threads=trunc_threads,
                 active_thread_id=None)
    check("★★★ 截断表头**不**参与 title_overlap（否则澄清率会飙）",
          dec.signal != "title_overlap",
          f"实际 signal={dec.signal} why={dec.why}")

    ent_threads = [_RT("t-ent", "某公司", frozenset(), "entity")]
    dec2 = _route("某公司那个事", threads=ent_threads, active_thread_id=None)
    check("★★ 实体表头**能**参与匹配（这是它的价值）",
          dec2.signal in ("title_overlap", "entity"),
          f"实际 signal={dec2.signal}")

    # ------------------------------------------------------------ 4b
    section("4b. ★★ /new 换 epoch 但清掉当前主线（旧线不删）")

    reset_store = MessageStore(tmp / "new_clear.db")
    reset_adapter = MindAdapter(
        make_mind(), FakePlatform(), log=lambda *_: None,
        message_store=reset_store,
    )
    reset_adapter.handle_message(FakeIncoming("「某公司」那边有消息了", message_id="n1"))
    check("★ /new 前有主线", reset_store.active_thread("c1") is not None)
    reset_adapter.handle_message(FakeIncoming("/new", message_id="n2"))
    check("★★ /new 后当前主线清空", reset_store.active_thread("c1") is None,
          str(reset_store.active_thread("c1")))
    check("★★ /new 不删除旧话题线", len(reset_store.list_threads("c1")) == 1,
          str(reset_store.list_threads("c1")))

    # ------------------------------------------------------------ 5
    section("5. ★★ 判不出归属时：thread_id 可为 None，但**消息不能丢**")

    before = store3.counts()["raw_message"]
    on.handle_message(FakeIncoming("你还记得我上次说的那个计划吗", message_id="b4"))
    after = store3.counts()["raw_message"]
    check("★★ 判不出的消息也落库了", after == before + 1, f"{before} → {after}")

    orphans = [
        m for m in store3.messages_of_thread(first_thread)
        if m["text_raw"] == "你还记得我上次说的那个计划吗"
    ]
    check("★★ 它**没有**被硬塞进某公司线（宁可不归，也不误归）",
          orphans == [], f"实际被塞进了某公司线")

    # ------------------------------------------------------------ 6
    section("6. ★ 多个 chat 互不干扰")

    on.handle_message(FakeIncoming("我在学日语", chat_id="c2", message_id="d1"))
    check("★ c2 有了自己的线", len(store3.list_threads("c2")) == 1,
          f"实际 {len(store3.list_threads('c2'))}")
    check("★ c2 的线不影响 c1 的主线",
          store3.active_thread("c1") is not None
          and store3.active_thread("c1") != store3.active_thread("c2"),
          f"c1={store3.active_thread('c1')} c2={store3.active_thread('c2')}")

    # ------------------------------------------------------------ 7
    section("7. 接口兼容：老调用方式（不传 message_store）仍然能构造")

    legacy = MindAdapter(make_mind(), FakePlatform(), log=lambda *_: None,
                         message_model_enabled=False)
    check("不传 message_store → messages 是 None", legacy.messages is None)
    check("不传 message_store → 照样回复",
          legacy.handle_message(FakeIncoming("在吗", message_id="e1")) is not None)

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
