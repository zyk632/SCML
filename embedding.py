"""嵌入封装：把文本变成向量。

四种后端（`EMBED_BACKEND` 环境变量切换）：
    local —— 本地 `sentence-transformers` 模型（**本项目选定路线**，全本地、免费、有语义）
    mock  —— 确定性哈希向量，**零网络、零费用**，用于离线自检
    api   —— 第三方嵌入服务（DeepSeek **没有**嵌入接口，实测 404，别填它的地址）
    none  —— 不产生向量（检索退化成只算近因+重要性）

⚠️ 2026-10-14 实测：DeepSeek 不提供嵌入接口
    `POST https://api.deepseek.com/embeddings` → **HTTP 404**
    （同一次实测里 chat/completions 是 200，说明 key 和网络都没问题）。
    所以"走 API 嵌入"这条路在本项目里只能指向第三方服务，不能指向 DeepSeek。

为什么必须保留 mock：
    mock 用的是**哈希向量，和语义完全无关**。它能验证的是
        · 排序公式对不对（系数、衰减、gamma）
        · 字段完不完整
        · 管线连不连通
    它**不能**验证语义相关性 —— 用 mock 跑出来的"检索效果"不能当成效果证据。
    要验证语义，必须用 local 或 api 后端。这也是自检能离线、不花钱的原因。

一个必须守住的点：向量统一 L2 归一化后再存。
    检索用的是余弦相似度，而归一化向量的点积就等于余弦（省一次除法、也省得量纲不一致）。
    本地后端**不依赖**模型自己是否归一化，我们一律再归一化一次。
"""

from __future__ import annotations

import hashlib
import math
import struct
import threading

import config

MOCK_DIM = 256  # 哈希向量维度；不跟 EMBED_DIM 走，免得换模型时把旧测试库带崩

# 本地模型全局缓存。模型加载要 1-3 秒、占几百 MB 内存，
# 每次写一条记忆都重新加载是不可接受的（实测过一次，慢到没法用）。
_LOCAL_MODEL_CACHE: dict[str, object] = {}

# 2026-10-19：多人并发时两个线程可能同时"首次加载"同一个模型
# （加载两次 = 多占几百 MB，且拿到的可能是两个不同对象）。
# 所以加载过程必须串行。
_LOAD_LOCK = threading.Lock()

# sentence-transformers 的 `encode` 不承诺线程安全（底层 torch 有共享缓冲），
# 4 个会话并发时同时 encode 可能互相踩。嵌入本身是**毫秒级**的，
# 而一轮回答真正慢的是 LLM（秒级）—— 所以这里用一把锁串行化编码，
# 对总吞吐影响很小，换来的是确定性。
_ENCODE_LOCK = threading.Lock()


def _l2_normalize(vector: list[float]) -> list[float]:
    """L2 归一化。零向量原样返回（归一化不了，但也不能崩）。"""
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0.0:
        return list(vector)
    return [x / norm for x in vector]


def _hash_vector(text: str, dim: int = MOCK_DIM) -> list[float]:
    """确定性哈希向量：同样的文本永远得到同样的向量。

    实现要点（这几个选择都有理由）：
      · 先对文本做 sha256 再当种子 —— Python 的 hash() 对 str 有随机盐，
        每次进程启动结果都不同，那测试就不可能幂等了。
      · 每个维度用 blake2b(key=维度号, msg=种子) 取 4 字节当 int32 ——
        比生成 dim 个不同种子的 random 便宜得多，也更好复现。
      · 结果 L2 归一化，这样点积 = 余弦，和其它后端口径一致。
    """
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    values: list[float] = []
    for i in range(dim):
        raw = hashlib.blake2b(digest, key=struct.pack(">I", i), digest_size=4).digest()
        as_int = int.from_bytes(raw, "big", signed=True)
        values.append(as_int / 2_147_483_648.0)  # 映射到 [-1, 1)
    return _l2_normalize(values)


class MockEmbedder:
    """离线嵌入。零网络调用，结果完全确定。"""

    name = "mock"

    def __init__(self, dim: int = MOCK_DIM) -> None:
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        return _hash_vector(text, self.dim)

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self.embed(t) for t in texts]


