"""HTTP client for the local BGE-M3 and cross-encoder reranker service."""

from dataclasses import dataclass
import math

import httpx

from ..config import settings


class RAGModelError(RuntimeError):
    pass


@dataclass(frozen=True)
class EmbeddingPair:
    dense: list[float]
    sparse: dict[int, float]
    model_name: str = ""
    model_revision: str = "unresolved"


class RAGModelClient:
    DENSE_DIMENSION = 1024

    def __init__(self, base_url: str | None = None, timeout: float | None = None):
        self.base_url = (base_url or settings.rag_model_url).rstrip("/")
        self.timeout = timeout or settings.rag_model_timeout

    def embed(self, texts: list[str]) -> list[EmbeddingPair]:
        if not texts or any(not text.strip() for text in texts):
            raise RAGModelError("向量化文本不能为空")
        try:
            response = httpx.post(f"{self.base_url}/embed", json={"texts": texts}, timeout=self.timeout)
            response.raise_for_status()
            payload = response.json()
            dense, sparse = payload["dense"], payload["sparse"]
            if len(dense) != len(texts) or len(sparse) != len(texts):
                raise RAGModelError("BGE-M3 返回的稠密/稀疏向量数量不匹配")
            model_name = str(payload.get("model", "")).strip()
            model_revision = str(payload.get("revision", "unresolved")).strip() or "unresolved"
            result = []
            for dense_vector, sparse_vector in zip(dense, sparse):
                if not isinstance(dense_vector, list) or not dense_vector:
                    raise RAGModelError("BGE-M3 返回空稠密向量")
                converted_dense = [float(value) for value in dense_vector]
                if len(converted_dense) != self.DENSE_DIMENSION:
                    raise RAGModelError(
                        f"BGE-M3 稠密向量维数应为 {self.DENSE_DIMENSION}，实际为 {len(converted_dense)}"
                    )
                if not all(math.isfinite(value) for value in converted_dense) or not any(converted_dense):
                    raise RAGModelError("BGE-M3 返回非有限值或全零稠密向量")
                if not isinstance(sparse_vector, dict):
                    raise RAGModelError("BGE-M3 返回的稀疏向量格式无效")
                converted_sparse = {int(token): float(weight)
                                    for token, weight in sparse_vector.items()}
                if any(token < 0 or not math.isfinite(weight) or weight < 0
                       for token, weight in converted_sparse.items()):
                    raise RAGModelError("BGE-M3 返回非法稀疏向量项")
                result.append(EmbeddingPair(
                    dense=converted_dense,
                    sparse=converted_sparse,
                    model_name=model_name,
                    model_revision=model_revision,
                ))
            dimensions = {len(item.dense) for item in result}
            if len(dimensions) != 1:
                raise RAGModelError("BGE-M3 稠密向量维数不一致")
            return result
        except RAGModelError:
            raise
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise RAGModelError("本地 BGE-M3 向量服务不可用或返回格式无效") from exc

    def rerank(self, query: str, documents: list[str]) -> list[float]:
        if not query.strip() or not documents or any(not text.strip() for text in documents):
            raise RAGModelError("reranker 查询和候选内容不能为空")
        try:
            response = httpx.post(f"{self.base_url}/rerank",
                                  json={"query": query, "documents": documents}, timeout=self.timeout)
            response.raise_for_status()
            rows = response.json()["scores"]
            if len(rows) != len(documents):
                raise RAGModelError("reranker 返回的候选数量不匹配")
            scores = [0.0] * len(documents)
            for row in rows:
                index = int(row["index"])
                if not 0 <= index < len(scores):
                    raise RAGModelError("reranker 返回了越界候选索引")
                scores[index] = float(row["score"])
            return scores
        except RAGModelError:
            raise
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise RAGModelError("本地 reranker 服务不可用或返回格式无效") from exc
