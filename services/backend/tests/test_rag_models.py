import pytest

from app.integrations.rag_models import EmbeddingPair, RAGModelClient, RAGModelError


class Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def test_model_client_parses_dense_and_sparse_vectors(monkeypatch):
    def post(url, **kwargs):
        assert url.endswith("/embed")
        assert kwargs["json"]["texts"] == ["原文", "source"]
        return Response({"model": "BAAI/bge-m3", "revision": "a1b2c3",
                         "dense": [[0.1] * 1024, [0.2] * 1024],
                         "sparse": [{"23": 0.7}, {"31": 0.4}]})

    monkeypatch.setattr("app.integrations.rag_models.httpx.post", post)
    vectors = RAGModelClient("http://models").embed(["原文", "source"])
    assert len(vectors) == 2
    assert isinstance(vectors[0], EmbeddingPair)
    assert vectors[0].sparse == {23: 0.7}
    assert len(vectors[0].dense) == 1024
    assert vectors[0].model_name == "BAAI/bge-m3"
    assert vectors[0].model_revision == "a1b2c3"


def test_model_client_rejects_invalid_embedding_shape(monkeypatch):
    monkeypatch.setattr("app.integrations.rag_models.httpx.post",
                        lambda *_args, **_kwargs: Response({"dense": [[0.1]], "sparse": []}))
    with pytest.raises(RAGModelError, match="数量不匹配"):
        RAGModelClient("http://models").embed(["query"])


def test_model_client_rejects_wrong_dimension_and_non_finite_dense_values(monkeypatch):
    monkeypatch.setattr("app.integrations.rag_models.httpx.post",
                        lambda *_args, **_kwargs: Response({"dense": [[0.1]], "sparse": [{}]}))
    with pytest.raises(RAGModelError, match="维数应为 1024"):
        RAGModelClient("http://models").embed(["query"])

    monkeypatch.setattr("app.integrations.rag_models.httpx.post",
                        lambda *_args, **_kwargs: Response({"dense": [[float("nan")] + [0.1] * 1023],
                                                            "sparse": [{}]}))
    with pytest.raises(RAGModelError, match="非有限值"):
        RAGModelClient("http://models").embed(["query"])


def test_model_client_rejects_invalid_sparse_weights(monkeypatch):
    monkeypatch.setattr("app.integrations.rag_models.httpx.post",
                        lambda *_args, **_kwargs: Response({"dense": [[0.1] * 1024],
                                                            "sparse": [{"23": float("inf")}]}))
    with pytest.raises(RAGModelError, match="非法稀疏向量项"):
        RAGModelClient("http://models").embed(["query"])


def test_model_client_preserves_reranker_candidate_order(monkeypatch):
    def post(url, **kwargs):
        assert url.endswith("/rerank")
        return Response({"scores": [{"index": 1, "score": 0.9}, {"index": 0, "score": 0.2}]})

    monkeypatch.setattr("app.integrations.rag_models.httpx.post", post)
    assert RAGModelClient("http://models").rerank("query", ["a", "b"]) == [0.2, 0.9]