class NullEmbedder:
    """不产生向量。检索退化成只看近因与重要性。"""

    name = "none"
    dim = 0

    def embed(self, text: str) -> list[float]:
        return []

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [[] for _ in texts]


class LocalEmbedder:
    """本地 sentence-transformers 模型。全本地、免费、**有真实语义**。

    这是本项目实际用的后端。选它不选 API 的原因见模块 docstring（DeepSeek 没有嵌入接口）。

    实现上两个要点：

    1. **模型懒加载 + 全局缓存**。加载一次要 1–3 秒、占几百 MB 内存。
       如果每条记忆都重新加载，程序会慢到没法用。所以第一次用到才加载，
       之后所有 LocalEmbedder 实例共享同一个模型对象。

    2. **一律自己再 L2 归一化**。不依赖模型或 `normalize_embeddings` 参数的默认行为 ——
       这样不管换哪个模型，存进库的向量口径都一致（归一化向量的点积就是余弦）。

    关于 GPU：**不用**。本项目向量总量是几百到几千条，CPU 上嵌入是秒级的事；
    GPU 快 10 倍也只是 3 秒变 0.3 秒，为此增加显存和驱动的不确定性不划算。
    """

    name = "local"

    def __init__(self, model_name: str | None = None, device: str | None = None) -> None:
        self.model_name = model_name or config.EMBED_MODEL
        self.device = device or config.EMBED_DEVICE
        self._model = None
        self._dim: int | None = None

    # ---- 模型加载
    def _load(self):
        """按需加载模型，并在同进程内缓存（**加载过程加锁**，防并发重复加载）。"""
        if self._model is not None:
            return self._model
        # 缓存键带上 device：万一以后有人把 device 改成 cuda，
        # 不至于拿到 CPU 上加载的那个模型对象（那种错误很难查）
        cache_key = f"{self.model_name}@{self.device}"
        with _LOAD_LOCK:
            cached = _LOCAL_MODEL_CACHE.get(cache_key)
            if cached is not None:
                self._model = cached
                return self._model

            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as exc:  # pragma: no cover - 取决于环境
                raise RuntimeError(
                    "本地嵌入需要 sentence-transformers，但没装。\n"
                    "装法：.venv\\Scripts\\python.exe -m pip install sentence-transformers\n"
                    "不想装的话把 EMBED_BACKEND 改成 mock（只能验公式，不能验语义）。"
                ) from exc

            model = SentenceTransformer(self.model_name, device=self.device)
            _LOCAL_MODEL_CACHE[cache_key] = model
            self._model = model
            return model

    @property
    def dim(self) -> int:
        """向量维度。从模型自己问出来，不写死配置里的数字。"""
        if self._dim is None:
            model = self._load()
            # sentence-transformers 6.x 把方法改名了（get_sentence_embedding_dimension
            # → get_embedding_dimension）。两个都试，免得锁死某个版本。
            getter = getattr(model, "get_embedding_dimension", None) or getattr(
                model, "get_sentence_embedding_dimension"
            )
            self._dim = int(getter())
        return self._dim

    # ---- 编码
    def embed(self, text: str) -> list[float]:
        return self.embed_batch([text])[0]

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """批量编码。

        批处理不是优化而是正确性考虑：一次 encode 多句比循环单句快很多，
        而 M2 巩固时要一次嵌一整簇记忆。
        """
        if not texts:
            return []
        model = self._load()
        with _ENCODE_LOCK:
            vectors = model.encode(
                list(texts),
                batch_size=32,
                show_progress_bar=False,
                convert_to_numpy=True,
            )
        return [_l2_normalize([float(x) for x in vector]) for vector in vectors]


