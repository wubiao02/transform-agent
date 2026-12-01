from app.integrations.rag_models import EmbeddingPair
from app.modules import rag_retrieval
from app.modules.rag_retrieval import search_rag, weighted_score_fusion


def hit(identifier, content, parent_id="parent"):
    return {"id": identifier, "distance": 0.8,
            "entity": {"document_id": "doc", "parent_id": parent_id, "level": "child",
                       "content_type": "text", "content": content, "title": "Manual",
                       "chapter_path": '["Brakes"]', "object_refs": "[]",
                       "page_start": 4, "page_end": 4}}


def test_weighted_fusion_normalizes_route_scores_and_uses_4_to_6_weights():
    dense = [{**hit("a", "dense-best"), "distance": 0.9},
             {**hit("b", "shared"), "distance": 0.8}]
    sparse = [{**hit("b", "shared"), "distance": 12.0},
              {**hit("c", "sparse-low"), "distance": 5.0}]
    fused = weighted_score_fusion([dense, sparse], limit=3)
    assert [row["id"] for row in fused] == ["b", "a", "c"]
    assert fused[0]["coarse_score"] == 0.6
    assert fused[0]["route_scores"] == {"dense": 0.8, "sparse": 12.0}
    assert fused[0]["route_normalized_scores"] == {"dense": 0.0, "sparse": 1.0}
    assert fused[0]["coarse_weights"] == {"dense": 0.4, "sparse": 0.6}


def test_cross_query_merge_deduplicates_by_chunk_and_keeps_both_ranks():
    primary = [{"id": "shared", "content": "source content", "coarse_score": 0.7}]
    expanded = [{"id": "shared", "content": "target content", "coarse_score": 0.9},
                {"id": "target-only", "content": "target-only content", "coarse_score": 0.8}]

    merged = rag_retrieval._merge_query_candidates(primary, expanded)

    assert [row["id"] for row in merged] == ["shared", "target-only"]
    assert merged[0]["query_ranks"] == {"source": 1, "target": 1}
    assert merged[0]["content"] == "target content"
    assert merged[0]["query_merge_score"] == 2 / 61


def test_search_rag_reranks_fused_candidates_and_returns_top_one(monkeypatch):
    class Models:
        def embed(self, texts):
            assert texts == ["brake fluid"]
            return [EmbeddingPair([0.1] * 1024, {10: 0.5})]

        def rerank(self, query, documents):
            assert query == "brake fluid"
            assert documents[0].startswith("Document: Manual\nChapter: Brakes\n")
            return [0.2, 0.9]

    class Store:
        def search(self, organization_id, dense, sparse, **kwargs):
            assert organization_id == "org"
            assert kwargs["metadata"] == {"product": "X"}
            return [hit("a", "Brake system overview"), hit("b", "Specified fluid must be used")], []

        def get(self, identifier):
            assert identifier == "parent"
            return {"content": "Use the specified brake fluid only."}

    monkeypatch.setattr(rag_retrieval.settings, "rag_dense_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_sparse_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_fusion_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_rerank_top_k", 3)
    monkeypatch.setattr(rag_retrieval.settings, "rag_min_reranker_score", 0.85)
    metrics = []
    result = search_rag("brake fluid", "org", metadata={"product": "X"},
                        model_client=Models(), store=Store(), on_metrics=metrics.append)
    assert len(result) == 1
    assert result[0]["content"] == "Specified fluid must be used"
    assert result[0]["parent_context"] == "Use the specified brake fluid only."
    assert result[0]["chapter_path"] == ["Brakes"]
    assert result[0]["scores"]["reranker"] == 0.9
    assert result[0]["scores"]["coarse_weights"] == {"dense": 0.4, "sparse": 0.6}
    assert metrics[0]["threshold_passed"] is True
    assert len(metrics[0]["ranking_audit"]) == 2
    assert metrics[0]["ranking_audit"][0]["chapter_path"] == ["Brakes"]
    assert len(metrics) == 1
    metric = metrics[0]
    assert metric["reranker_candidates"] == 2
    assert metric["parent_lookup"] is True
    for stage in ("query_embedding", "milvus_search", "coarse_fusion", "reranker", "parent_lookup"):
        assert stage in metric["timings"]


