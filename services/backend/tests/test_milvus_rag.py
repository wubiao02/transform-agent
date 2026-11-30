import pytest

from app.integrations.milvus_rag import MilvusRAGStore


class FakeMilvus:
    def __init__(self):
        self.inserted = []
        self.search_calls = []

    def has_collection(self, _collection):
        return True

    def load_collection(self, _collection):
        return None

    def insert(self, _collection, rows):
        self.inserted.extend(rows)

    def search(self, **kwargs):
        self.search_calls.append(kwargs)
        return [[{"id": "child", "distance": 0.8, "entity": {"content": "Relevant"}}]]


def record(identifier="child"):
    return {"id": identifier, "organization_id": "org", "document_id": "doc",
            "parent_id": "parent", "level": "child", "content_type": "text",
            "content": "Brake fluid", "dense_vector": [0.1] * 1024,
            "sparse_vector": {10: 0.5}, "chapter_path": ["Brakes"], "pages": [4],
            "object_refs": [], "document_metadata": {"product": "Model X"}}


def test_store_inserts_parent_child_metadata_and_vectors():
    client = FakeMilvus()
    store = MilvusRAGStore(client=client)
    assert store.insert([record()]) == 1
    inserted = client.inserted[0]
    assert inserted["dense_vector"] == [0.1] * 1024
    assert inserted["sparse_vector"] == {10: 0.5}
    assert inserted["parent_id"] == "parent"
    assert inserted["page_start"] == inserted["page_end"] == 4
    assert inserted["embedding_model"] == "unresolved"
    assert inserted["embedding_revision"] == "unresolved"
    assert inserted["index_version"] == MilvusRAGStore.INDEX_VERSION


def test_store_search_applies_organization_and_requested_metadata_filters():
    client = FakeMilvus()
    store = MilvusRAGStore(client=client)
    dense, sparse = store.search("org", [0.1] * 1024, {10: 0.5}, dense_limit=8,
                                 sparse_limit=9, domain="Powertrain",
                                 metadata={"product": 'Model "X"', "language": "en"})
    assert len(dense) == len(sparse) == 1
    expression = client.search_calls[0]["filter"]
    assert 'organization_id == "org"' in expression
    assert 'level == "child"' in expression
    assert 'product == "Model \\"X\\""' in expression
    assert 'language == "en"' in expression
    assert 'domain == "Powertrain" or domain == "通用"' in expression
    assert client.search_calls[0]["search_params"]["params"]["ef"] >= 8
    assert client.search_calls[1]["search_params"] == {"metric_type": "IP", "params": {}}


def test_sparse_search_does_not_drop_low_weight_cross_language_terms():
    client = FakeMilvus()
    store = MilvusRAGStore(client=client)
    store.search("org", [0.1] * 1024, {10: 0.0005}, dense_limit=8, sparse_limit=9)
    assert client.search_calls[1]["anns_field"] == "sparse_vector"
    assert client.search_calls[1]["search_params"] == {"metric_type": "IP", "params": {}}


def test_store_rejects_non_finite_dense_values():
    client = FakeMilvus()
    store = MilvusRAGStore(client=client)
    item = record()
    item["dense_vector"] = [float("nan")] + [0.1] * 1023
    with pytest.raises(ValueError, match="非有限值"):
        store.insert([item])


def test_existing_collection_must_match_current_schema_and_dimension():
    class IncompatibleMilvus(FakeMilvus):
        def describe_collection(self, _collection):
            return {"fields": [
                {"name": "dense_vector", "params": {"dim": "768"}},
                {"name": "id"},
            ]}

    store = MilvusRAGStore(client=IncompatibleMilvus())
    with pytest.raises(RuntimeError, match="缺少当前索引 schema 字段"):
        store.ensure_collection()


def test_new_collection_uses_hnsw_cosine_and_records_index_metadata():
    class Schema:
        def __init__(self):
            self.fields = []

        def add_field(self, name, data_type, **kwargs):
            self.fields.append({"name": name, "data_type": data_type, **kwargs})

    class IndexParams:
        def __init__(self):
            self.rows = []

        def add_index(self, **kwargs):
            self.rows.append(kwargs)

    class NewMilvus(FakeMilvus):
        def __init__(self):
            super().__init__()
            self.created = None

        def has_collection(self, _collection):
            return False

        def create_schema(self, **_kwargs):
            self.schema = Schema()
            return self.schema

        def prepare_index_params(self):
            self.indexes = IndexParams()
            return self.indexes

        def create_collection(self, collection, *, schema, index_params):
            self.created = (collection, schema, index_params)

    client = NewMilvus()
    store = MilvusRAGStore(client=client)
    store.ensure_collection()
    collection, schema, indexes = client.created
    assert collection == store.collection
    assert {field["name"] for field in schema.fields} >= {
        "embedding_model", "embedding_revision", "index_version", "dense_vector", "sparse_vector"
    }
    dense = next(index for index in indexes.rows if index["field_name"] == "dense_vector")
    assert dense["index_type"] == "HNSW"
    assert dense["metric_type"] == "COSINE"
    assert dense["params"] == {"M": 16, "efConstruction": 200}
    sparse = next(index for index in indexes.rows if index["field_name"] == "sparse_vector")
    assert sparse["index_type"] == "SPARSE_INVERTED_INDEX"
    assert sparse["metric_type"] == "IP"
