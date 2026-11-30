"""Milvus adapter for the two-level RAG index."""

import json
import math
from typing import Iterable

from ..config import settings


class MilvusRAGStore:
    DENSE_DIMENSION = 1024  # BGE-M3 dense vectors
    INDEX_VERSION = "rag-parent-child-v2"
    DENSE_HNSW_EF = 64

    def __init__(self, client=None, collection: str | None = None):
        self.collection = collection or settings.milvus_collection
        if client is None:
            from pymilvus import MilvusClient

            options = {"uri": settings.milvus_uri}
            if settings.milvus_token:
                options["token"] = settings.milvus_token
            client = MilvusClient(**options)
        self.client = client

    def ensure_collection(self) -> None:
        if self.client.has_collection(self.collection):
            self._validate_existing_collection()
            self.client.load_collection(self.collection)
            return
        from pymilvus import DataType

        schema = self.client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=64)
        for field, max_length in (
            ("organization_id", 64), ("document_id", 64), ("parent_id", 64),
            ("level", 16), ("content_type", 16), ("content", 60000),
            ("title", 512), ("language", 32), ("domain", 128),
            ("product", 128), ("model_year", 64), ("version", 128),
            ("system", 128), ("chapter_path", 2048), ("object_refs", 4096),
            ("embedding_model", 128), ("embedding_revision", 64), ("index_version", 64),
        ):
            schema.add_field(field, DataType.VARCHAR, max_length=max_length)
        schema.add_field("page_start", DataType.INT64)
        schema.add_field("page_end", DataType.INT64)
        schema.add_field("dense_vector", DataType.FLOAT_VECTOR, dim=self.DENSE_DIMENSION)
        schema.add_field("sparse_vector", DataType.SPARSE_FLOAT_VECTOR)

        indexes = self.client.prepare_index_params()
        indexes.add_index(field_name="dense_vector", index_type="HNSW", metric_type="COSINE",
                          params={"M": 16, "efConstruction": 200})
        indexes.add_index(field_name="sparse_vector", index_type="SPARSE_INVERTED_INDEX", metric_type="IP",
                          params={"drop_ratio_build": 0.2})
        self.client.create_collection(self.collection, schema=schema, index_params=indexes)
        self.client.load_collection(self.collection)

    def _validate_existing_collection(self) -> None:
        """Fail closed when an existing collection cannot store this index contract."""
        describe = getattr(self.client, "describe_collection", None)
        if not callable(describe):
            return  # Lightweight test doubles may only model collection availability.
        description = describe(self.collection)
        fields = {field.get("name"): field for field in description.get("fields", [])}
        required = {
            "id", "organization_id", "document_id", "parent_id", "level", "content_type",
            "content", "title", "language", "domain", "product", "model_year", "version",
            "system", "chapter_path", "object_refs", "page_start", "page_end", "dense_vector",
            "sparse_vector", "embedding_model", "embedding_revision", "index_version",
        }
        missing = sorted(required - fields.keys())
        if missing:
            raise RuntimeError(
                f"Milvus 集合 {self.collection} 缺少当前索引 schema 字段：{', '.join(missing)}；"
                "请使用新的集合名重建索引，避免混写不同 schema"
            )
        vector = fields["dense_vector"]
        params = vector.get("params") or vector.get("type_params") or {}
        try:
            dimension = int(params.get("dim", 0))
        except (TypeError, ValueError):
            dimension = 0
        if dimension != self.DENSE_DIMENSION:
            raise RuntimeError(
                f"Milvus 集合 {self.collection} 稠密向量维数为 {dimension}，"
                f"当前模型要求 {self.DENSE_DIMENSION}；请使用新集合重建索引"
            )

        list_indexes = getattr(self.client, "list_indexes", None)
        describe_index = getattr(self.client, "describe_index", None)
        if callable(list_indexes) and callable(describe_index):
            index_by_field = {}
            for index_name in list_indexes(collection_name=self.collection):
                index = describe_index(collection_name=self.collection, index_name=index_name)
                field_name = index.get("field_name") if isinstance(index, dict) else None
                if field_name:
                    index_by_field[field_name] = index
            missing_indexes = {"dense_vector", "sparse_vector"} - index_by_field.keys()
            if missing_indexes:
                raise RuntimeError(
                    f"Milvus 集合 {self.collection} 缺少向量索引：{', '.join(sorted(missing_indexes))}"
                )
            dense_index = index_by_field["dense_vector"]
            if (str(dense_index.get("index_type", "")).upper() != "HNSW"
                    or str(dense_index.get("metric_type", "")).upper() != "COSINE"):
                raise RuntimeError(
                    f"Milvus 集合 {self.collection} 的稠密索引必须为 HNSW + COSINE"
                )
            sparse_index = index_by_field["sparse_vector"]
            if (str(sparse_index.get("index_type", "")).upper() != "SPARSE_INVERTED_INDEX"
                    or str(sparse_index.get("metric_type", "")).upper() != "IP"):
                raise RuntimeError(
                    f"Milvus 集合 {self.collection} 的稀疏索引必须为 SPARSE_INVERTED_INDEX + IP"
                )

    @staticmethod
    def _quote(value: str) -> str:
        return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'

    def _filter(self, organization_id: str, *, level: str = "child", domain: str = "",
                metadata: dict | None = None) -> str:
        clauses = [f"organization_id == {self._quote(organization_id)}",
                   f"level == {self._quote(level)}"]
        if domain and domain != "通用":
            clauses.append(f"(domain == {self._quote(domain)} or domain == {self._quote('通用')})")
        for key in ("language", "product", "model_year", "version", "system"):
            value = (metadata or {}).get(key)
            if value:
                clauses.append(f"{key} == {self._quote(value)}")
        document_ids = (metadata or {}).get("document_ids")
        if document_ids is not None:
            clauses.append("document_id in [" + ", ".join(self._quote(value) for value in document_ids) + "]")
        return " and ".join(clauses)

    def delete_document(self, organization_id: str, document_id: str) -> None:
        self.client.delete(self.collection, filter=(
            f"organization_id == {self._quote(organization_id)} and "
            f"document_id == {self._quote(document_id)}"))

    def insert(self, records: Iterable[dict], batch_size: int = 256, progress=None) -> int:
        self.ensure_collection()
        total_records = len(records) if hasattr(records, "__len__") else None
        batch, count = [], 0
        for record in records:
            if not record.get("content", "").strip():
                continue
            dense = record["dense_vector"]
            if len(dense) != self.DENSE_DIMENSION:
                raise ValueError(f"BGE-M3 向量维数应为 {self.DENSE_DIMENSION}，实际为 {len(dense)}")
            if not all(math.isfinite(float(value)) for value in dense) or not any(dense):
                raise ValueError("BGE-M3 稠密向量含非有限值或全零向量")
            sparse = record.get("sparse_vector")
            if not isinstance(sparse, dict) or any(
                    int(token) < 0 or not math.isfinite(float(weight)) or float(weight) < 0
                    for token, weight in sparse.items()):
                raise ValueError("BGE-M3 稀疏向量格式或权重无效")
            batch.append({
                "id": record["id"],
                "organization_id": record["organization_id"],
                "document_id": record["document_id"],
                "parent_id": record.get("parent_id", ""),
                "level": record["level"],
                "content_type": record["content_type"],
                "content": record["content"],
                "title": record.get("title", ""),
                "language": record.get("language", ""),
                "domain": record.get("domain", "通用"),
                "product": record.get("product", ""),
                "model_year": record.get("model_year", ""),
                "version": record.get("version", ""),
                "system": record.get("system", ""),
                "embedding_model": record.get("embedding_model", "unresolved"),
                "embedding_revision": record.get("embedding_revision", "unresolved"),
                "index_version": record.get("index_version", self.INDEX_VERSION),
                "chapter_path": json.dumps(record.get("chapter_path", []), ensure_ascii=False),
                "object_refs": json.dumps(record.get("object_refs", []), ensure_ascii=False),
                "page_start": min(record.get("pages") or [0]),
                "page_end": max(record.get("pages") or [0]),
                "dense_vector": dense,
                "sparse_vector": sparse,
            })
            if len(batch) >= batch_size:
                response = self.client.insert(self.collection, batch)
                inserted = response.get("insert_count", len(batch)) if isinstance(response, dict) else len(batch)
                if inserted != len(batch):
                    raise RuntimeError(f"Milvus 子批次写入数量不一致：计划 {len(batch)} 条，返回 {inserted} 条")
                count += inserted
                batch = []
                if progress:
                    progress(count, total_records)
        if batch:
            response = self.client.insert(self.collection, batch)
            inserted = response.get("insert_count", len(batch)) if isinstance(response, dict) else len(batch)
            if inserted != len(batch):
                raise RuntimeError(f"Milvus 子批次写入数量不一致：计划 {len(batch)} 条，返回 {inserted} 条")
            count += inserted
            if progress:
                progress(count, total_records)
        return count

    def search(self, organization_id: str, dense: list[float], sparse: dict[int, float], *,
               dense_limit: int, sparse_limit: int, domain: str = "", metadata: dict | None = None) -> tuple[list, list]:
        self.ensure_collection()
        expression = self._filter(organization_id, domain=domain, metadata=metadata)
        output_fields = ["document_id", "parent_id", "level", "content_type", "content", "title",
                         "language", "domain", "product", "model_year", "version", "system",
                         "chapter_path", "object_refs", "page_start", "page_end", "embedding_model",
                         "embedding_revision", "index_version"]
        dense_rows = self.client.search(
            collection_name=self.collection, data=[dense], anns_field="dense_vector", limit=dense_limit,
            filter=expression, output_fields=output_fields,
            search_params={"metric_type": "COSINE",
                           "params": {"ef": max(dense_limit, self.DENSE_HNSW_EF)}},
        )[0]
        sparse_rows = self.client.search(
            collection_name=self.collection, data=[sparse], anns_field="sparse_vector", limit=sparse_limit,
            filter=expression, output_fields=output_fields,
            search_params={"metric_type": "IP", "params": {}},
        )[0]
        return dense_rows, sparse_rows

    def get(self, identifier: str) -> dict | None:
        rows = self.client.get(self.collection, ids=[identifier], output_fields=[
            "document_id", "parent_id", "level", "content_type", "content", "title",
            "language", "domain", "product", "model_year", "version", "system",
            "chapter_path", "object_refs", "page_start", "page_end", "embedding_model",
            "embedding_revision", "index_version",
        ])
        return rows[0] if rows else None
