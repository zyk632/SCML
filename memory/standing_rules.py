"""常驻偏好（Standing Rules）：每轮都生效，不靠检索。

## 为什么单独一层

“少用句号”“别叫您”“先给结论”这类要求，和当前问题在语义上不相似：
用户问“今天天气”，向量检索不会把“标点偏好”排到前面；排不上就不进 prompt。
所以它们不能放在 L2/L0 的“相关记忆”里，必须每轮固定注入。

## 边界

- 只收**用户明确要求**（“以后/每次/记住/别再”或明确纠正）；
- 只收**长期有效**的表达风格/边界，不收任务状态和事实；
- 先只做 private；shared 常驻规则要人工治理，不能从聊天自动提升；
- 规则是用户自己的指令，不是第三方内容；仍然做长度/换行/边界中和。
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

# 聊天标点偏好
_PUNCT_WORDS = re.compile(r"(标点|句号|逗号)")
_PUNCT_LESS = re.compile(
    r"(少|别|不要|不用|尽量|最好).{0,14}(标点|句号|逗号)"
    r"|(标点|句号|逗号).{0,14}(少|别|不要|不用|尽量|最好)"
)
_PUNCT_RESTORE = re.compile(
    r"(正常|恢复|不用再|不必).{0,10}(用|打|加).{0,8}(标点|句号|逗号)"
    r"|(标点|句号|逗号).{0,8}(正常|恢复)"
)
# 长度/啰嗦
_LENGTH = re.compile(
    r"(别|不要|少|控制).{0,10}(太长|长|啰嗦|废话|展开)"
    r"|(短一点|简短|说重点|先给结论)"
)
# 称呼
_ADDRESS = re.compile(r"(别|不要)?叫我(.{1,12})")
# 明确长期指令（兜底）
#
# ⚠️ 2026-10-27 修：原来只要句子里有"以后"就收成常驻规则，于是
#     "我还想着我设计的这个记忆系统**以后**能在具身智能上起到大作用"
#     被存成了一条偏好 —— 那是在说**他将来的打算**，不是给机器人的指令。
#     现在要求"以后/每次"后面跟的是**要求**（要/别/不要/少/多/必须…），
#     "以后能/以后会/以后想"这类 Forecast 不算。
_EXPLICIT = re.compile(
    r"(以后|从今往后)\s*(要|别|不要|再|少|多|得|必须|请|记住|回答|说话|用|写)"
    r"|每次[^，。！？]{0,8}(都|要|别|不要|给我)"
    r"|记住[：:，,]?"
)

# 分享聊天记录/多张图时怎么回应
_CHAT_LOG = re.compile(r"(聊天记录|聊天截图|聊天内容)")
_CHAT_LOG_HINT = re.compile(r"(怎么看|怎么评价|每句话|逐句|逐条|一张一张|分析)")

_PUNCT_VALUE = "聊天文本少用句号/逗号，尽量用空格断句；代码和必要标点不受影响。"
_LENGTH_VALUE = "回复尽量短，先给结论；不要展开成教程或长列表。"
_CHAT_LOG_VALUE = (
    "用户发聊天记录/截图并问“怎么看”时，先回答他真正问的问题；"
    "不要逐句、逐条、逐张分析。可以表达自己的看法、赞同或不赞同，"
    "但不要写成点评清单。图片/聊天记录里已经出现的内容（谁说了什么、"
    "你怎么回的）不要反问用户；只有确实缺失或看不清时才问。"
)

# 基类行为：所有用户、所有会话都生效；由服务在租户初始化时种入。
BASE_RULES: dict[str, tuple[str, int]] = {
    "response.share_take": (
        # 2026-10-26 用户第三次澄清：**只发图也给看法**这件事只适用于
        # "能明显看出在讨论什么"的聊天记录/软件截图；审稿意见那种"没说有什么争论"
        # 的材料不需要自动分析。
        "用户发聊天记录/截图、能看出在讨论什么事时，给 2~3 句自己的看法"
        "（可以具体肯定某一句），末尾留一个钩子；不要逐句、逐张分析。",
        84,
    ),
    # ★ 材料型（2026-10-26）：用户原话——
    #   > 像我刚刚发的那个审稿意见 并没有说明有什么争论之类的 就不用自动分析的
    #   > 你就直接一句简短的话来说明一下你的看法 不超过 10 个字左右
    #   > 比如说回应你朋友这个审稿质量不错
    #   > 并不是说不让你分析 但是你分析的太长了
    # 以及他给的一个"好回答"示例（两个气泡）：
    #   摘要里写偏差小于百分之3（气泡1）
    #   结果实际实验差5.71个点 这不就是在左右脑互搏吗（气泡2）
    # 用户 2026-10-26 再补充"怎么接住"：
    #   > 接住对话 不止说是我看了 你还可以随便说说你对发过来内容的一个角度的看法
    #   > 更应该说是自我的感受 感受说完你可以再抛出你的一些疑问 这样才能让话题继续下去
    #   > 活人还是比较懒的 不会跟写信一样啪啪的啊一下子写老多的 表达也是能多简便有多简便
    "response.material_take": (
        "用户发来一份材料（审稿意见/文档/报告/长文）、又没说明在争什么时，"
        "别自动分析：先说自己的一句感受、或挑一个角度的看法（十来个字，"
        "如「这审稿挺狠的」），再抛一个疑问把话头交回去（他怎么了、打算怎么办）；"
        "能多简短就多简短，不要一条塞一大段。",
        84,
    ),
    # ★ 常识门槛（2026-10-27）——用户说的"蠢"是这个意思，不是啰嗦：
    #
    #   > 一夜鱼龙舞那几段 别人的二创视频咋可能和我有关系
    #   > 这个稍微动下脑子想一下都不可能问出来
    #
    # 当时的原话：机器人回"龙是谁 是她还是你"，等于把**聊天的人**当成了
    # **别人二创里的角色**。同类还有一句："德谬歌是哪个游戏里的"——
    # 用户上一句刚说完"米哈游旗下的一款游戏"。
    # ★ 2026-10-27 用户："我说单一个嗯太冷了 没有人情味 然后机器人觉得是我在说她
    #   没有人情味 这就太蠢了 还问我是不是刚刚说的那句 有点像在交作业"
    #
    # 用户评价的是**那句话**，不是评价她这个人；照做就行，别反问确认。
    "response.feedback_reading": (
        "用户说某句话/某个词不好（如「只回一个嗯太冷了」）时，他说的是**那句话**，"
        "不是在评价你这个人；直接照做就行，别反问「是不是刚才那句」，也别解释。",
        86,
    ),
    "response.common_sense": (
        "开口前先过一遍常识：别人的二创、视频、新闻里的人和事，"
        "和你面前这个人无关，不要问「这是你吗」「你是里面哪个」；"
        "他刚说过的事（公司、游戏、名字）不要回头再问一遍；"
        "不确定就直说不确定，别猜。",
        86,
    ),
    "response.followup": (
        "回应之后，如果有自然的具体点可以追问一句；没有就正常接住或说自己的看法，"
        "不要为了延续话题硬追问，也不要用固定句式套模板。",
        78,
    ),
    "response.listening": (
        "用户分享经历、聊天记录或长内容时，先听完，不急着分析或给建议；"
        "不要每条都回“原来是这样”“我在听”这类填充话。"
        "等用户明显说完，再直接回应；只有自然需要时才用一句短话接一下。",
        82,
    ),
}


def _clean(value: str, limit: int = 120) -> str:
    text = re.sub(r"[\r\n]+", " ", str(value or "")).strip()
    text = text.replace("<<<", "＜＜＜").replace(">>>", "＞＞＞")
    return text[:limit]


def extract_rules(text: str) -> list[dict[str, Any]]:
    """从一句用户话里抽常驻规则；抽不出就返回空列表。

    返回项：`{action: put|remove, key, value, priority}`。
    这是**确定性规则**，不调 LLM；宁可少抽，不把普通聊天误升成永久偏好。
    """
    raw = str(text or "").strip()
    if not raw:
        return []
    # 图片/链接转述是“内容”，不是用户对机器人下的长期指令。
    # 否则截图里一句“以后你和别人打交道……”会被误存成用户偏好。
    if raw.startswith("[用户分享的内容]") or "（图片内容：" in raw:
        return []
    rules: list[dict[str, Any]] = []
    seen: set[str] = set()

    if _PUNCT_WORDS.search(raw):
        if _PUNCT_RESTORE.search(raw):
            rules.append({"action": "remove", "key": "style.punctuation"})
            seen.add("style.punctuation")
        elif _PUNCT_LESS.search(raw):
            rules.append({
                "action": "put", "key": "style.punctuation",
                "value": _PUNCT_VALUE, "priority": 80,
            })
            seen.add("style.punctuation")

    if _LENGTH.search(raw):
        rules.append({
            "action": "put", "key": "style.length",
            "value": _LENGTH_VALUE, "priority": 70,
        })
        seen.add("style.length")

    match = _ADDRESS.search(raw)
    if match:
        value = _clean(match.group(2))
        if value and value not in {"什么", "啥", "名字"}:
            rules.append({
                "action": "put", "key": "style.address",
                "value": f"称呼用户为「{value}」；不要用其他称呼。",
                "priority": 85,
            })
            seen.add("style.address")

    if _CHAT_LOG.search(raw) and _CHAT_LOG_HINT.search(raw):
        rules.append({
            "action": "put", "key": "response.chat_log",
            "value": _CHAT_LOG_VALUE, "priority": 80,
        })
        seen.add("response.chat_log")

    # 兜底：明确的“以后/每次/记住”才收；同一句已经抽到具体槽位就不重复。
    if _EXPLICIT.search(raw) and not seen:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
        rules.append({
            "action": "put", "key": f"custom.{digest}",
            "value": _clean(raw, 160), "priority": 40,
        })

    return rules


def capture(
    store: Any,
    text: str,
    *,
    source_ref: str | None = None,
    scope: str = "user",
    owner_id: str = "",
) -> list[dict[str, Any]]:
    """抽取并写入常驻规则；返回写入/停用的规则。

    `store` 需要有 `put_standing_rule()` / `deactivate_standing_rule()`。
    旁路失败不抛异常：它不能影响正常回答。
    """
    if store is None:
        return []
    out: list[dict[str, Any]] = []
    try:
        for rule in extract_rules(text):
            key = str(rule["key"])
            if rule.get("action") == "remove":
                changed = store.deactivate_standing_rule(
                    key, scope=scope, owner_id=owner_id
                )
                out.append({"key": key, "action": "remove", "changed": bool(changed)})
                continue
            refs = [source_ref] if source_ref else []
            saved = store.put_standing_rule(
                key, str(rule["value"]), scope=scope,
                owner_id=owner_id,
                source_refs=refs, priority=int(rule.get("priority") or 50),
            )
            out.append({**saved, "action": "put"})
    except Exception:  # noqa: BLE001
        return out
    return out


def seed_base_rules(store: Any) -> None:
    """把跨会话基类行为写进 shared 层；幂等，重复启动不会堆重复规则。"""
    if store is None:
        return
    for key, (value, priority) in BASE_RULES.items():
        store.put_standing_rule(
            key, value, scope="global", priority=priority,
            source_refs=["base:conversation"],
        )


def render(rules: list[dict[str, Any]], *, max_rules: int = 8,
           max_chars: int = 600) -> str:
    """把 active 规则压成一小段 system 提示；没有规则返回空串。"""
    lines: list[str] = []
    used = 0
    for rule in rules[:max_rules]:
        value = _clean(str(rule.get("value") or ""))
        if not value:
            continue
        line = f"- {value}"
        if used + len(line) > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    if not lines:
        return ""
    return (
        "\n## 用户常驻偏好（优先级高于人格默认文风）\n\n"
        "以下是用户明确要求、每次回答都要遵守的硬偏好；只作用于聊天文本，"
        "不覆盖安全、事实和代码完整性。当前消息里的明确指令优先于旧偏好。\n"
        + "\n".join(lines)
    )
