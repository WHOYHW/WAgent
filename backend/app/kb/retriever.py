"""混合检索内核（文档 18 §四 v1.4 / 文档 20 §3.6 D6，K2 · O4 BM25 化）。

双路候选 → RRF 融合 → 阈值门 → Top-K：
- 全文路：**应用层 BM25 纯函数**（D6 裁决：FTS5 全套 SQLite 专有物退役，检索
  内核 DB 方言无关，SQLite/PG 一条代码路径）。字符 3-gram 分词 + AND 匹配
  （查询 ≥3 字时与 FTS5-trigram 短语子串匹配严格等价）+ 标准 BM25 排序
  （IDF 用 Lucene 变体 ``ln(1+(N-df+0.5)/(df+0.5))`` 防负权）；
- 向量路：numpy 全量余弦（D2），embedder 未配置/抛错/维度不一致时降级单路
  （D4"宁可单路，不出错路"）；
- 模式三态：hybrid / vector_only（<3 字全文路必空，纯向量兜底）/ fts_only。

缓存：文本索引（token 频率 + df + 平均文档长）与向量矩阵共用**统一语料键**
``(MAX(corpus_version), MAX(id), COUNT(*))`` 懒加载——键同零查询复用，键变
一次全行查询同时重建（ingest 失效零通知）。COUNT(*) 补键盲区：删非最大 id
且无新增时键也变；「缓存 id 已不在库中」防御仍保留为双保险。

职责边界：本层不重试、不造 meta、不产出降级文案——DB 异常向上抛，C4 语义
包装与 ToolMeta 组装是 K4 工具层职责；测试零网络（FakeEmbedder 桩）。
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Protocol

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.logging_util import get_logger
from app.orm import KbChunk

from .embedder import EmbeddingClient
from .schemas import KbHit, KbRetrievalResult, RetrievalMode

logger = get_logger("kb")

#: 全文路最小查询长度：查询 <3 字符时 3-gram token 集必空，跳过全文路
TRIGRAM_MIN_CHARS = 3

#: 全文路 n-gram 粒度（对齐 FTS5-trigram 行为契约，D6）
NGRAM_SIZE = 3

#: 单路候选池深度（§四：两路各取 Top-20 进 RRF）
CANDIDATE_POOL = 20


def ngram_tokens(text: str, n: int = NGRAM_SIZE) -> list[str]:
    """字符 n-gram 分词（纯函数）：``len(text) < n`` 时返回空列表。"""
    if len(text) < n:
        return []
    return [text[i : i + n] for i in range(len(text) - n + 1)]


class Bm25Index:
    """内存 BM25 索引（D6 纯函数）：文档 token 频率 + 文档频率 + 平均文档长。

    匹配语义 = **AND**（含全部查询 token 才进候选）；排序 = 标准 BM25。
    与 FTS5-trigram 短语匹配的等价性：查询 ≥3 字时其 3-gram 全部命中 ⟺
    原始查询作为连续子串出现（title/content 分列分词不跨列拼接，同虚表）。
    """

    __slots__ = ("ids", "doc_tfs", "doc_lens", "df", "avgdl")

    def __init__(
        self,
        ids: list[int],
        doc_tfs: list[Counter[str]],
        doc_lens: list[int],
        df: Counter[str],
        avgdl: float,
    ) -> None:
        self.ids = ids
        self.doc_tfs = doc_tfs
        self.doc_lens = doc_lens
        self.df = df
        self.avgdl = avgdl

    @classmethod
    def build(cls, ids: list[int], token_lists: list[list[str]]) -> Bm25Index:
        doc_tfs = [Counter(tokens) for tokens in token_lists]
        doc_lens = [len(tokens) for tokens in token_lists]
        df: Counter[str] = Counter()
        for tf in doc_tfs:
            df.update(tf.keys())
        avgdl = (sum(doc_lens) / len(doc_lens)) if doc_lens else 0.0
        return cls(ids, doc_tfs, doc_lens, df, avgdl)

    def search(
        self, query_tokens: set[str], *, k1: float, b: float, limit: int
    ) -> list[int]:
        """BM25 Top-limit id 列表（返回序即排名，1 基；同分按 id 升序确定性）。"""
        n_docs = len(self.ids)
        if not query_tokens or n_docs == 0 or self.avgdl <= 0:
            return []
        cand: list[int] = []  # 行索引
        for i, tf in enumerate(self.doc_tfs):
            if all(t in tf for t in query_tokens):
                cand.append(i)
        if not cand:
            return []
        scored: list[tuple[float, int]] = []
        for i in cand:
            tf_counter = self.doc_tfs[i]
            dl = self.doc_lens[i]
            norm = k1 * (1.0 - b + b * dl / self.avgdl)
            score = 0.0
            for token in query_tokens:
                tf = tf_counter.get(token, 0)
                if tf <= 0:
                    continue
                idf = math.log(1.0 + (n_docs - self.df[token] + 0.5) / (self.df[token] + 0.5))
                score += idf * tf * (k1 + 1.0) / (tf + norm)
            scored.append((score, self.ids[i]))
        scored.sort(key=lambda kv: (-kv[0], kv[1]))
        return [cid for _s, cid in scored[:limit]]


class Retriever(Protocol):
    """检索内核冻结协议（K4 工具层与黄金集桩依赖此协议，duck typing）。"""

    async def search(self, session: AsyncSession, query: str) -> KbRetrievalResult:
        """双路检索 + RRF 融合 + 阈值门。"""
        ...


class HybridRetriever:
    """应用层 BM25 + numpy 向量双路检索（文档 18 §四 v1.4，DB 方言无关）。"""

    def __init__(self, settings: Settings, embedder: EmbeddingClient | None = None) -> None:
        self._settings = settings
        self._embedder = embedder
        # 统一语料键：None = 尚未加载（键不变则两缓存零查询复用）
        self._cache_key: tuple[str, int, int] | None = None
        # 向量路缓存：ids 与归一化矩阵对齐；矩阵 None = 该键下维度不一致已标记不可用
        self._cache_ids: list[int] = []
        self._cache_matrix: np.ndarray | None = None
        # 全文路缓存（D6）：与全表行对齐（含无向量行）
        self._cache_index: Bm25Index | None = None

    async def search(self, session: AsyncSession, query: str) -> KbRetrievalResult:
        stripped = query.strip()
        fts_usable = len(stripped) >= TRIGRAM_MIN_CHARS
        fts_ids = await self._bm25_search(session, query) if fts_usable else []

        qvec = await self._query_vector(query)
        vec_ids: list[int] | None = None
        if qvec is not None:
            vec_ids = await self._vector_search(session, qvec)

        if vec_ids is not None:
            mode = RetrievalMode.HYBRID if fts_usable else RetrievalMode.VECTOR_ONLY
        else:
            mode = RetrievalMode.FTS_ONLY
            vec_ids = []

        fused = self._rrf_fuse(fts_ids, vec_ids)
        gated = [(cid, score) for cid, score in fused if score >= self._settings.kb_score_threshold]
        top = gated[: self._settings.kb_top_k]
        rows = await self._fetch_rows(session, [cid for cid, _ in top])
        hits = []
        for cid, score in top:
            row = rows.get(cid)
            if row is None:
                # 防御：缓存 id 已不在库中（键竞态窗口的双保险，COUNT(*) 已消除
                # 常规路径盲区）——跳过该块，不让整个检索降级成不可访问
                continue
            hits.append(
                KbHit(
                    doc_id=row.doc_id,
                    title=row.title,
                    content=row.content,
                    source_url=row.source_url,
                    anchor=row.anchor,
                    score=score,
                )
            )
        return KbRetrievalResult(hits=hits, mode=mode)

    # ---- 全文路（应用层 BM25，D6）----

    async def _bm25_search(self, session: AsyncSession, query: str) -> list[int]:
        """3-gram AND 候选 → BM25 序候选 id 列表（返回序即排名，1 基）。"""
        await self._ensure_caches(session)
        if self._cache_index is None:
            return []
        return self._cache_index.search(
            set(ngram_tokens(query.strip())),
            k1=self._settings.kb_bm25_k1,
            b=self._settings.kb_bm25_b,
            limit=CANDIDATE_POOL,
        )

    # ---- 向量路（numpy 全量余弦）----

    async def _query_vector(self, query: str) -> np.ndarray | None:
        """查询向量化；embedder 未配置或抛错 → None（D4 降级，记日志不重试）。"""
        if self._embedder is None:
            return None
        try:
            vectors = await self._embedder.embed_texts([query])
        except Exception as exc:  # noqa: BLE001 —— 设计裁决：embed 失败一律降级单路
            logger.warning("kb 向量路 embed 失败，降级全文单路", error=type(exc).__name__)
            return None
        return np.asarray(vectors[0], dtype=np.float32)

    async def _vector_search(self, session: AsyncSession, qvec: np.ndarray) -> list[int] | None:
        """全量余弦 Top-20 id 序；None = 向量路降级（矩阵不可用/维度不一致）。"""
        await self._ensure_caches(session)
        if self._cache_matrix is None:
            return None
        if self._cache_matrix.shape[0] == 0:
            return []  # 语料尚无向量，向量路合法空（ingest 后键变自动重载）
        if self._cache_matrix.shape[1] != qvec.shape[0]:
            logger.warning(
                "kb 查询向量维度与矩阵不一致，降级全文路",
                query_dim=int(qvec.shape[0]), matrix_dim=int(self._cache_matrix.shape[1]),
            )
            return None
        norm = float(np.linalg.norm(qvec))
        q = qvec / norm if norm > 0 else qvec  # 零向量守卫：保持零向量，不产生 NaN
        scores = self._cache_matrix @ q
        order = np.argsort(-scores, kind="stable")[:CANDIDATE_POOL]
        return [self._cache_ids[int(i)] for i in order]

    async def _ensure_caches(self, session: AsyncSession) -> None:
        """统一语料键懒加载：键同复用，键变一次全行查询同时重建两缓存。

        键 = ``(MAX(corpus_version), MAX(id), COUNT(*))`` 全表聚合（COUNT 消除
        「删非最大 id 且无新增」盲区）。向量矩阵只加载模型匹配且已向量化的行；
        全文索引加载全表行（title/content 分列 3-gram，不跨列拼接，同 FTS5 虚表）。
        """
        key = await self._corpus_key(session)
        if key == self._cache_key:
            return
        rows = (
            await session.execute(
                select(
                    KbChunk.id,
                    KbChunk.title,
                    KbChunk.content,
                    KbChunk.embedding,
                    KbChunk.embedding_model,
                ).order_by(KbChunk.id)
            )
        ).all()

        # 全文路：全表行
        all_ids: list[int] = []
        token_lists: list[list[str]] = []
        for cid, title, content, _blob, _model in rows:
            all_ids.append(int(cid))
            token_lists.append(ngram_tokens(title) + ngram_tokens(content))
        index = Bm25Index.build(all_ids, token_lists)

        # 向量路：模型匹配且已向量化行
        ids: list[int] = []
        vecs: list[np.ndarray] = []
        dim: int | None = None
        consistent = True
        for cid, _title, _content, blob, model in rows:
            if blob is None or model != self._settings.kb_embedding_model:
                continue
            v = np.frombuffer(blob, dtype=np.float32)
            if dim is None:
                dim = int(v.shape[0])
            elif int(v.shape[0]) != dim:
                consistent = False
                break
            ids.append(int(cid))
            vecs.append(v.copy())
        if not consistent:
            logger.warning("kb 向量维度不一致，本语料键标记向量路不可用", corpus_key=str(key))
            matrix = None
        elif vecs:
            matrix = np.stack(vecs).astype(np.float32)
            norms = np.linalg.norm(matrix, axis=1, keepdims=True)
            matrix = matrix / np.where(norms > 0, norms, np.float32(1.0))  # 零向量守卫
        else:
            matrix = np.zeros((0, dim or 0), dtype=np.float32)

        self._cache_key = key
        self._cache_ids = ids
        self._cache_matrix = matrix
        self._cache_index = index

    async def _corpus_key(self, session: AsyncSession) -> tuple[str, int, int]:
        """统一缓存键：全表 ``(MAX(corpus_version), MAX(id), COUNT(*))``。"""
        row = (
            await session.execute(
                select(func.max(KbChunk.corpus_version), func.max(KbChunk.id), func.count())
            )
        ).one()
        return (row[0] or "", int(row[1] or 0), int(row[2] or 0))

    # ---- 融合与收口 ----

    def _rrf_fuse(self, fts_ids: list[int], vec_ids: list[int]) -> list[tuple[int, float]]:
        """RRF：score(d) = Σ 1/(k + rank_i(d))；同分平局按 id 升序（确定性）。"""
        scores: dict[int, float] = {}
        for ids in (fts_ids, vec_ids):
            for rank, cid in enumerate(ids, start=1):
                scores[cid] = scores.get(cid, 0.0) + 1.0 / (self._settings.kb_rrf_k + rank)
        return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))

    async def _fetch_rows(self, session: AsyncSession, ids: list[int]) -> dict[int, KbChunk]:
        """按 Top-K id 回查命中块行（缓存只存 id 与派生索引，内存轻量）。"""
        if not ids:
            return {}
        result = await session.execute(select(KbChunk).where(KbChunk.id.in_(ids)))
        return {row.id: row for row in result.scalars()}


__all__ = [
    "Bm25Index",
    "CANDIDATE_POOL",
    "NGRAM_SIZE",
    "TRIGRAM_MIN_CHARS",
    "HybridRetriever",
    "Retriever",
    "ngram_tokens",
]
