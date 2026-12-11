"""Hybrid retrieval: pgvector similarity + Postgres full-text search, fused with RRF + Cross-Encoder reranking."""
import logging
import re
from functools import lru_cache

from sqlalchemy import func, literal_column, select, text
from sqlalchemy.orm import Session

from app.db import Chunk, Document, engine, settings
from app.ingestion import embed_query

log = logging.getLogger("retrieval")

CANDIDATES = 20  # how many hits each method contributes before fusion
RRF_K = 60  # standard Reciprocal Rank Fusion constant
MAX_KEYWORDS = 12


@lru_cache(maxsize=1)
def get_reranker():
    """Load the local ONNX cross-encoder once and cache it in memory."""
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    return TextCrossEncoder(model_name=settings.rerank_model)


def _rerank(query: str, items: list[dict], k: int) -> list[dict]:
    """Re-score RRF candidates with a cross-encoder; falls back to RRF order on any error."""
    if not settings.rerank_enabled or len(items) <= 1:
        return items[:k]

    try:
        scores = list(get_reranker().rerank(query, [item["content"] for item in items]))
        reranked: list[dict] = []
        for item, r_score in zip(items, scores):
            reranked.append(
                {
                    **item,
                    "rrf_score": item["score"],
                    "score": round(float(r_score), 5),
                    "reranked": True,
                }
            )
        reranked.sort(key=lambda x: x["score"], reverse=True)
        return reranked[:k]
    except Exception:  # noqa: BLE001 - never break search if reranker fails
        log.exception("Cross-encoder reranking failed; falling back to RRF order")
        return items[:k]


def ensure_search_indexes() -> None:
    """Create the full-text index (safe to re-run). Called once at startup."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS chunks_content_fts "
                "ON chunks USING gin (to_tsvector('english', content))"
            )
        )


def _keyword_query(query: str) -> str:
    """Turn a natural question into an OR-style keyword query for websearch_to_tsquery."""
    words: list[str] = []
    for word in re.findall(r"\w{2,}", query.lower()):
        if word != "or" and word not in words:
            words.append(word)
    return " or ".join(words[:MAX_KEYWORDS])


def _enable_iterative_scan(db: Session) -> None:
    """Keeps filtered vector search complete for multi-user data (pgvector 0.8+)."""
    try:
        with db.begin_nested():
            db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    except Exception:  # noqa: BLE001 - older pgvector: just continue without it
        log.debug("hnsw.iterative_scan not available; continuing without it")


def _vector_ids(
    db: Session, workspace_id: str, vector: list[float], document_ids: list[str] | None
) -> list[int]:
    distance = Chunk.embedding.cosine_distance(vector)
    stmt = (
        select(Chunk.id)
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.workspace_id == workspace_id, Document.workspace_id == workspace_id)
    )
    if document_ids:
        stmt = stmt.where(Chunk.document_id.in_(document_ids))
    stmt = stmt.order_by(distance).limit(CANDIDATES)
    return list(db.scalars(stmt))


def _keyword_ids(
    db: Session, workspace_id: str, query: str, document_ids: list[str] | None
) -> list[int]:
    keywords = _keyword_query(query)
    if not keywords:
        return []
    tsv = func.to_tsvector(literal_column("'english'"), Chunk.content)
    tsq = func.websearch_to_tsquery(literal_column("'english'"), keywords)
    stmt = (
        select(Chunk.id)
        .join(Document, Document.id == Chunk.document_id)
        .where(
            Chunk.workspace_id == workspace_id,
            Document.workspace_id == workspace_id,
            tsv.op("@@", is_comparison=True)(tsq),
        )
    )
    if document_ids:
        stmt = stmt.where(Chunk.document_id.in_(document_ids))
    stmt = stmt.order_by(func.ts_rank_cd(tsv, tsq).desc()).limit(CANDIDATES)
    return list(db.scalars(stmt))


def _rrf(rank_lists: list[list[int]]) -> list[tuple[int, float]]:
    """Reciprocal Rank Fusion: chunks ranked high by either method float to the top."""
    scores: dict[int, float] = {}
    for ids in rank_lists:
        for rank, chunk_id in enumerate(ids, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)
    return sorted(scores.items(), key=lambda item: item[1], reverse=True)


def hybrid_search(
    db: Session,
    workspace_id: str,
    query: str,
    k: int = 5,
    document_ids: list[str] | None = None,
) -> list[dict]:
    """Return the top-k chunks for this workspace, with filename + page for citations."""
    vector = embed_query(query)
    _enable_iterative_scan(db)

    vector_ids = _vector_ids(db, workspace_id, vector, document_ids)
    keyword_ids = _keyword_ids(db, workspace_id, query, document_ids)

    pool_size = max(k * 3, 15) if settings.rerank_enabled else k
    fused = _rrf([vector_ids, keyword_ids])[:pool_size]
    if not fused:
        return []

    rows = db.execute(
        select(
            Chunk.id,
            Chunk.document_id,
            Chunk.page,
            Chunk.content,
            Document.filename,
        )
        .join(Document, Document.id == Chunk.document_id)
        .where(
            Chunk.id.in_([chunk_id for chunk_id, _ in fused]),
            Document.workspace_id == workspace_id,
        )
    ).all()
    by_id = {row.id: row for row in rows}

    vector_set, keyword_set = set(vector_ids), set(keyword_ids)
    results: list[dict] = []
    for chunk_id, score in fused:
        row = by_id.get(chunk_id)
        if row is None:
            continue
        matched_by = []
        if chunk_id in vector_set:
            matched_by.append("vector")
        if chunk_id in keyword_set:
            matched_by.append("keyword")
        results.append(
            {
                "chunk_id": row.id,
                "document_id": row.document_id,
                "filename": row.filename,
                "page": row.page,
                "content": row.content,
                "score": round(score, 5),
                "matched_by": matched_by,
                "reranked": False,
            }
        )

    return _rerank(query, results, k)