import pytest

from app.integrations.rag_models import EmbeddingPair
from app.modules.rag_chunking import ChunkConfig, StructureBlock
from app.integrations.milvus_rag import MilvusRAGStore
from app.modules.rag_indexing import index_structure_blocks


class FakeModels:
    def embed(self, texts):
        return [EmbeddingPair([1.0] + [0.0] * 1023, {7: 0.5}, "BAAI/bge-m3", "test-revision")
                for _ in texts]


class FakeStore:
    def __init__(self):
        self.records = []
        self.deleted = []
        self.ensured = False

    def ensure_collection(self):
        self.ensured = True

    def delete_document(self, organization_id, document_id):
        self.deleted.append((organization_id, document_id))

    def insert(self, records, progress=None):
        self.records = list(records)
        if progress:
            progress(len(self.records), len(self.records))
        return len(self.records)


def test_indexer_embeds_hierarchy_and_replaces_only_target_document():
    store = FakeStore()
    blocks = [
        StructureBlock("p1", "Brake fluid must meet the specified standard.", chapter_path=("Brakes",)),
        StructureBlock("p2", "Check the reservoir level before driving.", chapter_path=("Brakes",)),
        StructureBlock("t1", "Fuse | Rating\nF1 | 10 A", "table", ("Electrical",)),
    ]
    inserted = index_structure_blocks("org", "doc", "Manual", blocks,
                                      metadata={"product": "Model X"},
                                      model_client=FakeModels(), store=store,
                                      config=ChunkConfig(parent_tokens=100, child_tokens=50))
    assert inserted == len(store.records)
    assert store.ensured is True
    assert store.deleted == [("org", "doc")]
    assert {row["level"] for row in store.records} == {"parent", "child"}
    assert {row["content_type"] for row in store.records} == {"text", "table"}
    assert all(row["organization_id"] == "org" for row in store.records)
    assert all(row["dense_vector"][0] == 1.0 for row in store.records)
    assert all(row["embedding_model"] == "BAAI/bge-m3" for row in store.records)
    assert all(row["embedding_revision"] == "test-revision" for row in store.records)
    assert all(row["index_version"] == MilvusRAGStore.INDEX_VERSION for row in store.records)


def test_indexer_reports_stage_durations_and_counts():
    store = FakeStore()
    blocks = [
        StructureBlock("p1", "Brake fluid must meet the specified standard.", chapter_path=("Brakes",)),
        StructureBlock("p2", "Check the reservoir level before driving.", chapter_path=("Brakes",)),
    ]
    metrics_snapshots = []
    inserted = index_structure_blocks(
        "org", "doc", "Manual", blocks, model_client=FakeModels(), store=store,
        config=ChunkConfig(parent_tokens=100, child_tokens=50),
        on_metrics=metrics_snapshots.append,
    )
    assert inserted == len(store.records)
    final = metrics_snapshots[-1]
    assert final["source_blocks"] == 2
    assert final["embedded_source_blocks"] == 2
    assert final["generated_chunks"] == final["indexable_chunks"]
    assert final["inserted"] == inserted
    for stage in ("source_embedding", "chunking", "chunk_embedding", "milvus_write"):
        assert stage in final["duration_ms"]
        assert final["call_count"][stage] >= 1


def test_indexer_removes_partial_generation_when_milvus_insert_fails():
    class PartiallyFailingStore(FakeStore):
        def insert(self, records, progress=None):
            self.records = list(records[:1])
            raise RuntimeError("simulated Milvus write failure")

    store = PartiallyFailingStore()
    with pytest.raises(RuntimeError, match="simulated Milvus write failure"):
        index_structure_blocks(
            "org", "generation", "Manual",
            [StructureBlock("p1", "Brake fluid must meet the specified standard.")],
            model_client=FakeModels(), store=store,
            config=ChunkConfig(parent_tokens=100, child_tokens=50),
        )

    assert len(store.records) == 1
    assert store.deleted == [("org", "generation"), ("org", "generation")]