def test_rerank_inputs_are_capped_before_cross_encoder(monkeypatch):
    candidates = [hit("a", "制动系统" * 400), hit("b", "警告灯" * 400)]
    seen = {}

    class Models:
        def embed(self, _texts):
            return [EmbeddingPair([0.1] * 1024, {10: 0.5})]

        def rerank(self, query, documents):
            seen["query"] = query
            seen["documents"] = documents
            return [0.9, 0.1]

    class Store:
        def search(self, *_args, **_kwargs):
            return candidates, []

        def get(self, _identifier):
            return {"content": "parent"}

    monkeypatch.setattr(rag_retrieval.settings, "rag_dense_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_sparse_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_fusion_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_rerank_top_k", 2)
    monkeypatch.setattr(rag_retrieval.settings, "rag_rerank_query_chars", 40)
    monkeypatch.setattr(rag_retrieval.settings, "rag_rerank_doc_chars", 60)
    monkeypatch.setattr(rag_retrieval.settings, "rag_min_reranker_score", 0.85)

    query = "制动系统警告灯 " * 100
    search_rag(query, "org", model_client=Models(), store=Store())

    assert seen["query"] == query[:40]
    assert [len(document) for document in seen["documents"]] == [60, 60]


def test_reranks_fourth_coarse_candidate_for_precise_page_match(monkeypatch):
    candidates = [hit("candidate-1", "General seatbelt warning"),
                  hit("candidate-2", "Airbag seatbelt reminder"),
                  hit("candidate-3", "Seatbelt adjustment instructions"),
                  hit("candidate-4", "All occupants must wear seatbelts while driving")]
    for candidate, page in zip(candidates, (49, 91, 47, 50)):
        candidate["entity"]["page_start"] = page
        candidate["entity"]["page_end"] = page

    class Models:
        def embed(self, _texts):
            return [EmbeddingPair([0.1] * 1024, {10: 0.5})]

        def rerank(self, query, documents):
            assert query == "seatbelt control"
            assert len(documents) == 4
            return [0.996, 0.963, 0.552, 0.998]

    class Store:
        def search(self, *_args, **_kwargs):
            return candidates, []

        def get(self, identifier):
            assert identifier == "parent"
            return {"content": "Complete seatbelt instructions"}

    monkeypatch.setattr(rag_retrieval.settings, "rag_dense_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_sparse_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_fusion_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_rerank_top_k", 4)
    monkeypatch.setattr(rag_retrieval.settings, "rag_min_reranker_score", 0.85)
    metrics = []

    result = search_rag("seatbelt control", "org", model_client=Models(), store=Store(),
                        on_metrics=metrics.append)

    assert result[0]["chunk_id"] == "candidate-4"
    assert result[0]["pages"] == [50]
    assert result[0]["scores"]["reranker"] == 0.998
    assert metrics[0]["reranker_candidates"] == 4
    assert metrics[0]["reranker_candidate_limit"] == 4
    assert metrics[0]["reranker_threshold"] == 0.85
    assert metrics[0]["threshold_passed"] is True


def test_search_rag_rejects_best_reranker_score_below_threshold(monkeypatch):
    class Models:
        def embed(self, texts):
            return [EmbeddingPair([0.1] * 1024, {10: 0.5})]

        def rerank(self, query, documents):
            assert len(documents) <= 3
            return [0.849]

    class Store:
        def search(self, *_args, **_kwargs):
            return [hit("a", "Weak candidate")], []

        def get(self, _identifier):
            raise AssertionError("below-threshold candidate must not load parent")

    monkeypatch.setattr(rag_retrieval.settings, "rag_fusion_top_k", 30)
    monkeypatch.setattr(rag_retrieval.settings, "rag_rerank_top_k", 3)
    monkeypatch.setattr(rag_retrieval.settings, "rag_min_reranker_score", 0.85)
    metrics = []
    result = search_rag("query", "org", model_client=Models(), store=Store(), on_metrics=metrics.append)
    assert result == []
    assert metrics[0]["threshold_passed"] is False
    assert metrics[0]["reranker_best_score"] == 0.849
    assert metrics[0]["reranker_threshold"] == 0.85
    assert metrics[0]["ranking_audit"][0]["chunk_id"] == "a"


