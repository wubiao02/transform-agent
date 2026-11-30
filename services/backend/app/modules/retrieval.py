import logging
import time

from sqlalchemy import select
from sqlalchemy.orm import Session
from ..config import settings
from ..models import KnowledgeDocument, Term, Memory
from .quality import normalize, applies, check
from .rag_applicability import document_is_applicable
from .rag_retrieval import RAGUnavailableError, search_rag

logger = logging.getLogger(__name__)


def search(db: Session, organization_id: str, query: str, domain: str = "", limit: int = 5,
           metadata: dict | None = None, query_expander=None) -> list[dict]:
    """RAG-only knowledge retrieval; glossary and approved TM remain separate."""
    if not settings.rag_enabled:
        return []
    ready_documents = db.scalars(select(KnowledgeDocument).where(
        KnowledgeDocument.organization_id == organization_id,
        KnowledgeDocument.status == "ready",
    )).all()
    started = time.perf_counter()
    applicable_documents = [document for document in ready_documents
                            if document_is_applicable(document, metadata)]
    if not applicable_documents:
        return []
    # The relational allow-list enforces market and document applicability;
    # Milvus only receives active generation IDs, avoiding stale index rows.
    active_index_ids = [document.active_index_id or document.id for document in applicable_documents]
    scoped_metadata = {"document_ids": active_index_ids}
    applicability_ms = max(1, round((time.perf_counter() - started) * 1000))
    metrics = {}
    rows = search_rag(query, organization_id, domain=domain, metadata=scoped_metadata,
                      on_metrics=metrics.update, query_expander=query_expander)
    timings = {"applicability": applicability_ms}
    timings.update(metrics.get("timings", {}))
    metrics["timings"] = timings
    if rows:
        rows[0]["timings"] = timings
        rows[0]["query_metrics"] = metrics
    elif metrics:
        # Keep score-only evidence for threshold rejections without logging the query or chunk text.
        logger.info("RAG returned no evidence; ranking audit=%s", metrics)
    return rows


def glossary(db: Session, org: str, source_language: str, target_language: str, domain: str) -> list[dict]:
    rows = db.scalars(select(Term).where(Term.organization_id == org, Term.source_language == source_language,
                                       Term.target_language == target_language, Term.domain.in_([domain, "通用"]))).all()
    return [{"source": t.source, "target": t.target, "forbidden": t.forbidden, "domain": t.domain} for t in rows]


def exact_memory_candidates(db: Session, org: str, sl: str, tl: str, domain: str) -> dict[str, list]:
    """Load the bounded, newest-first approved memory candidates once per task."""
    rows = db.scalars(select(Memory).where(Memory.organization_id == org, Memory.source_language == sl,
                                          Memory.target_language == tl, Memory.domain == domain, Memory.demo == False)
                      .order_by(Memory.created_at.desc()).limit(2000)).all()
    candidates = {}
    for memory in rows:
        candidates.setdefault(normalize(memory.source), []).append(memory)
    return candidates


def select_exact_memory(source: str, candidates: dict[str, list], terms: list):
    """Select the newest normalized exact match that still satisfies the glossary."""
    return next((memory for memory in candidates.get(normalize(source), ())
                 if not check(source, memory.target, terms)), None)


def exact_memory(db: Session, org: str, source: str, sl: str, tl: str, domain: str, terms: list):
    candidates = exact_memory_candidates(db, org, sl, tl, domain)
    return select_exact_memory(source, candidates, terms)
