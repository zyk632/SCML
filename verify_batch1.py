"""批次 1 验收：地基能不能用。

设计原则（CODING_STANDARDS §五）：
    · 纯离线：不联网、不花钱、不需要 API key
    · 幂等：同一目录连跑多次都全绿。每次开始先把临时工作目录清干净
    · 断言要能真的红：故意注入失败确认过（见 tools/gate_selfcheck.py）

为什么不叫「验证_批次1.py」：
    Windows 的 .bat 按当前代码页读文件，UTF-8 的中文文件名写进 run.bat 会变乱码指令。
    所以**文件名一律 ASCII**，中文只留在文件内部 —— 这也是 CODING_STANDARDS 说的
    「标识符一律英文，注释/docstring 一律中文」。

直接跑：  python verify_batch1.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

# 机器可读结果行标记（纯 ASCII），供门禁解析；中文一旦进管道就可能变成 `�`
RESULT_MARKER = "SCML-VERIFY"

# 临时工作目录：固定名字 + 每次开始先删掉，保证幂等
TMP_DIR = Path(tempfile.gettempdir()) / "scml_batch1_check"

_passed = 0
_failed = 0
_failures: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    """一条断言。失败不中断，最后统一汇总——这样一次就能看到所有问题。"""
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"  [FAIL] {label} {detail}".rstrip())


def section(title: str) -> None:
    print(f"\n=== {title} ===")


# 故障注入表：只给 tools/gate_selfcheck.py 用，正常跑不会碰到。
# 存在的理由（CODING_STANDARDS §六.6）：写完门禁要故意制造一次失败确认它会红。
_INJECTIONS = {
    "retrieval_w1": lambda c: setattr(c, "RETRIEVAL_W1", 0.9),
    "retrieval_w2": lambda c: setattr(c, "RETRIEVAL_W2", 0.0),
    "model": lambda c: setattr(c, "LLM_MODEL", "deepseek-chat"),
    "strong_feature": lambda c: setattr(c, "FEATURE_CONFIDENCE", 0.6),
    "feature_count": lambda c: setattr(c, "FEATURE_NAMES", ("FEATURE_ONLY_ONE",)),
    # ★ P1-9：日志层改回 INSERT OR REPLACE（重复 id 静默覆盖）
    "log_insert_or_replace": lambda c: _inject_log_insert_or_replace(),
    # ★ P1-10：迁移不幂等 / 新库没有 CHECK
    "migrations_not_idempotent": lambda c: _inject_migrations_not_idempotent(),
    "no_check_constraints": lambda c: _inject_no_check_constraints(),
}


def _inject_migrations_not_idempotent() -> None:
    """复现 P1-10 前半：`apply_migrations` **不看版本记录**，每次都重跑。

    外部审查提出、我复核成立（"没有迁移版本"）。
    注入方式：把 `apply_migrations` 换成"无条件逐个执行" ——
    于是第二次打开库时迁移会被再跑一遍、版本记录重复。
    """
    from store import migrations as m

    def patched(conn, *, store, migrations):
        conn.executescript(m._MIGRATIONS_TABLE)
        applied = []
        for version, name, fn in sorted(migrations, key=lambda x: x[0]):
            fn(conn)                      # ← 不看"跑过没有"，每次都跑
            # ⚠️ 用真 UPSERT 让计数**如实**累加。
            #
            #    这里如果写成 `INSERT OR REPLACE`，`run_count` 会被重置成 1 ——
            #    于是"迁移被重复执行"这件事**观测不到**，注入就抓不住了
            #    （我踩过：`REPLACE` 是先删后插，`run_count + 1` 读到的是默认值）。
            #    注入要如实反映坏行为，别把它自己的观测手段一起弄坏。
            conn.execute(
                """INSERT INTO schema_migrations
                       (version, name, applied_at, run_count, skipped_times)
                   VALUES (?, ?, ?, 1, 0)
                   ON CONFLICT(version, name) DO UPDATE SET
                       run_count = run_count + 1,
                       applied_at = excluded.applied_at""",
                (version, f"{store}:{name}", m._now_iso()),
            )
            applied.append(f"{version}:{name}")
        return applied

    m.apply_migrations = patched


def _inject_no_check_constraints() -> None:
    """复现 P1-10 后半：`CREATE TABLE` 里**去掉 CHECK**（回到"只靠 Python 校验"）。

    ⚠️ 不去做"从 `_SCHEMA_SQL` 里删 CHECK 文本"那种手术 —— 我第一版就是那么写的，
    删出来一堆残渣（`type IN (...)),`），SQL 变成语法错，
    于是"所有 INSERT 都失败"被**误读成"CHECK 生效"**：注入验证本身失真了。
    （这正好说明：**注入的实现也要可靠**，否则它给出的结论是假的。）

    这里改成换一份**等价的、只是没有 CHECK** 的 schema，并临时替换 `_init_schema`。
    """
    import sqlite3 as _sq

    import store.log_store as ls

    no_check_schema = """