def test_cross_language_expansion_merges_candidates_and_keeps_threshold(monkeypatch):
    calls = {"embed": [], "rerank": [], "expand": 0}

    class Models:
        def embed(self, texts):
            calls["embed"].extend(texts)
            value = 1.0 if texts[0] == "中文动力电池查询" else 2.0
            return [EmbeddingPair([value], {})]

        def rerank(self, query, documents):
            calls["rerank"].append((query, list(documents)))
            if query == "中文动力电池查询":
                return [0.849]
            return [0.94 if "bateria de tração" in document else 0.12
                    for document in documents]

    class Store:
        def search(self, _organization_id, dense, _sparse, **_kwargs):
            if dense[0] == 1.0:
                return [hit("source-candidate", "Candidate from source-language route")], []
            return [hit("target-candidate", "bateria de tração abaixo de 5%")], []

        def get(self, identifier):
            assert identifier == "parent"
            return {"content": "Target-language parent context"}

    def expand(query):
        calls["expand"] += 1
        assert query == "中文动力电池查询"
        return "bateria de tração abaixo de 5%"

    monkeypatch.setattr(rag_retrieval.settings, "rag_dense_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_sparse_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_fusion_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_rerank_top_k", 3)
    monkeypatch.setattr(rag_retrieval.settings, "rag_min_reranker_score", 0.85)
    metrics = []

    result = search_rag("中文动力电池查询", "org", model_client=Models(), store=Store(),
                        query_expander=expand, on_metrics=metrics.append)

    assert calls["embed"] == ["中文动力电池查询", "bateria de tração abaixo de 5%"]
    assert calls["expand"] == 1
    assert len(calls["rerank"]) == 1
    assert calls["rerank"][0][0] == ("中文动力电池查询\nTarget-language query: "
                                                 "bateria de tração abaixo de 5%")
    assert any("Candidate from source-language route" in doc for doc in calls["rerank"][0][1])
    assert any("bateria de tração abaixo de 5%" in doc for doc in calls["rerank"][0][1])
    assert result[0]["chunk_id"] == "target-candidate"
    assert result[0]["scores"]["reranker"] == 0.94
    assert metrics[0]["reranker_threshold"] == 0.85
    assert metrics[0]["threshold_passed"] is True
    assert metrics[0]["query_expansion"] == {
        "attempted": True, "used": True, "translation_ms": metrics[0]["query_expansion"]["translation_ms"],
        "query_chars": len("bateria de tração abaixo de 5%"),
        "source_candidates": 1, "expanded_candidates": 1, "merged_candidates": 2,
        "reranker_query_mode": "source_plus_target",
    }
    assert metrics[0]["reranker_candidate_limit"] == 10
    assert metrics[0]["reranker_query_mode"] == "source_plus_target"
    assert metrics[0]["ranking_audit"][0]["query_ranks"] == {"target": 1}


def test_cross_language_expansion_falls_back_to_target_only_below_fixed_threshold(monkeypatch):
    source_query = "仪表盘安全带警告表示什么"
    target_query = "O que indica a luz de aviso do cinto de segurança no painel?"
    calls = []

    class Models:
        def embed(self, texts):
            return [EmbeddingPair([1.0 if text == source_query else 2.0], {}) for text in texts]

        def rerank(self, query, documents):
            calls.append(query)
            score = 0.755 if "Target-language query:" in query else 0.946
            return [score for _ in documents]

    class Store:
        def search(self, _organization_id, dense, _sparse, **_kwargs):
            return [hit("warning", "Luz de aviso do cinto de segurança")], []

        def get(self, identifier):
            assert identifier == "parent"
            return {"content": "Parent"}

    monkeypatch.setattr(rag_retrieval.settings, "rag_fusion_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_expansion_rerank_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_min_reranker_score", 0.85)
    metrics = []
    result = search_rag(source_query, "org", model_client=Models(), store=Store(),
                        query_expander=lambda _query: target_query, on_metrics=metrics.append)

    assert calls == [f"{source_query}\nTarget-language query: {target_query}", target_query]
    assert result[0]["chunk_id"] == "warning"
    assert result[0]["scores"]["reranker"] == 0.946
    assert metrics[0]["reranker_threshold"] == 0.85
    assert metrics[0]["threshold_passed"] is True
    assert metrics[0]["reranker_query_mode"] == "source_plus_target_then_target_only"
    assert metrics[0]["reranker_fallback"] == {
        "source_plus_target_best_score": 0.755,
        "target_only_best_score": 0.946,
        "eligible_score_floor": 0.25,
        "used": True,
    }
    assert metrics[0]["ranking_audit"][0]["reranker_score_source_plus_target"] == 0.755
    assert metrics[0]["ranking_audit"][0]["reranker_score_target_only"] == 0.946


