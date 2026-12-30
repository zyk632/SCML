"""一键门禁：语法 + 行为自检 + 门禁自检。

用法：  python check-code.py

三样全过才算完成（CODING_STANDARDS §七）：
    [1] 语法与编码 —— 所有 .py 都能解析，且是合法 UTF-8（防止中文乱码那种不可逆事故）
    [2] 行为自检   —— 各批次的 verify_*.py，纯离线、不花钱
    [3] 门禁自检   —— 证明 [2] 真的会红（§六.6：永远通过的检查比没有检查更危险）

⚠️ 关于子进程输出，这里刻意**不用 `text=True`**（§六.3）：
   Windows 上 text 模式会按 GBK 解码，读线程抛异常后 stdout 直接变成 None，
   于是"有没有输出"的判据永远返回通过 —— 那是个假绿的门禁。
   所以下面一律拿 bytes 自己 decode("utf-8", "replace")，并且判据反向兜底：
   只要**退出码非 0**，无论有没有输出，一律算失败。
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKIP_DIRS = {".venv", "venv", "__pycache__", ".git", "data"}

sys.path.insert(0, str(ROOT))
from console_io import force_utf8_stdout  # noqa: E402

# 必须在任何 print 之前执行。理由见 console_io.py：不依赖外部环境变量。
force_utf8_stdout()

# 加新批次只要在这里加一行（批次 3、批次 4 …）
BATCHES: list[tuple[str, str, str]] = [
    # (批次名, 行为自检脚本, 门禁自检脚本)
    ("批次 1 地基", "verify_batch1.py", "tools/gate_selfcheck_batch1.py"),
    ("批次 2 记忆活起来", "verify_batch2.py", "tools/gate_selfcheck_batch2.py"),
    ("批次 3 接上 LLM", "verify_batch3.py", "tools/gate_selfcheck_batch3.py"),
    ("批次 4 可观测（含 M1 总验收）", "verify_m1.py", "tools/gate_selfcheck_m1.py"),
    ("接口层（Mind 协议 + IM 接入 + 并发）", "verify_interfaces.py",
     "tools/gate_selfcheck_interfaces.py"),
    ("索引工具（三个原语 + 判定依据）", "verify_index_tools.py",
     "tools/gate_selfcheck_index_tools.py"),
    ("关键词路（BM25 + 两路融合）", "verify_bm25.py", "tools/gate_selfcheck_bm25.py"),
    ("任务队列与缓存（压缩/巩固共用底座）", "verify_jobs.py", "tools/gate_selfcheck_jobs.py"),
    ("浓缩层 L2（三态 + 两条链 + 增强加权）", "verify_condensed.py",
     "tools/gate_selfcheck_condensed.py"),
    ("分层检索（L2 优先 + 横向展开）", "verify_layered_retrieval.py",
     "tools/gate_selfcheck_layered.py"),
    ("话题分段（落差判据 + 时间兜底）", "verify_segmentation.py",
     "tools/gate_selfcheck_segmentation.py"),
    ("多进程抢队列（真起进程 + 真杀进程）", "verify_multiprocess.py",
     "tools/gate_selfcheck_multiprocess.py"),
    ("摘要卡与巩固（L2 生产端 + 幂等）", "verify_consolidation.py",
     "tools/gate_selfcheck_consolidation.py"),
    ("原理名归一化（跨域分组键）", "verify_principles.py",
     "tools/gate_selfcheck_principles.py"),
    ("原理举例注入（教 AI 怎么用哲学）", "verify_teaching.py",
     "tools/gate_selfcheck_teaching.py"),
    # ★ 接缝端到端：**别的批次测模块，这一批测"模块之间接上了没有"**。
    #   它存在的原因见 verify_seam.py 的 docstring —— 本项目前三次被抓到的缺陷
    #   全是接缝（main.py 绕过 ScmlMind / ScmlMind 漏传 condensed_store /
    #   断言全库而非本会话），而模块级自测**对它们全部是绿的**。
    ("★ 接缝端到端（主路径 → L2 → 展开 → 下钻）", "verify_seam.py",
     "tools/gate_selfcheck_seam.py"),
    # ★ 检索参数治理：冷却期 + 紧急机会（"冗余机会"）+ 审计 + 可观测。
    #   用户 2026-10-15 明确要求："检索权重这个参数很重要，不推荐 AI 可以乱改"、
    #   "每隔一星期或半个月才能修改"、"加几次冷静期之中的冗余机会"。
    ("★ 检索参数治理（冷却期/紧急机会/审计）", "verify_governor.py",
     "tools/gate_selfcheck_governor.py"),
    # ★ 消息与轮次模型（外部评审建议的 G 项）：
    #   解决用户 2026-10-16 提的"一句话分几条发"。
    #   批次内逐条验证评审给的**六条反例**（去重/原文可回溯/分片≠记忆/重试幂等/
    #   生成中不追加/最大窗口不饿死）。
    ("★ 消息与轮次模型（一句话分几条发）", "verify_message_model.py",
     "tools/gate_selfcheck_message_model.py"),
    # ★ 话题归属判断（`决策记录.md` 第 42/43 节）：
    #   "这条消息该归哪条线" —— **纯规则**（不调模型、不算嵌入）。
    #   重点不是"判得准"，而是**判不准时够不够保守**：
    #   判不出来要**问用户**（clarify），不要瞎猜，也不要硬归旧线。
    ("★ 话题归属判断（新话题还是旧话题重提）", "verify_thread_router.py",
     "tools/gate_selfcheck_thread_router.py"),
    # ★ 实体抽取（第 44.6 发现的真瓶颈）：**纯规则，高精度低召回**。
    #   判错的代价不对称：误抽会把不相干的线连起来（污染且难发现），
    #   漏抽只是走保守路径（可纠正）。所以这一批重点验"不误抽"。
    ("★ 实体抽取（话题线的锚点）", "verify_entity_extractor.py",
     "tools/gate_selfcheck_entity_extractor.py"),
    # ★ 宿主接线（第 45.7 的"接进宿主"）：把消息模型 + 话题线接到 MindAdapter。
    #   默认**关**（`MESSAGE_MODEL_ENABLED=0`），关着时行为与以前完全一致。
    #   重点两条：① 开关关着时新代码一行都不跑；② **旁路崩了不能拖垮回复**。
    ("★ 宿主接线（消息模型 + 话题线，默认关）", "verify_im_adapter.py",
     "tools/gate_selfcheck_im_adapter.py"),
    # ★ 图展开（第 42.3 的距离规则 + 第 42.7 的同距离排序）：
    #   从当前主线出发按拓扑步数取"附近的事件点"。
    #   写错了不会崩，只会**悄悄取错事件点**（而错的事件点会进 prompt）。
    ("★ 图展开（主线为圆心，按步长取附近事件）", "verify_thread_graph.py",
     "tools/gate_selfcheck_thread_graph.py"),
    # ★ 溯源（T2.6 的后半）：从 L2 顺着 `source_refs` 翻回 L0。
    #   和"向量下钻"的区别是**说不说得清来源** —— 溯源能，再查一遍不能。
    #   最怕的错不是失败（有兜底），是"看起来成功但悄悄少了几条"。
    ("★ 溯源（L2 → L0，顺着 source_refs）", "verify_drilldown.py",
     "tools/gate_selfcheck_drilldown.py"),
    # ★ QQ 平台（OneBot 11）：**旧方案，已不用于启动**。
    #   用户 2026-10-19 决定改走官方 API v2（见下一批）。这一批保留是为了：
    #   ① `platforms/onebot.py` 还在，测试不能静默失效；
    #   ② 以后要对比两套协议时有参照。
    ("★ QQ 平台（OneBot 11，旧方案）", "verify_onebot.py",
     "tools/gate_selfcheck_onebot.py"),
    # ★ QQ 官方平台（API v2）：用户 2026-10-19 要求换掉第三方协议。
    #   重点：token 刷新、被动回复 msg_id/msg_seq、图片 base64 上传、msg_id 去重。
    ("★ QQ 官方平台（API v2）", "verify_qqbot.py",
     "tools/gate_selfcheck_qqbot.py"),
    # ★ 打包层（服务运行时）：用户问"够不够 3~4 人并发"。
    #   这一批回答的是**机制**：同会话串行、跨会话并发、停机排空。
    ("★ 打包层（并发/排空/状态）", "verify_service.py",
     "tools/gate_selfcheck_service.py"),
    # ★ 媒体理解（2026-10-19）：用户分享图片/链接时，机器人原来**看不到附件**，
    #   却会嘴硬说"图片我能看"。这一批验：图片真的送进视觉模型、链接元数据抓得到、
    #   缓存生效、失败如实说（视频明确说看不了）。
    ("★ 媒体理解（图片/链接）", "verify_media.py",
     "tools/gate_selfcheck_media.py"),
    # ★ 人格（2026-10-19）：用户要的"测试也要人格，一键切换"。
    #   重点不是"好不好玩"，是**有没有越界**：
    #   人格不许覆盖硬性要求（记忆规则），也不许变成"用户说过的话"。
    ("★ 人格（加载 / 位置 / 不越界）", "verify_persona.py",
     "tools/gate_selfcheck_persona.py"),
    # ★ 记忆路由（2026-10-23 主线）：不是每句都翻 L0/L2。
    #   寒暄/自足技术问题短路；拿不准默认检索（漏检比多检糟）。
    ("★ 记忆路由（不是每句话都翻记忆）", "verify_routing.py",
     "tools/gate_selfcheck_routing.py"),
    # ★ L1 现象层（2026-10-23 主线）：零 LLM 统计 → 进 L2 提示词 → 可溯源。
    ("★ L1 现象层（零 LLM 统计 → L2）", "verify_l1.py",
     "tools/gate_selfcheck_l1.py"),
    # ★ 对话内压缩（2026-10-23）：较早历史压成连续页；最近原文不重复。
    ("★ 对话内压缩（上下文页 + 游标）", "verify_compression.py",
     "tools/gate_selfcheck_compression.py"),
    # ★ 跨会话时间线（2026-10-23）：只在“上次/之前/最近”时注入。
    ("★ 跨会话时间线（上次说到哪）", "verify_timeline.py",
     "tools/gate_selfcheck_timeline.py"),
    # ★ 共享/私有记忆（2026-10-23）：默认继承公用，私有覆盖且不泄露。
    ("★ 共享/私有记忆（Java 式继承）", "verify_shared_memory.py",
     "tools/gate_selfcheck_shared_memory.py"),
    # ★ 会话身份（2026-10-24 审计 P0-1）：唯一、持久、重启不碰撞。
    ("★ 会话身份（唯一/持久）", "verify_session_identity.py",
     "tools/gate_selfcheck_session_identity.py"),
    # ★ 派生历史信任边界（2026-10-24 审计 P0-4）。
    ("★ 派生历史信任边界（不当 system）", "verify_prompt_trust.py",
     "tools/gate_selfcheck_prompt_trust.py"),
    # ★ 常驻偏好（2026-10-24）：不靠检索，每轮注入。
    ("★ 常驻偏好（每轮注入）", "verify_standing_rules.py",
     "tools/gate_selfcheck_standing_rules.py"),
    # ★ 工作集 CLOCK（2026-10-26）：二次机会 + 堆 + 候补区（用户提的页面置换思路）。
    #   它写错**不会崩**，只会"该收的没收到、不该收的被收走" ——
    #   用户看到的是"它怎么把刚才那件事忘了"。
    ("★ 工作集 CLOCK（二次机会 / 堆 / 候补区）", "verify_thread_clock.py",
     "tools/gate_selfcheck_thread_clock.py"),
    # ★ 单会话停服（2026-10-27）：只停一个 chat，别人照常。
    ("★ 单会话停服（封禁）", "verify_mute.py", "tools/gate_selfcheck_mute.py"),
    # ★ 用户登记 / 按用户覆盖（2026-10-27）：人读序号 + 每人独立人格与补充要求。
    ("★ 用户登记 / 按用户覆盖（序号 · 人格 · 补充要求）",
     "verify_user_registry.py", "tools/gate_selfcheck_user_registry.py"),
    # ★ 逐轮追踪（2026-10-27）：管理页面所有诊断功能的前置。
    ("★ 逐轮追踪（每轮快照 · 脱敏 · 保留期）", "verify_trace.py",
     "tools/gate_selfcheck_trace.py"),
    # ★ 统一写操作执行器（2026-10-27）：白名单 + 幂等 + dry-run + 台账。
    ("★ 写操作执行器（白名单 · 幂等 · dry-run · 对账）", "verify_ops.py",
     "tools/gate_selfcheck_ops.py"),
    # ★ 管理 API（2026-10-27）：只读走 store、写只走执行器、鉴权、契约、分页。
    ("★ 管理 API（鉴权 · dry-run · 幂等 · 契约 · 分页）", "verify_api.py",
     "tools/gate_selfcheck_api.py"),
    # ★ 用户画像（2026-10-27）：继承按特异性、人工锁定、预算、注入位置。
    ("★ 用户画像（继承 · 锁定 · 预算 · 注入位置）", "verify_profile.py",
     "tools/gate_selfcheck_profile.py"),
    # ★ 人格漂移护栏（2026-10-27）：助手原话降权 + 风格卡判定 + 写卡约束。
    ("★ 人格漂移护栏（说话人降权 · 风格卡 · 写卡约束）", "verify_persona_drift.py",
     "tools/gate_selfcheck_persona_drift.py"),
    # ★ LLM Key 管理（2026-10-28）：切换生效 · 掩码 · 删激活兜底。
    ("★ LLM Key 管理（切换生效 · 掩码 · 兜底）", "verify_keys.py",
     "tools/gate_selfcheck_keys.py"),
    # ★ 工具与 MCP（2026-10-28）：默认列表 · 按用户开关 · 调用循环预算。
    ("★ 工具与 MCP（默认列表 · 按用户开关 · 预算）", "verify_tools.py",
     "tools/gate_selfcheck_tools.py"),
    # ★ 提示词页（2026-10-28）：概览/弹层/新建，作用范围不能被吞。
    ("★ 提示词页（概览 · 范围 · 软删 · 建议库）", "verify_prompts_api.py",
     "tools/gate_selfcheck_prompts.py"),
    # ★ 子智能体（2026-10-31）：默认停用 · 只读 · 留痕。
    ("★ 子智能体（默认停用 · 只读 · 留痕）", "verify_agents.py",
     "tools/gate_selfcheck_agents.py"),
    # ★ 主动消息（2026-11-02）：默认关闭 · 忙则等 · 不整点 · 静默丢弃。
    ("★ 主动消息（关闭 · 忙 · 静默 · 上限）", "verify_proactive.py",
     "tools/gate_selfcheck_proactive.py"),
    # ★ 回答质量（2026-11-03）：去模型口头禅 · 失败必须有回声 · 多件事先答问题。
    ("★ 回答质量（去套话 · 失败兜底）", "verify_answer_quality.py",
     "tools/gate_selfcheck_quality.py"),
    # ★ 情绪状态与策略（2026-11-09，`决策记录.md` §91）：状态是**一个向量**，
    #   决策是"向量进、向量出"。批次防的是三类"语法合法、语义反了"的错：
    #   ① sign 当成事件好坏（被骂之后消极度反而下降）；
    #   ② 单位不换算（一次事件顶满整根轴）；
    #   ③ 维度没接线（好感涨跌完全不影响行为）。
    #   三种都不会报错 —— 所以只能靠注入证明门禁抓得住。
    ("★ 情绪状态与策略（向量 · 接线 · 掩码）", "verify_emotion_policy.py",
     "tools/gate_selfcheck_emotion_policy.py"),
]

# ⚠️ **故意不进批次**的 verify 脚本（写在这里，避免"静默少跑一个"）
#
# 项目准则："不许静默失败"。而"某个 verify 脚本没被门禁覆盖"
# 正是一种静默失败 —— 它坏了没人知道，还会让人以为"都测过了"。
#
# 所以排除也要写明**排除的理由**：
#
#   verify_embedding_local.py
#       实测**本地嵌入模型**（`sentence-transformers`，约 2GB）的语义能力：
#       用"意思相近但用词完全不同"的句子，看检索能不能找对。
#       **排除原因**：门禁的前提是"离线、不花钱、用假模型"
#       （mock 嵌入是哈希向量，**必然通不过**这种语义查询 —— 那反而会红）。
#       要跑它：先装上本地嵌入（见 requirements.txt），再单独执行。
#
#   （用 `tools/gen_status.py` 可以随时查出"磁盘上有、但没进批次"的脚本。）


def _run(args: list[str], timeout: float = 600.0) -> tuple[int, str]:
    """跑一个子进程，返回（退出码, 解码后的输出）。"""
    try:
        proc = subprocess.run(
            args,
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
            # 故意不写 text=True / encoding=...
        )
    except subprocess.TimeoutExpired:
        return 124, f"超时（{timeout} 秒）：{' '.join(args)}"
    except OSError as exc:
        return 125, f"起不来子进程：{exc}"

    raw = proc.stdout or b""
    text = raw.decode("utf-8", "replace")
    if not raw:
        # 反向兜底：没有输出这件事本身也要如实报告，不能当成"通过"
        text = "（子进程没有产生任何输出）"
    return proc.returncode, text


def _parse_marker(out: str, marker: str) -> dict[str, str]:
    """解析被测脚本打印的 ASCII 结果行，例如 `SCML-VERIFY passed=45 failed=0`。

    ⚠️ **为什么非要一个 ASCII 标记**（这是修掉的一个假绿）：
    原来这里是去找中文行（"通过 N 条，失败 M 条" / "变红了"）来计数。
    但中文一旦穿过管道就可能被编码弄坏成 `�`，于是计数变 0 ——
    而退出码仍是 0，门禁就**显示"0 次被抓到"却照样通过**。
    纯 ASCII 的 `key=value` 不会被任何编码弄坏，这是唯一可靠的传值方式。
    """
    values: dict[str, str] = {}
    for line in out.splitlines():
        stripped = line.strip()
        if not stripped.startswith(marker):
            continue
        for part in stripped[len(marker):].split():
            if "=" in part:
                key, _, value = part.partition("=")
                values[key.strip()] = value.strip()
    return values


def _summary_line(out: str) -> str:
    """取被测脚本的结果行，用于展示。优先用机器可读标记。"""
    parsed = _parse_marker(out, "SCML-VERIFY")
    if parsed:
        return f"通过 {parsed.get('passed', '?')} 条，失败 {parsed.get('failed', '?')} 条"
    # 拿不到标记就说明输出被破坏了 —— 如实说，**不要假装拿到 0**
    return "（拿不到结果标记，输出可能被编码破坏）"


def _print_failure(out: str, max_lines: int = 12) -> None:
    """失败时把有用的行贴出来；如果它是崩掉的（没有明细行），贴最后几行。"""
    shown = 0
    for line in out.splitlines():
        if "[FAIL]" in line or "失败明细" in line or "[中止]" in line:
            print(f"    {line.strip()}")
            shown += 1
    if shown == 0:
        for line in out.strip().splitlines()[-max_lines:]:
            print(f"    {line.rstrip()}")


# ------------------------------------------------------------------ [1] 语法

def check_syntax() -> tuple[bool, list[str]]:
    """所有 .py 都能解析 + 能按 UTF-8 读回来。"""
    problems: list[str] = []
    files = sorted(
        p for p in ROOT.rglob("*.py")
        if not any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts)
    )
    for path in files:
        rel = path.relative_to(ROOT)
        try:
            source = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            problems.append(f"{rel} 不是合法 UTF-8（很可能被 PowerShell 改坏了）：{exc}")
            continue
        except OSError as exc:
            problems.append(f"{rel} 读不出来：{exc}")
            continue
        try:
            ast.parse(source, filename=str(rel))
        except SyntaxError as exc:
            problems.append(f"{rel}:{exc.lineno} 语法错误：{exc.msg}")
    print(f"  检查了 {len(files)} 个 .py 文件")
    return not problems, problems


# ------------------------------------------------------------------ 主流程

def main() -> int:
    fail = 0

    print("=" * 56)
    print("[1/3] 语法与编码检查")
    ok, problems = check_syntax()
    if ok:
        print("  [OK] 全部文件语法正确、编码是合法 UTF-8")
    else:
        fail += 1
        for item in problems:
            print(f"  [FAIL] {item}")

    print("\n[2/3] 行为自检（各批次，纯离线、不联网、不花钱）")
    for name, verify_script, _ in BATCHES:
        code, out = _run([sys.executable, str(ROOT / verify_script)])
        parsed = _parse_marker(out, "SCML-VERIFY")
        if code == 0 and parsed:
            print(f"  [OK]   {name}：{_summary_line(out)}")
        else:
            fail += 1
            reason = f"退出码 {code}" if code != 0 else "拿不到结果标记 SCML-VERIFY"
            print(f"  [FAIL] {name}（{verify_script}）{reason}")
            _print_failure(out)

    print("\n[3/3] 门禁自检（证明 [2] 真的会红）")
    for name, _, selfcheck_script in BATCHES:
        code, out = _run([sys.executable, str(ROOT / selfcheck_script)])
        parsed = _parse_marker(out, "SCML-SELFCHECK")
        cases = parsed.get("cases")
        caught = parsed.get("caught")
        if not parsed:
            # 拿不到标记 = 输出被破坏或脚本没按约定打印。**不能当成功**。
            fail += 1
            print(f"  [FAIL] {name}（{selfcheck_script}）：拿不到结果标记 SCML-SELFCHECK，"
                  f"无法确认自检是否真的执行")
            _print_failure(out)
        elif code == 0 and cases is not None and caught == cases:
            print(f"  [OK]   {name}：{caught} 次故意注入全部被抓到")
        else:
            fail += 1
            print(f"  [FAIL] {name}（{selfcheck_script}）退出码 {code}，"
                  f"抓到 {caught}/{cases} 次")
            _print_failure(out)

    print("\n" + "=" * 56)
    if fail:
        print(f"门禁未通过：{fail} 项失败。改完再跑一次。")
        return 1
    print(f"门禁通过：语法 OK / {len(BATCHES)} 个批次行为自检 OK / 门禁自检 OK。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