CREATE TABLE IF NOT EXISTS memories (
    id           TEXT PRIMARY KEY,
    session_id   TEXT,
    content      TEXT NOT NULL,
    importance   REAL DEFAULT 0.5,
    timestamp    TEXT NOT NULL,
    type         TEXT NOT NULL,
    domain       TEXT,
    source_ref   TEXT,
    embedding    BLOB,
    intent_trust TEXT DEFAULT 'high',
    consolidated INTEGER DEFAULT 0,
    archived     INTEGER DEFAULT 0,
    meta         TEXT
);
CREATE INDEX IF NOT EXISTS idx_mem_ts      ON memories(timestamp);
CREATE INDEX IF NOT EXISTS idx_mem_cons    ON memories(consolidated);
CREATE INDEX IF NOT EXISTS idx_mem_domain  ON memories(domain);
CREATE INDEX IF NOT EXISTS idx_mem_session ON memories(session_id);
"""

    def _init_no_check(self) -> None:
        with self._cursor() as conn:
            conn.executescript(no_check_schema)
            from store import migrations as m
            m.apply_migrations(conn, store="log_store", migrations=[])

    ls.LogStore._init_schema = _init_no_check


def _inject_log_insert_or_replace() -> None:
    """复现 P1-9：`LogStore.add` 改回 `INSERT OR REPLACE`（重复 id 静默覆盖）。

    外部审查提出、我复核成立。做法是**只把那一条 SQL 换回旧写法**，
    方法体其余逻辑完全不动 —— 这样测到的就纯粹是那个语句的差别。

    ⚠️ 不去手抄方法体：第一版我手抄了一份，结果漏了 meta 的 json 处理、
    还写了不存在的 `ls.str`/`ls.uuid`。**手抄生产代码当注入是个坏习惯**，
    改成"拿到真源码、只替换那一处、再编译回来"。
    """
    import inspect
    import textwrap

    import store.log_store as ls

    # ⚠️ 必须 `dedent`：`getsource` 拿回来的是**带类内缩进**的源码，
    #    直接 `exec` 到模块级会 `IndentationError: unexpected indent`（第一次就这么崩的）。
    source = textwrap.dedent(inspect.getsource(ls.LogStore.add))
    source = source.replace("def add(self", "def _patched_add(self", 1)

    # ⚠️ 替换**必须成功**，否则这个注入会静默失效 →
    #    门禁报"没抓住"，而其实根本没注入进去（那是另一种假绿）。
    prefix = "INSERT INTO memories"
    if prefix not in source:
        raise SystemExit(
            f"注入失败：add() 源码里找不到 {prefix!r} —— "
            "SQL 写法变了？请同步更新这个注入，别让它静默失效"
        )
    fixed = source.replace(prefix, "INSERT OR REPLACE INTO memories", 1)

    # 用函数**自己的 __globals__** 当命名空间（那正是它原本运行的环境，
    # 含 LOG_MEMORY_TYPES / _ALLOWED_COLUMNS / uuid / json 等）。
    # 只塞一个 `ls` 引用不够 —— 第二次就是因此 NameError: LOG_MEMORY_TYPES。
    namespace: dict = dict(ls.LogStore.add.__globals__)
    exec(compile(fixed, "<inject:log_insert_or_replace>", "exec"), namespace)
    ls.LogStore.add = namespace["_patched_add"]


def _apply_injection(config_module) -> str:
    """按环境变量 SCML_INJECT 注入一个错值。返回注入了什么（便于打印）。"""
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key](config_module)
    return key


def reset_tmp_dir() -> None:
    """清空临时工作目录，保证幂等（同一目录连跑多次都要全绿）。

    Windows 上文件句柄偶尔晚一拍才释放，所以这里重试几次；
    重试完还是删不掉就**直接报错**，不要静默放过——静默放过的结果就是
    "第二次跑红一片，而且和自己的改动无关"（CODING_STANDARDS §六.4）。
    """
    import time

    if not TMP_DIR.exists():
        TMP_DIR.mkdir(parents=True)
        return
    last_error: Exception | None = None
    for _ in range(5):
        try:
            shutil.rmtree(TMP_DIR)
            TMP_DIR.mkdir(parents=True)
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.3)
    raise RuntimeError(f"清不掉临时目录 {TMP_DIR}，说明有连接没关闭：{last_error}")


def main() -> int:
    import config
    from store.log_store import LogStore

    injected = _apply_injection(config)
    if injected:
        print(f"（故障注入已生效：{injected} —— 本次理应报错）")

    reset_tmp_dir()

    # ---------------------------------------------------------- 配置中心
    section("1. 配置中心")

    # 先做"结构完整性"守卫，再做别的检查。
    # 顺序是有意的：如果开关表本身缺位/多出未知项，后面的 feature_value() 会直接抛异常，
    # 那样看到的就是一段 traceback 而不是"哪一条不对劲"。
    check("FEATURE_* 建位齐全（§8.1 共 12 个）", len(config.FEATURE_NAMES) == 12,
          f"实际 {len(config.FEATURE_NAMES)} 个：{config.FEATURE_NAMES}")
    check("FEATURE_* 与决定权表一一对应（没有孤儿开关）",
          set(config.FEATURE_NAMES) == set(config.FEATURE_OWNERSHIP))
    unknown_probe = [n for n in config.FEATURE_NAMES if n not in config.FEATURE_OWNERSHIP]
    if unknown_probe:
        # 结构已经不可信，后面的 feature_value() 一定会抛，这里提前收工并说清楚
        print(f"\n[中止] 开关表已损坏（未知开关 {unknown_probe}），后续检查无法进行。")
        print(f"\n{'=' * 46}\n通过 {_passed} 条，失败 {_failed} 条")
        return 1

    snap = config.snapshot()
    check("snapshot() 能导出配置", isinstance(snap, dict) and len(snap) > 10)
    check("四个检索权重是规格值 0.5/0.3/0.2",
          (config.RETRIEVAL_W1, config.RETRIEVAL_W2, config.RETRIEVAL_W3) == (0.5, 0.3, 0.2))
    check("近因半衰期 24h", config.RECENCY_HALFLIFE_H == 24)
    check("重要性 gamma = 2", config.IMPORTANCE_GAMMA == 2)
    check("双通道权重 0.6/0.4",
          (config.IMPORTANCE_RULE_W, config.IMPORTANCE_LLM_W) == (0.6, 0.4))
    check("默认模型是 deepseek-flash（不是已停用的 chat）",
          config.LLM_MODEL == "deepseek-flash", f"实际 {config.LLM_MODEL}")
    # ⚠️ 这条断言改过两次，记下来防止再来回翻：
    #   1. 最初断言默认是 "api"（用户当初选的路线）。
    #   2. 实测发现 DeepSeek **没有嵌入接口**（POST /embeddings → 404，
    #      同一次实测里 chat/completions 是 200，说明 key 和网络都没问题），
    #      于是临时默认成 mock（离线可跑）。
    #   3. 用户最终选定 **local**（本地 sentence-transformers），默认随之改成 local。
    #      选它的依据：本地模型对"零词汇重合"的查询测试 3/3 找对，
    #      同测试用 mock 是 0/3。详见 决策记录.md 与 verify_embedding_local.py。
    check("默认嵌入路线是 local（用户选定的本地模型）",
          config.EMBED_BACKEND == "local", f"实际 {config.EMBED_BACKEND}")
    check("本地模型名已配好", config.EMBED_MODEL == "BAAI/bge-small-zh-v1.5",
          f"实际 {config.EMBED_MODEL}")
    check("嵌入设备默认 cpu（不为 GPU 做设计）", config.EMBED_DEVICE == "cpu")
    check("模型下载走镜像（huggingface.co 国内直连实测超时）",
          "hf-mirror" in config.HF_ENDPOINT, f"实际 {config.HF_ENDPOINT}")
    check("HF_ENDPOINT 已真的写进环境变量（否则 transformers 看不到）",
          os.environ.get("HF_ENDPOINT") == config.HF_ENDPOINT,
          f"环境变量是 {os.environ.get('HF_ENDPOINT')}")

    # 强开关必须是 bool、弱开关必须是 float——两者混用是规格里最易错的一处
    strong = ["FEATURE_CONFIDENCE", "FEATURE_LESSON", "FEATURE_BRIDGE",
              "FEATURE_SEED", "FEATURE_METHOD", "FEATURE_TRANSFER"]
    weak = ["FEATURE_DOMAIN_GATE", "FEATURE_FORGET", "FEATURE_DECISION",
            "FEATURE_MULTI_LAYER", "FEATURE_TIDE", "FEATURE_INFO_WEIGHT"]
    bad_strong = [n for n in strong if not isinstance(config.feature_value(n), bool)]
    bad_weak = [n for n in weak if not config.is_weak_feature(n)]
    check("强开关都是布尔值", not bad_strong, f"异常：{bad_strong}")
    check("弱开关都是连续值（0~1）", not bad_weak, f"异常：{bad_weak}")
    check("弱开关分得出来", config.is_weak_feature("FEATURE_DOMAIN_GATE")
          and not config.is_weak_feature("FEATURE_LESSON"))
    check("默认值逐条对齐 §8.1（开关默认态）",
          config.FEATURE_CONFIDENCE is True
          and config.FEATURE_LESSON is True
          and config.FEATURE_BRIDGE is True
          and config.FEATURE_SEED is True
          and config.FEATURE_METHOD is False
          and config.FEATURE_TRANSFER is False
          and config.FEATURE_DOMAIN_GATE == 0.6)
    check("AI 不可擅自动的开关已标出（§8.2 用户独占）",
          config.AI_FORBIDDEN_FEATURES == {"FEATURE_CONFIDENCE", "FEATURE_TRANSFER"},
          f"实际 {sorted(config.AI_FORBIDDEN_FEATURES)}")

    # 优先级：环境变量必须盖过默认值。
    # 这里刻意**不做 importlib.reload** —— reload 会造出第二个模块实例，
    # import 到旧引用的代码就看不出变化，测试反而变成假绿。
    original_top_k = config.RETRIEVAL_TOP_K
    os.environ["RETRIEVAL_TOP_K"] = "9"
    check("环境变量优先于默认值（改 RETRIEVAL_TOP_K=9）",
          config._retrieval_top_k_effective() == 9)
    del os.environ["RETRIEVAL_TOP_K"]
    check("撤掉环境变量后回到原值",
          config._retrieval_top_k_effective() == original_top_k)

    # ---------------------------------------------------------- 数据目录与日志层
    section("2. 数据目录与日志层")
    check("默认库路径落在 DATA_DIR 下",
          config.LOG_DB_PATH.parent == config.DATA_DIR and config.LOG_DB_PATH.name == "store.db",
          f"实际 {config.LOG_DB_PATH}")
    config.ensure_dirs()
    check("ensure_dirs() 建出数据目录", config.DATA_DIR.is_dir() and config.METRICS_DIR.is_dir())

    db = TMP_DIR / "store.db"
    store = LogStore(db)
    check("库文件已建出来", db.is_file())

    mem_id = store.add({
        "content": "测试",
        "type": "user_msg",
        "session_id": "A",
        "timestamp": "2026-10-14T12:00:00",
        "importance": 0.5,
    })
    check("add() 返回了 id", isinstance(mem_id, str) and len(mem_id) == 36, f"得到 {mem_id!r}")

    got = store.get(mem_id)
    check("get() 能按 id 读回来", got is not None and got["content"] == "测试")
    check("字段完整（§5.1 全部 13 列）",
          got is not None and set(got) >= {
              "id", "session_id", "content", "importance", "timestamp", "type",
              "domain", "source_ref", "embedding", "intent_trust", "consolidated",
              "archived", "meta"},
          f"缺：{set(got or {})}")
    check("默认 intent_trust=high", got is not None and got["intent_trust"] == "high")
    check("默认 consolidated=0 / archived=0",
          got is not None and got["consolidated"] == 0 and got["archived"] == 0)

    store.add({"content": "会话B的一条", "type": "assistant_msg",
               "session_id": "B", "timestamp": "2026-10-14T13:00:00"})
    check("按 session_id 过滤正确（A 只有 1 条）", len(store.query_by_session("A", 10)) == 1)
    check("按 session_id 过滤正确（B 只有 1 条）", len(store.query_by_session("B", 10)) == 1)
    check("总数 2 条", store.count() == 2)

    # 向量不进 SQL 也能存回来
    vec = [0.1, 0.2, 0.3, 0.4]
    vid = store.add({"content": "带向量的", "type": "observation",
                     "session_id": "A", "embedding": vec})
    vgot = store.get(vid)
    check("向量能存能取（BLOB 往返）",
          vgot is not None and len(vgot["embedding"]) == 4
          and abs(vgot["embedding"][0] - 0.1) < 1e-6,
          f"取回 {vgot['embedding'] if vgot else None}")

    # 四个索引都要在（§5.1 是四个，M1_TASKS 写的「三个」是笔误）
    import sqlite3
    conn = sqlite3.connect(str(db))
    try:
        idx = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='memories'")}
    finally:
        conn.close()
    need = {"idx_mem_ts", "idx_mem_cons", "idx_mem_domain", "idx_mem_session"}
    check("四个索引都建了", need <= idx, f"缺 {need - idx}")

    # ---------------------------------------------------------- protected 守卫
    section("3. seed 的 protected 语义（代码守卫，不是 SQL 约束）")
    seed_id = store.add({"content": "用户的画像", "type": "seed", "session_id": "A"})
    changed = store.mark_archived([seed_id, mem_id])
    check("归档时 seed 被跳过（只归档了 1 条）", changed == 1, f"实际改了 {changed} 条")
    check("seed 的 archived 仍是 0", store.get(seed_id)["archived"] == 0)
    check("普通记录确实被归档了", store.get(mem_id)["archived"] == 1)

    changed = store.mark_consolidated([seed_id, vid])
    check("标记巩固时 seed 也被跳过", changed == 1 and store.get(seed_id)["consolidated"] == 0)
    check("普通记录被标记巩固", store.get(vid)["consolidated"] == 1)

    uncons = store.list_unconsolidated(100)
    check("未巩固列表里没有已巩固的", vid not in {m["id"] for m in uncons})
    check("未巩固列表里没有 seed", seed_id not in {m["id"] for m in uncons})

    # ---------------------------------------------------------- P1-9
    section("3b. ★ P1-9：重复 id 不许**静默覆盖**（日志层是不可变日志）")

    # 外部审查提出的 P1-9（我复核成立）：`add()` 用的是 `INSERT OR REPLACE`，
    # 而它的语义是「**先 DELETE 再 INSERT**」。所以同一个 id 写第二次时：
    #
    #   ① `consolidated` / `archived` 被重置为 0 —— 巩固状态丢失
    #   ② `meta` 被清空
    #   ③ `content` 被**替换**（老记录连内容都没了）
    #   ④ 全程**不报错**
    #
    # 实测（探针）：`consolidated 1→0`、`archived 1→0`、`meta {'k':1}→None`、
    # `content '原始内容'→'补写的内容'`。
    #
    # 日志层是**不可变日志**：同一条记忆不该被重写。改成普通 INSERT，
    # 主键冲突就报错，让调用方看见（「不许静默失败」）。
    dup_id = "mem-fixed-dup"
    store.add({"id": dup_id, "content": "原始内容", "type": "user_msg",
               "session_id": "A", "timestamp": "2026-10-14T14:00:00"})
    store.mark_consolidated([dup_id])
    store.mark_archived([dup_id])
    import json as _json

    with store._cursor() as conn:
        conn.execute("UPDATE memories SET meta = ? WHERE id = ?",
                     (_json.dumps({"k": 1}), dup_id))

    snap_m = store.get(dup_id)
    check("前置：这条已经是 consolidated + archived 且带 meta",
          int(snap_m["consolidated"]) == 1 and int(snap_m["archived"]) == 1
          and snap_m.get("meta"),
          f"consolidated={snap_m['consolidated']} archived={snap_m['archived']} "
          f"meta={snap_m.get('meta')!r}")

    raised = False
    try:
        store.add({"id": dup_id, "content": "补写的内容", "type": "user_msg",
                   "session_id": "A"})
    except ValueError:
        raised = True
    check("★★ 重复 id 要**报错**（不是静默覆盖）", raised,
          "报错才对：调用方应该被告知 id 撞了")

    after_m = store.get(dup_id)
    check("★★ 原记录的 consolidated **没有**被重置成 0",
          int(after_m["consolidated"]) == 1, f"实际 {after_m['consolidated']}")
    check("★★ 原记录的 archived **没有**被重置成 0",
          int(after_m["archived"]) == 1, f"实际 {after_m['archived']}")
    check("原记录的 meta **没有**被清空", bool(after_m.get("meta")),
          f"实际 {after_m.get('meta')!r}")
    check("★★ 原记录的 content **没有**被替换（历史不可变）",
          after_m["content"] == "原始内容", f"实际 {after_m['content']!r}")
    # 库里此时共 5 条：会话A 1 + 会话B 1 + 带向量 1 + seed 1 + P1-9 那条 1
    # （重复写入**不该**再增加一行 —— 那才是"没有第二条"的意思）
    check("重复写入没有产生第二行", store.count() == 5,
          f"实际 {store.count()} 条；若是 6 条说明重复 id 真的插进去了")

    # ---------------------------------------------------------- P1-10
    section("3c. ★ P1-10：schema 迁移有版本记录；新库带 CHECK 约束")

    # 外部审查 P1-10（我复核成立）：
    #   > schema **没有迁移版本**、没有 CHECK 约束（type/status/alpha 都靠 Python 查）
    #
    # 修之前的实况：迁移逻辑**是散的**，每个 store 各写一套、靠"幂等判据"猜：
    #   log_store  → PRAGMA 看有没有 meta 列
    #   job_store  → PRAGMA 看有没有 dedup_key 列
    #   condensed  → 比较"有来源的记录数"与"已建边的 id 数"
    # 三套都能工作，但**看不出"这个库升到哪了"**，也没法保证迁移之间的顺序。
    #
    # ⚠️ CHECK 约束**加不到老库上** —— SQLite 的 `ALTER TABLE` 不支持 ADD CONSTRAINT，
    #    只能写在 `CREATE TABLE` 里。给老库加只能**重建表**（有真实破坏风险）。
    #    所以：**新库有 CHECK，老库保留现状**，理由写在 `store/migrations.py` 的 docstring。
    from store import migrations as _mig
    from store.log_store import LogStore as _LS

    # (a) 新库：有 CHECK，且脏数据被**数据库**拦下（不只靠 Python 校验）
    chk_db = TMP_DIR / "p10_check.db"
    chk = _LS(chk_db)
    chk.add({"content": "正常一条", "type": "user_msg", "session_id": "s"})

    with chk._cursor() as conn:
        ddl = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='memories'").fetchone()["sql"]
        check("★ 新库的 memories 带 CHECK 约束", "CHECK" in ddl.upper(),
              "新库靠 CREATE TABLE 拿到约束；老库拿不到（SQLite 限制）")

        # 绕过 add() 直接写脏数据 —— 这些正是 Python 校验拦不到的路径
        # （迁移脚本、手工 INSERT、别的工具）
        dirty_cases = [
            ("非法 type", "INSERT INTO memories (id,content,timestamp,type) "
                          "VALUES ('d1','c','t','不存在的类型')"),
            ("importance 超范围",
             "INSERT INTO memories (id,content,timestamp,type,importance) "
             "VALUES ('d2','c','t','user_msg',5.0)"),
            ("非法 intent_trust",
             "INSERT INTO memories (id,content,timestamp,type,intent_trust) "
             "VALUES ('d3','c','t','user_msg','乱写')"),
            ("consolidated 非 0/1",
             "INSERT INTO memories (id,content,timestamp,type,consolidated) "
             "VALUES ('d4','c','t','user_msg',7)"),
        ]
        blocked = []
        for why, sql in dirty_cases:
            try:
                conn.execute(sql)
            except sqlite3.IntegrityError:
                blocked.append(why)
        check(f"★★ {len(dirty_cases)} 种脏数据全被**数据库层**拦下（绕过 add() 也拦得住）",
              len(blocked) == len(dirty_cases),
              f"被拦下 {blocked}；漏掉的 {[w for w, _ in dirty_cases if w not in blocked]}")

    # (b) 迁移有版本记录，且**幂等**（重复打开不会重复跑）
    with chk._cursor() as conn:
        applied = _mig.applied_migrations(conn, store="log_store")
    check("★ 迁移有版本记录（能回答「这个库升到哪了」）",
          any(v == 1 for v, _ in applied), f"实际 {applied}")

    chk2 = _LS(chk_db)          # 再打开一次
    with chk2._cursor() as conn:
        applied2 = _mig.applied_migrations(conn, store="log_store")
        rows2 = conn.execute(
            "SELECT COUNT(*) AS n FROM schema_migrations").fetchone()["n"]
        runs2 = conn.execute(
            "SELECT MAX(run_count) AS m FROM schema_migrations").fetchone()["m"]
        skips2 = conn.execute(
            "SELECT MAX(skipped_times) AS m FROM schema_migrations").fetchone()["m"]
    check("★ 重复打开不会重复登记迁移",
          applied2 == applied and rows2 == len(applied),
          f"第一次 {len(applied)} 条，第二次 {len(applied2)} 条，表里 {rows2} 行")
    # ★★ 这一条才是"版本记录真的在起作用"的证据。
    #
    # 为什么不能只看行数：主键是 (version, name) —— 就算迁移被重复执行，
    # **行数也不会变**。我第一版只有行数断言，于是把 `apply_migrations`
    # 换成"每次都跑"，测试**照样全绿**（实测），等于核心保证不可验证。
    # `run_count`（执行次数）与 `skipped_times`（跳过次数）分开记，
    # 就是为了让"重复执行"变成一个能断言的事实。
    check("★★ 迁移函数只被**执行过 1 次**（第二次是跳过，不是重跑）",
          int(runs2 or 0) == 1,
          f"实际 run_count={runs2} —— 大于 1 说明版本记录没拦住重复执行")
    check("★ 第二次确实走了「跳过」分支（证明版本记录被读到了）",
          int(skips2 or 0) >= 1,
          f"实际 skipped_times={skips2}")

    # (c) 版本号**按 store 分开记** —— 本项目多个 store 共用一个库文件，
    #     如果共用一个全局版本号，第二个 store 的迁移会被**静默跳过**。
    with chk._cursor() as conn:
        other_store = _mig.applied_migrations(conn, store="job_store")
    check("★ 版本号按 store 分开（共库多 store 时不会互相顶掉）",
          other_store == [],
          f"job_store 读到 {other_store}（期望空 —— 它自己的迁移还没登记）")

    # (d) 老库（模拟"meta 列之前建的库"）：迁移能补齐，且数据不丢
    legacy10_db = TMP_DIR / "p10_legacy.db"
    raw = sqlite3.connect(str(legacy10_db))
    raw.execute(
        """CREATE TABLE memories (
               id TEXT PRIMARY KEY, session_id TEXT, content TEXT NOT NULL,
               importance REAL DEFAULT 0.5, timestamp TEXT NOT NULL,
               type TEXT NOT NULL, domain TEXT, source_ref TEXT, embedding BLOB,
               intent_trust TEXT DEFAULT 'high', consolidated INTEGER DEFAULT 0,
               archived INTEGER DEFAULT 0)""")      # ← 故意没有 meta 列
    raw.execute("INSERT INTO memories (id,content,timestamp,type) "
                "VALUES ('old1','老库的一条','2026-01-01T00:00:00','user_msg')")
    raw.commit()
    raw.close()

    legacy10 = _LS(legacy10_db)
    with legacy10._cursor() as conn:
        cols10 = {r["name"] for r in conn.execute("PRAGMA table_info(memories)")}
    check("★ 老库被补上 meta 列（迁移真的跑了）", "meta" in cols10,
          f"实际列 {sorted(cols10)}")
    check("★★ 补列**没有丢数据**", legacy10.count() == 1
          and legacy10.get("old1")["content"] == "老库的一条",
          f"实际 {legacy10.count()} 条")
    with legacy10._cursor() as conn:
        ddl10 = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='memories'").fetchone()["sql"]
    check("（记录现状）老库**拿不到** CHECK 约束 —— SQLite 的 ALTER TABLE 不支持",
          "CHECK" not in ddl10.upper(),
          "要给老库加约束只能重建表（有破坏风险）；当前决定是不做，见 migrations.py")

    # ---------------------------------------------------------- 参数校验
    section("4. 参数校验（错误要说人话）")
    try:
        store.add({"content": "x", "type": "lesson"})
        check("lesson 不允许进日志层", False, "居然通过了")
    except ValueError as exc:
        check("lesson 被挡下且提示指向浓缩层", "浓缩层" in str(exc), f"提示是：{exc}")

    try:
        store.add({"content": "x", "type": "user_msg", "no_such_field": 1})
        check("未知字段被挡下", False, "居然通过了")
    except ValueError as exc:
        check("未知字段被挡下并提示放 meta", "meta" in str(exc))

    try:
        store.add({"content": "", "type": "user_msg"})
        check("空内容被挡下", False, "居然通过了")
    except ValueError:
        check("空内容被挡下", True)

    # ---------------------------------------------------------- 幂等
    section("5. 幂等性（同一目录再跑一次必须还全绿）")
    store2 = LogStore(db)
    check("重复初始化不报错、不重复建表", store2.count() == store.count())
    check("再取一次还是同一条", store2.get(mem_id)["content"] == "测试")

    # ---------------------------------------------------------- 多进程并发
    section("6. 多进程并发读写（WAL 模式验证）")
    # 为什么要测：M2 会有巩固工作进程和对话进程同时读写同一个库。
    # 默认 journal 模式下一次写锁全库，并发的表现是**偶发** database is locked ——
    # 那种问题只在高并发下偶发、极难复现，所以在这里用真多进程把它钉住。
    conc_db = TMP_DIR / "concurrent.db"
    conc_store = LogStore(conc_db)
    import subprocess as _sp
    import time as _time

    writer = Path(__file__).resolve().parent / "tools" / "concurrent_writer.py"
    workers = 4
    per_worker = 25
    started = _time.perf_counter()
    procs = [
        _sp.Popen(
            [sys.executable, str(writer), str(conc_db), str(i), str(per_worker)],
            stdout=_sp.PIPE, stderr=_sp.STDOUT, cwd=str(Path(__file__).resolve().parent),
        )
        for i in range(workers)
    ]
    outputs: list[str] = []
    for proc in procs:
        raw, _ = proc.communicate(timeout=180)
        outputs.append((raw or b"").decode("utf-8", "replace"))
    elapsed = _time.perf_counter() - started

    all_ok = all(p.returncode == 0 for p in procs)
    check(f"{workers} 个进程同时读写都没失败", all_ok,
          f"退出码 {[p.returncode for p in procs]}")
    if not all_ok:
        for text in outputs:
            for line in text.splitlines():
                if "失败" in line or "Error" in line:
                    print(f"    {line.strip()}")

    expected = workers * per_worker
    actual = conc_store.count()
    check(f"{workers}×{per_worker} 条全部落库（无丢失）", actual == expected,
          f"期望 {expected}，实际 {actual}")
    check(f"并发耗时 {elapsed:.2f} 秒（4 进程共 100 次写 + 100 次读）", elapsed < 60,
          f"实际 {elapsed:.1f} 秒，过慢说明在等锁")

    # WAL 是否真的生效（不然上面的"通过"只是因为并发量小）
    import sqlite3 as _sqlite
    conn = _sqlite.connect(str(conc_db))
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()
    check("WAL 模式确实生效（不是静默回落到 delete）", mode.lower() == "wal",
          f"实际 {mode}")
    check("每个进程的会话分得开（并发下没有串会话）",
          len(conc_store.query_by_session("w0", 99)) == per_worker
          and len(conc_store.query_by_session("w3", 99)) == per_worker)

    # ---------------------------------------------------------- 汇总
    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"工作目录：{TMP_DIR}（内容：{sorted(p.name for p in TMP_DIR.iterdir())}）")
    # 机器可读结果行（纯 ASCII）：让调用方不必去数中文，见 tools/gate_runner.py 的说明
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