def test_cross_language_expansion_does_not_return_negative_below_fixed_threshold(monkeypatch):
    calls = []

    class Models:
        def embed(self, texts):
            return [EmbeddingPair([1.0 if texts[0] == "中文语义负例" else 2.0], {})]

        def rerank(self, query, _documents):
            calls.append(query)
            return [0.849 if "Target-language query:" in query else 0.2]

    class Store:
        def search(self, *_args, **_kwargs):
            return [hit("irrelevant", "Unrelated fuse description")], []

        def get(self, _identifier):
            raise AssertionError("rejected candidate must not load parent")

    monkeypatch.setattr(rag_retrieval.settings, "rag_fusion_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_rerank_top_k", 3)
    monkeypatch.setattr(rag_retrieval.settings, "rag_min_reranker_score", 0.85)
    metrics = []

    result = search_rag("中文语义负例", "org", model_client=Models(), store=Store(),
                        query_expander=lambda _query: "feijoada query", on_metrics=metrics.append)

    assert result == []
    assert metrics[0]["reranker_best_score"] == 0.849
    assert metrics[0]["reranker_fallback"]["source_plus_target_best_score"] == 0.849
    assert metrics[0]["reranker_fallback"]["target_only_best_score"] == 0.2
    assert metrics[0]["reranker_fallback"]["eligible_score_floor"] == 0.25
    assert metrics[0]["reranker_threshold"] == 0.85
    assert metrics[0]["threshold_passed"] is False
    assert metrics[0]["query_expansion"]["used"] is True
    assert len(calls) == 2
    assert metrics[0]["reranker_query_mode"] == "source_plus_target_then_target_only"


def test_cross_language_expansion_skips_target_fallback_for_noise_scores(monkeypatch):
    calls = []

    class Models:
        def embed(self, texts):
            return [EmbeddingPair([1.0 if texts[0] == "无关问题" else 2.0], {})]

        def rerank(self, query, _documents):
            calls.append(query)
            return [0.01]

    class Store:
        def search(self, *_args, **_kwargs):
            return [hit("noise", "Unrelated manual fragment")], []

        def get(self, _identifier):
            raise AssertionError("below-threshold noise must not load parent")

    monkeypatch.setattr(rag_retrieval.settings, "rag_fusion_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_expansion_rerank_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_min_reranker_score", 0.85)
    metrics = []
    result = search_rag("无关问题", "org", model_client=Models(), store=Store(),
                        query_expander=lambda _query: "pergunta sem relação", on_metrics=metrics.append)

    assert result == []
    assert len(calls) == 1
    assert metrics[0]["reranker_threshold"] == 0.85
    assert metrics[0]["reranker_best_score"] == 0.01
    assert metrics[0]["threshold_passed"] is False
    assert metrics[0]["reranker_fallback"] == {
        "source_plus_target_best_score": 0.01,
        "eligible_score_floor": 0.25,
        "used": False,
        "reason": "source_plus_target_score_below_fallback_floor",
    }


def test_cross_language_expansion_runs_before_reranking_even_for_valid_source_candidates(monkeypatch):
    calls = {"embed": [], "rerank": [], "expand": []}
    source_query = "跨语言源查询"
    target_query = "consulta no idioma do manual"

    class Models:
        def embed(self, texts):
            calls["embed"].extend(texts)
            return [EmbeddingPair([1.0 if text == source_query else 2.0], {}) for text in texts]

        def rerank(self, query, documents):
            calls["rerank"].append((query, list(documents)))
            assert query == f"{source_query}\nTarget-language query: {target_query}"
            return [0.91 if "target" in document else 0.2 for document in documents]

    class Store:
        def search(self, _organization_id, dense, _sparse, **_kwargs):
            if dense[0] == 1.0:
                return [hit("source", "source-only passage")], []
            return [hit("target", "target passage")], []

        def get(self, identifier):
            assert identifier == "parent"
            return {"content": "Parent"}

    monkeypatch.setattr(rag_retrieval.settings, "rag_rerank_top_k", 3)
    monkeypatch.setattr(rag_retrieval.settings, "rag_expansion_rerank_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_min_reranker_score", 0.85)
    metrics = []

    result = search_rag(source_query, "org", model_client=Models(), store=Store(),
                        query_expander=lambda query: calls["expand"].append(query) or target_query,
                        on_metrics=metrics.append)

    assert result[0]["chunk_id"] == "target"
    assert calls["expand"] == [source_query]
    assert calls["embed"] == [source_query, target_query]
    assert len(calls["rerank"]) == 1
    assert any("source-only passage" in doc for doc in calls["rerank"][0][1])
    assert any("target passage" in doc for doc in calls["rerank"][0][1])
    assert metrics[0]["reranker_candidates"] == 2
    assert metrics[0]["reranker_candidate_limit"] == 10
    assert metrics[0]["reranker_query_mode"] == "source_plus_target"
    assert metrics[0]["reranker_threshold"] == 0.85
    assert metrics[0]["query_expansion"]["used"] is True