class ApiEmbedder:
    """第三方嵌入服务的客户端。

    ⚠️ DeepSeek **没有**嵌入接口（实测 `POST /embeddings` → 404），所以
    `EMBED_BASE_URL` 千万不要填 DeepSeek 的地址，要填别的服务商。

    同样**不猜接口路径**：不同服务商的请求/响应格式不一样，
    与其写一个看起来对、一跑就 404 的东西，不如把话说清楚。
    真要接的时候，按服务商文档把 `_call_api` 填上即可（`EMBED_BASE_URL` 已建位）。
    """

    name = "api"

    def __init__(self, model: str, dim: int, api_key: str, base_url: str) -> None:
        self.model = model
        self.dim = dim
        self.api_key = api_key
        self.base_url = base_url

    def embed(self, text: str) -> list[float]:
        raise NotImplementedError(
            "第三方嵌入后端还没接。DeepSeek 没有嵌入接口（实测 404），"
            "所以这里需要填 EMBED_BASE_URL 指向别的服务商，并按它的文档实现 _call_api。"
            "当前请用 EMBED_BACKEND=local（本地模型）或 mock（离线测试）。"
        )

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self.embed(t) for t in texts]


def get_embedder(backend: str | None = None):
    """按配置拿一个嵌入器。

    默认取 `config.EMBED_BACKEND`。自检里可以直接传 "mock" 强制离线。
    """
    name = (backend or config.EMBED_BACKEND).strip().lower()
    if name == "mock":
        return MockEmbedder()
    if name == "none":
        return NullEmbedder()
    if name == "local":
        return LocalEmbedder()
    if name == "api":
        return ApiEmbedder(
            model=config.EMBED_MODEL,
            dim=config.EMBED_DIM,
            api_key=config.EMBED_API_KEY,
            base_url=config.EMBED_BASE_URL,
        )
    raise ValueError(
        f"未知的嵌入后端 '{name}'；可选 local / mock / api / none（见 config.EMBED_BACKEND）"
    )


# ------------------------------------------------------------------ 向量工具

def cosine_similarity(a: list[float], b: list[float]) -> float:
    """余弦相似度。任一为空、维度不一致、或出现零向量，都返回 0.0。

    返回 0.0 而不是抛异常是有意的：一条没有向量的旧记录不该让整次检索崩掉，
    它只是"相关性算不出来"而已（近因和重要性照常参与打分）。
    """
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b, strict=True):
        dot += x * y
        na += x * x
        nb += y * y
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / math.sqrt(na * nb)


def make_test_vector(seed_text: str, dim: int = MOCK_DIM) -> list[float]:
    """造一个测试用向量。

    ⚠️ 这是**测试工具，不是机制的一部分**，所以刻意放在 embedding.py 而不是
    memory/ 下。它的用途是构造"已知相似度"的场景：自检里需要一条和目标几乎
    同向的向量来当"语义相关"的记录，而哈希向量之间近似正交，天然做不到这件事。

    做法：hash(seed) 当种子 → 每个维度取均匀随机数 → L2 归一化。
    """
    digest = hashlib.sha256(seed_text.encode("utf-8")).digest()
    values: list[float] = []
    for i in range(dim):
        raw = hashlib.blake2b(digest, key=struct.pack(">I", i), digest_size=8).digest()
        values.append(int.from_bytes(raw, "big") / float(1 << 64) * 2.0 - 1.0)
    return _l2_normalize(values)


def blend_vectors(base: list[float], other: list[float], weight: float) -> list[float]:
    """(1-weight)·base + weight·other，再归一化。

    用来造"相关但不相同"的测试向量：weight 越大越像 other。
    同样只是测试工具。
    """
    if len(base) != len(other):
        raise ValueError(f"维度不一致：{len(base)} vs {len(other)}")
    mixed = [(1.0 - weight) * b + weight * o for b, o in zip(base, other, strict=True)]
    return _l2_normalize(mixed)


def zero_vector(dim: int = MOCK_DIM) -> list[float]:
    """全零向量。**只给测试用**。

    用途：构造"与查询完全无关"的记录。这一点很关键 ——
    如果用随机单位向量冒充"无关"，它和查询的余弦是个随机小数（典型 0.05 上下但不确定），
    手算核对分差时就多出一项干扰，测试要么不稳、要么白测。
    全零向量的余弦按定义是 0.0（cosine_similarity 里显式兜底），相关项干净地归零。
    """
    return [0.0] * dim
