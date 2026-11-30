"""BGE-M3 semantic chunking and parent/child indexing orchestration."""

import math
import logging
import time

from ..integrations.milvus_rag import MilvusRAGStore
from ..integrations.rag_models import RAGModelClient
from .rag_chunking import ChunkConfig, StructureBlock, chunk_document

logger = logging.getLogger(__name__)


class _StageTimer:
    """Accumulate wall-clock time for indexing stages without external state."""

    def __init__(self):
        self.current_stage = ""
        self.current_started = 0.0
        self.duration_ms = {}
        self.call_count = {}

    def start(self, stage: str) -> None:
        if self.current_stage:
            self.stop()
        self.current_stage = stage
        self.current_started = time.perf_counter()
        self.call_count[stage] = self.call_count.get(stage, 0) + 1

    def stop(self) -> None:
        if not self.current_stage:
            return
        elapsed = round((time.perf_counter() - self.current_started) * 1000)
        self.duration_ms[self.current_stage] = (
            self.duration_ms.get(self.current_stage, 0) + elapsed
        )
        self.current_stage = ""
        self.current_started = 0.0

    def stop_all(self) -> None:
        self.stop()

    def report(self, **counts) -> dict:
        self.stop_all()
        return {
            "duration_ms": dict(self.duration_ms),
            "call_count": dict(self.call_count),
            **counts,
        }


def _resource_snapshot() -> dict:
    """Capture process-level CPU/RSS without leaking host or user identifiers."""
    try:
        import psutil
    except ImportError:
        return {}
    process = psutil.Process()
    with process.oneshot():
        cpu_time = process.cpu_times()
        return {
            "rss_mb": round(process.memory_info().rss / (1024 * 1024), 2),
            "cpu_percent": round(process.cpu_percent(interval=None) or 0.0, 2),
            "cpu_time_s": round(cpu_time.user + cpu_time.system, 3),
        }


def _batches(items: list[str], size: int = 16):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _cosine(left: list[float], right: list[float]) -> float:
    numerator = sum(a * b for a, b in zip(left, right))
    denominator = math.sqrt(sum(a * a for a in left) * sum(b * b for b in right))
    return numerator / denominator if denominator else 0.0


def index_structure_blocks(organization_id: str, document_id: str, title: str,
                           blocks: list[StructureBlock], *, metadata: dict | None = None,
                           model_client: RAGModelClient | None = None,
                           store: MilvusRAGStore | None = None,
                           heartbeat=None,
                           on_progress=None,
                           on_metrics=None,
                           config: ChunkConfig = ChunkConfig()) -> int:
    """Create structure-aware chunks, embed dense+sparse features and write Milvus.

    If ``on_metrics`` is supplied it receives durable timing/count snapshots at each
    stage boundary. Callers must treat the final callback as the authoritative
    summary; earlier snapshots may only cover completed stages.
    """
    if not blocks:
        raise ValueError("文档没有可索引的结构块")
    model_client = model_client or RAGModelClient()
    store = store or MilvusRAGStore()
    source_blocks = [block for block in blocks if block.content_type == "text" and block.text.strip()]
    vectors_by_text = {}
    timer = _StageTimer()
    resources = _resource_snapshot()
    for start in range(0, len(source_blocks), 16):
        current = source_blocks[start:start + 16]
        if heartbeat:
            heartbeat()
        timer.start("source_embedding")
        vectors = model_client.embed([block.text for block in current])
        timer.stop()
        for block, vector in zip(current, vectors):
            vectors_by_text.setdefault(block.text, vector.dense)
        if on_progress:
            on_progress("计算语义向量", min(start + len(current), len(source_blocks)), len(source_blocks))
        if on_metrics:
            on_metrics(timer.report(source_blocks=len(source_blocks),
                                    embedded_source_blocks=len(vectors_by_text),
                                    resources=resources))

    def similarity(left: str, right: str) -> float:
        left_vector = vectors_by_text.get(left)
        right_vector = vectors_by_text.get(right)
        if left_vector is None or right_vector is None:
            return 1.0
        return _cosine(left_vector, right_vector)

    document_metadata = metadata or {}
    timer.start("chunking")
    chunks = chunk_document(document_id, blocks, config=config, similarity=similarity,
                            document_metadata=document_metadata)
    timer.stop()
    if on_metrics:
        on_metrics(timer.report(source_blocks=len(source_blocks),
                                embedded_source_blocks=len(vectors_by_text),
                                generated_chunks=len(chunks), resources=resources))
    indexable = [chunk for chunk in chunks if chunk.get("content", "").strip()]
    records = []
    cursor = 0
    if on_progress:
        on_progress("嵌入检索块", 0, len(indexable))
    for batch in _batches([chunk["content"] for chunk in indexable]):
        if heartbeat:
            heartbeat()
        timer.start("chunk_embedding")
        vectors = model_client.embed(batch)
        timer.stop()
        for chunk, vector in zip(indexable[cursor:cursor + len(batch)], vectors):
            records.append({
                **chunk,
                "organization_id": organization_id,
                "title": title,
                "language": document_metadata.get("language", ""),
                "domain": document_metadata.get("domain", "通用"),
                "product": document_metadata.get("product", ""),
                "model_year": document_metadata.get("model_year", ""),
                "version": document_metadata.get("version", ""),
                "system": document_metadata.get("system", ""),
                "embedding_model": vector.model_name or "unresolved",
                "embedding_revision": vector.model_revision or "unresolved",
                "index_version": MilvusRAGStore.INDEX_VERSION,
                "dense_vector": vector.dense,
                "sparse_vector": vector.sparse,
            })
        cursor += len(batch)
        if on_progress:
            on_progress("嵌入检索块", cursor, len(indexable))
        if on_metrics:
            on_metrics(timer.report(source_blocks=len(source_blocks),
                                    embedded_source_blocks=len(vectors_by_text),
                                    generated_chunks=len(chunks),
                                    indexable_chunks=len(indexable),
                                    embedded_chunks=cursor, resources=resources))
    if not records:
        raise ValueError("文档没有可向量化的文本块")
    if heartbeat:
        heartbeat()
    timer.start("milvus_write")
    store.ensure_collection()
    store.delete_document(organization_id, document_id)
    if on_progress:
        on_progress("写入 Milvus", 0, len(records))
    try:
        inserted = store.insert(
            records,
            progress=(lambda completed, total: on_progress("写入 Milvus", completed, total))
            if on_progress else None,
        )
        if inserted != len(records):
            raise RuntimeError(f"Milvus 写入数量不一致：计划 {len(records)} 条，返回 {inserted} 条")
    except Exception:
        try:
            store.delete_document(organization_id, document_id)
        except Exception:
            logger.exception("Failed to remove incomplete RAG index generation document_id=%s",
                             document_id)
        raise
    timer.stop()
    final_resources = _resource_snapshot()
    if on_metrics:
        on_metrics(timer.report(source_blocks=len(source_blocks),
                                embedded_source_blocks=len(vectors_by_text),
                                generated_chunks=len(chunks),
                                indexable_chunks=len(indexable),
                                inserted=inserted,
                                start_resources=resources,
                                end_resources=final_resources))
    return inserted