def test_expansion_candidate_limit_includes_a_relevant_candidate_after_top_three(monkeypatch):
    candidates = [hit(f"candidate-{i}", f"passage {i}") for i in range(1, 11)]

    class Models:
        def embed(self, texts):
            return [EmbeddingPair([1.0 if texts[0] == "source" else 2.0], {})]

        def rerank(self, _query, documents):
            assert len(documents) == 10
            return [0.96 if "passage 10" in document else 0.1 for document in documents]

    class Store:
        def search(self, _organization_id, dense, _sparse, **_kwargs):
            return (candidates[:3] if dense[0] == 1.0 else candidates[3:]), []

        def get(self, identifier):
            assert identifier == "parent"
            return {"content": "Parent"}

    monkeypatch.setattr(rag_retrieval.settings, "rag_fusion_top_k", 20)
    monkeypatch.setattr(rag_retrieval.settings, "rag_expansion_rerank_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_min_reranker_score", 0.85)
    metrics = []
    result = search_rag("source", "org", model_client=Models(), store=Store(),
                        query_expander=lambda _query: "target query", on_metrics=metrics.append)

    assert result[0]["chunk_id"] == "candidate-10"
    assert metrics[0]["reranker_candidates"] == 10
    assert metrics[0]["threshold_passed"] is True


def test_query_expansion_failure_falls_back_to_source_and_keeps_fixed_threshold(monkeypatch):
    class Models:
        def embed(self, _texts):
            return [EmbeddingPair([1.0], {})]

        def rerank(self, query, _documents):
            assert query == "supported source query"
            return [0.9]

    class Store:
        def search(self, *_args, **_kwargs):
            return [hit("source-supported", "Relevant source-route evidence")], []

        def get(self, identifier):
            assert identifier == "parent"
            return {"content": "Parent"}

    monkeypatch.setattr(rag_retrieval.settings, "rag_rerank_top_k", 3)
    monkeypatch.setattr(rag_retrieval.settings, "rag_min_reranker_score", 0.85)
    metrics = []
    result = search_rag("supported source query", "org", model_client=Models(), store=Store(),
                        query_expander=lambda _query: None, on_metrics=metrics.append)

    assert result[0]["chunk_id"] == "source-supported"
    assert metrics[0]["reranker_threshold"] == 0.85
    assert metrics[0]["threshold_passed"] is True
    assert metrics[0]["query_expansion"]["fallback_to_source_query"] is True


def test_invalid_reranker_candidate_limit_fails_closed(monkeypatch):
    import pytest

    class Models:
        def embed(self, _texts):
            return [EmbeddingPair([1.0], {})]

    class Store:
        def search(self, *_args, **_kwargs):
            return [hit("candidate", "Relevant content")], []

    monkeypatch.setattr(rag_retrieval.settings, "rag_rerank_top_k", 0)
    with pytest.raises(rag_retrieval.RAGUnavailableError, match="positive integer"):
        search_rag("query", "org", model_client=Models(), store=Store())


def test_query_expansion_empty_or_failed_result_stays_rejected_and_is_audited(monkeypatch):
    class Models:
        def embed(self, _texts):
            return [EmbeddingPair([1.0], {})]

        def rerank(self, _query, _documents):
            return [0.849]

    class Store:
        def search(self, *_args, **_kwargs):
            return [hit("weak", "Weak candidate")], []

        def get(self, _identifier):
            raise AssertionError("below-threshold candidate must not load parent")

    monkeypatch.setattr(rag_retrieval.settings, "rag_fusion_top_k", 10)
    monkeypatch.setattr(rag_retrieval.settings, "rag_rerank_top_k", 3)
    monkeypatch.setattr(rag_retrieval.settings, "rag_min_reranker_score", 0.85)
    metrics = []

    result = search_rag("query", "org", model_client=Models(), store=Store(),
                        query_expander=lambda _query: None, on_metrics=metrics.append)

    assert result == []
    assert metrics[0]["threshold_passed"] is False
    assert metrics[0]["reranker_threshold"] == 0.85
    assert metrics[0]["query_expansion"]["attempted"] is True
    assert metrics[0]["query_expansion"]["used"] is False
    assert metrics[0]["query_expansion"]["fallback_to_source_query"] is True
    assert "query_translation" in metrics[0]["timings"]
