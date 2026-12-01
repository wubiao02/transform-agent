"""Weighted BGE-M3 coarse retrieval and thresholded candidate reranking."""

import time

from ..config import settings
from ..integrations.milvus_rag import MilvusRAGStore
from ..integrations.rag_models import RAGModelClient


class RAGUnavailableError(RuntimeError):
    pass


TARGET_ONLY_FALLBACK_MIN_SCORE = 0.25


def _chapter_path(candidate: dict) -> list[str]:
    value = candidate.get("chapter_path", [])
    if isinstance(value, str):
        try:
            import json
            value = json.loads(value)
        except ValueError:
            value = [value] if value else []
    if isinstance(value, (list, tuple)):
        return [str(part).strip() for part in value if str(part).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _reranker_document(candidate: dict) -> str:
    """Give the reranker source/chapter context so generic boilerplate is not scored alone."""
    context = []
    title = str(candidate.get("title", "")).strip()
    if title:
        context.append(f"Document: {title}")
    path = " > ".join(_chapter_path(candidate))
    if path:
        context.append(f"Chapter: {path}")
    content = str(candidate.get("content", ""))
    return "\n".join((*context, content)) if context else content


def weighted_score_fusion(routes: list[list[dict]], *, limit: int,
                          dense_weight: float = 0.4, sparse_weight: float = 0.6) -> list[dict]:
    """Fuse per-query normalized dense-COSINE and sparse-IP scores.

    Raw COSINE and inner-product values are on different scales, so each route
    is min-max normalized over its returned candidates before weighting. Raw
    route scores are retained for auditability; the fused score is only used
    to order candidates within this query, not as a cross-query confidence.
    """
    if limit <= 0 or dense_weight < 0 or sparse_weight < 0 or dense_weight + sparse_weight <= 0:
        return []
    weights_total = dense_weight + sparse_weight
    weights = {"dense": dense_weight / weights_total, "sparse": sparse_weight / weights_total}
    fused: dict[str, dict] = {}
    route_raw: dict[str, dict[str, float]] = {"dense": {}, "sparse": {}}
    for route_name, route in zip(("dense", "sparse"), routes):
        for hit in route:
            entity = dict(hit.get("entity") or {})
            identifier = str(hit.get("id", entity.get("id", "")))
            if not identifier:
                continue
            try:
                raw_score = float(hit["distance"])
            except (KeyError, TypeError, ValueError):
                continue
            row = fused.setdefault(identifier, {
                "id": identifier, **entity, "route_scores": {},
                "route_normalized_scores": {},
            })
            row["route_scores"][route_name] = raw_score
            route_raw[route_name][identifier] = raw_score

    for route_name, scores in route_raw.items():
        if not scores:
            continue
        min_score, max_score = min(scores.values()), max(scores.values())
        span = max_score - min_score
        for identifier, raw_score in scores.items():
            normalized = ((raw_score - min_score) / span) if span else 1.0
            fused[identifier]["route_normalized_scores"][route_name] = normalized

    for row in fused.values():
        normalized = row["route_normalized_scores"]
        row["coarse_score"] = sum(weights[name] * normalized.get(name, 0.0)
                                  for name in ("dense", "sparse"))
        row["coarse_weights"] = dict(weights)
    return sorted(fused.values(), key=lambda row: (-row["coarse_score"], row["id"]))[:limit]


def _coarse_candidates(query: str, organization_id: str, *, domain: str, metadata: dict | None,
                       model_client: RAGModelClient, store: MilvusRAGStore):
    if not query.strip():
        return [], {}, {"dense_hits": 0, "sparse_hits": 0, "coarse_hits": 0}
    timings = {}
    started = time.perf_counter()
    vector = model_client.embed([query])[0]
    timings["query_embedding"] = round((time.perf_counter() - started) * 1000)
    started = time.perf_counter()
    dense, sparse = store.search(
        organization_id, vector.dense, vector.sparse,
        dense_limit=settings.rag_dense_top_k,
        sparse_limit=settings.rag_sparse_top_k,
        domain=domain,
        metadata=metadata,
    )
    timings["milvus_search"] = round((time.perf_counter() - started) * 1000)
    timings["dense_hits"] = len(dense)
    timings["sparse_hits"] = len(sparse)
    started = time.perf_counter()
    fused = weighted_score_fusion([dense, sparse], limit=settings.rag_fusion_top_k,
                                   dense_weight=settings.rag_dense_weight,
                                   sparse_weight=settings.rag_sparse_weight)
    timings["coarse_fusion"] = round((time.perf_counter() - started) * 1000)
    return fused, timings, {"dense_hits": len(dense), "sparse_hits": len(sparse),
                            "coarse_hits": len(fused)}


def _merge_query_candidates(primary: list[dict], expanded: list[dict]) -> list[dict]:
    """Merge per-query rankings using RRF; raw scores across queries are incomparable."""
    merged = {}
    for query_name, candidates in (("source", primary), ("target", expanded)):
        for rank, candidate in enumerate(candidates, start=1):
            identifier = str(candidate.get("id", ""))
            if not identifier:
                continue
            row = merged.setdefault(identifier, {**candidate, "query_ranks": {}, "query_merge_score": 0.0})
            row["query_ranks"][query_name] = rank
            row["query_merge_score"] += 1 / (60 + rank)
            if query_name == "target":
                row.update(candidate)
    return sorted(merged.values(), key=lambda row: (
        -row["query_merge_score"], row["query_ranks"].get("target", float("inf")),
        row["query_ranks"].get("source", float("inf")), row["id"]))


def _bounded_rerank_text(text: str, limit: int) -> str:
    """Cap cross-encoder input so the 512-token window keeps document text."""
    return text[:limit] if limit > 0 else text


def _rerank_candidates(query: str, fused: list[dict], model_client: RAGModelClient,
                       store: MilvusRAGStore, timings: dict, route_metrics: dict,
                       *, query_expansion: dict | None = None, candidate_limit: int | None = None,
                       query_mode: str = "source"):
    limit = settings.rag_rerank_top_k if candidate_limit is None else candidate_limit
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise RAGUnavailableError("RAG reranker candidate limit must be a positive integer")
    if not fused:
        metrics = {"timings": timings, **route_metrics, "reranker_candidates": 0,
                   "reranker_candidate_limit": limit, "reranker_query_mode": query_mode,
                   "reranker_threshold": settings.rag_min_reranker_score,
                   "threshold_passed": False, "parent_lookup": False}
        if query_expansion:
            metrics["query_expansion"] = query_expansion
        return [], metrics
    started = time.perf_counter()
    candidates = fused[:limit]
    rerank_query = _bounded_rerank_text(query, settings.rag_rerank_query_chars)
    documents = [_bounded_rerank_text(_reranker_document(candidate), settings.rag_rerank_doc_chars)
                 for candidate in candidates]
    scores = model_client.rerank(rerank_query, documents)
    timings["reranker"] = round((time.perf_counter() - started) * 1000)
    started = time.perf_counter()
    ranked = sorted(zip(candidates, scores), key=lambda pair: float(pair[1]), reverse=True)
    best_index = max(range(len(scores)), key=scores.__getitem__)
    best_score = float(scores[best_index])
    ranking_audit = [{
        "chunk_id": candidate["id"],
        "document_id": candidate.get("document_id", ""),
        "title": candidate.get("title", ""),
        "chapter_path": _chapter_path(candidate),
        "pages": list(range(int(candidate.get("page_start", 0) or 0),
                             int(candidate.get("page_end", 0) or 0) + 1))
                 if int(candidate.get("page_start", 0) or 0) else [],
        "coarse_rank": next(i for i, row in enumerate(fused, start=1)
                             if row["id"] == candidate["id"]),
        "reranker_rank": next(i for i, (row, _) in enumerate(ranked, start=1)
                               if row["id"] == candidate["id"]),
        "coarse_score": candidate["coarse_score"],
        "dense_raw": candidate["route_scores"].get("dense"),
        "sparse_raw": candidate["route_scores"].get("sparse"),
        "dense_normalized": candidate["route_normalized_scores"].get("dense"),
        "sparse_normalized": candidate["route_normalized_scores"].get("sparse"),
        "reranker_score": float(score),
        **({"query_ranks": candidate["query_ranks"],
            "query_merge_score": candidate["query_merge_score"]}
           if "query_ranks" in candidate else {}),
    } for candidate, score in ranked]
    if best_score < settings.rag_min_reranker_score:
        metrics = {"timings": timings, **route_metrics, "reranker_candidates": len(candidates),
                   "reranker_candidate_limit": limit, "reranker_query_mode": query_mode,
                   "reranker_best_score": best_score,
                   "reranker_threshold": settings.rag_min_reranker_score,
                   "threshold_passed": False, "ranking_audit": ranking_audit,
                   "parent_lookup": False}
        if query_expansion:
            metrics["query_expansion"] = query_expansion
        return [], metrics
    best = candidates[best_index]
    parent = store.get(str(best.get("parent_id", ""))) if best.get("parent_id") else None
    timings["parent_lookup"] = round((time.perf_counter() - started) * 1000)
    chapter_path = best.get("chapter_path", "[]")
    if isinstance(chapter_path, str):
        try:
            import json
            chapter_path = json.loads(chapter_path)
        except ValueError:
            chapter_path = [chapter_path] if chapter_path else []
    object_refs = best.get("object_refs", "[]")
    if isinstance(object_refs, str):
        try:
            import json
            object_refs = json.loads(object_refs)
        except ValueError:
            object_refs = [object_refs] if object_refs else []
    reference = {
        "chunk_id": best["id"],
        "document_id": best.get("document_id", ""),
        "title": best.get("title", ""),
        "position": int(best.get("page_start", 0) or 0),
        "content": best.get("content", ""),
        "parent_context": (parent or {}).get("content", ""),
        "content_type": best.get("content_type", "text"),
        "chapter_path": chapter_path,
        "pages": list(range(int(best.get("page_start", 0) or 0),
                             int(best.get("page_end", 0) or 0) + 1))
                 if int(best.get("page_start", 0) or 0) else [],
        "object_refs": object_refs,
        "scores": {
            "coarse": best["coarse_score"],
            "dense_raw": best["route_scores"].get("dense"),
            "sparse_raw": best["route_scores"].get("sparse"),
            "dense_normalized": best["route_normalized_scores"].get("dense"),
            "sparse_normalized": best["route_normalized_scores"].get("sparse"),
            "coarse_weights": best["coarse_weights"],
            "reranker": best_score,
            "coarse_rank": next(i for i, candidate in enumerate(fused, start=1)
                                 if candidate["id"] == best["id"]),
            "reranker_rank": next(i for i, (candidate, _) in enumerate(ranked, start=1)
                                   if candidate["id"] == best["id"]),
        },
    }
    metrics = {"timings": timings, **route_metrics, "reranker_candidates": len(candidates),
               "reranker_candidate_limit": limit, "reranker_query_mode": query_mode,
               "reranker_best_score": best_score,
               "reranker_threshold": settings.rag_min_reranker_score,
               "threshold_passed": True, "ranking_audit": ranking_audit,
               "parent_lookup": bool(parent)}
    if query_expansion:
        metrics["query_expansion"] = query_expansion
    return [reference], metrics


def _search_rag(query: str, organization_id: str, *, domain: str = "", metadata: dict | None = None,
                model_client: RAGModelClient | None = None, store: MilvusRAGStore | None = None,
                on_metrics=None, query_expander=None) -> list[dict]:
    if not query.strip():
        return []
    model_client = model_client or RAGModelClient()
    store = store or MilvusRAGStore()
    primary, primary_timings, primary_routes = _coarse_candidates(
        query, organization_id, domain=domain, metadata=metadata, model_client=model_client, store=store)

    if query_expander is None:
        result, metrics = _rerank_candidates(
            query, primary, model_client, store, primary_timings, primary_routes)
        if on_metrics:
            on_metrics(metrics)
        return result

    expansion_started = time.perf_counter()
    expansion_error = None
    try:
        expanded_query = query_expander(query)
    except Exception as exc:
        expanded_query = None
        expansion_error = type(exc).__name__
    expansion_ms = round((time.perf_counter() - expansion_started) * 1000)
    expansion = {"attempted": True, "used": False, "translation_ms": expansion_ms,
                 "query_chars": len(expanded_query) if isinstance(expanded_query, str) else 0,
                 "source_candidates": len(primary)}
    if expansion_error:
        expansion["error_type"] = expansion_error
    if (not isinstance(expanded_query, str) or not expanded_query.strip()
            or expanded_query.strip() == query.strip()):
        result, metrics = _rerank_candidates(
            query, primary, model_client, store, primary_timings, primary_routes,
            query_expansion=expansion)
        expansion["fallback_to_source_query"] = True
        metrics["timings"]["query_translation"] = expansion_ms
        metrics["query_expansion"] = expansion
        if on_metrics:
            on_metrics(metrics)
        return result

    expanded_query = expanded_query.strip()
    expanded, expanded_timings, expanded_routes = _coarse_candidates(
        expanded_query, organization_id, domain=domain, metadata=metadata,
        model_client=model_client, store=store)
    merged = _merge_query_candidates(primary, expanded)
    timings = {key: primary_timings.get(key, 0) + expanded_timings.get(key, 0)
               for key in set(primary_timings) | set(expanded_timings)}
    timings["query_translation"] = expansion_ms
    routes = {key: primary_routes.get(key, 0) + expanded_routes.get(key, 0)
              for key in set(primary_routes) | set(expanded_routes)}
    expansion.update({"used": True, "source_candidates": len(primary),
                      "expanded_candidates": len(expanded), "merged_candidates": len(merged)})
    bilingual_reranker_query = f"{query.strip()}\nTarget-language query: {expanded_query}"
    expansion["reranker_query_mode"] = "source_plus_target"
    result, metrics = _rerank_candidates(
        bilingual_reranker_query, merged, model_client, store, timings, routes,
        query_expansion=expansion, candidate_limit=settings.rag_expansion_rerank_top_k,
        query_mode="source_plus_target")
    source_best_score = metrics.get("reranker_best_score")
    fallback_eligible = (source_best_score is not None
                         and float(source_best_score) >= TARGET_ONLY_FALLBACK_MIN_SCORE)
    if not result and merged and fallback_eligible:
        source_scores = {row["chunk_id"]: float(row["reranker_score"])
                         for row in metrics.get("ranking_audit", [])}
        source_reranker_ms = metrics.get("timings", {}).get("reranker", 0)
        target_expansion = dict(expansion)
        target_expansion["reranker_query_mode"] = "target_only_fallback"
        fallback_result, fallback_metrics = _rerank_candidates(
            expanded_query, merged, model_client, store, timings, routes,
            query_expansion=target_expansion,
            candidate_limit=settings.rag_expansion_rerank_top_k,
            query_mode="target_only_fallback")
        target_best_score = fallback_metrics.get("reranker_best_score")
        fallback_metrics["timings"]["reranker"] = (
            source_reranker_ms + fallback_metrics["timings"].get("reranker", 0))
        for row in fallback_metrics.get("ranking_audit", []):
            row["reranker_score_source_plus_target"] = source_scores.get(row["chunk_id"])
            row["reranker_score_target_only"] = float(row["reranker_score"])
            if row["chunk_id"] in source_scores:
                row["reranker_score"] = max(row["reranker_score_target_only"],
                                             source_scores[row["chunk_id"]])
        fallback_metrics["ranking_audit"].sort(
            key=lambda row: (-float(row["reranker_score"]), row["chunk_id"]))
        for rank, row in enumerate(fallback_metrics.get("ranking_audit", []), start=1):
            row["reranker_rank"] = rank
        fallback_metrics["reranker_best_score"] = max(
            float(source_best_score or 0.0),
            float(fallback_metrics.get("reranker_best_score") or 0.0))
        fallback_metrics["reranker_query_mode"] = "source_plus_target_then_target_only"
        fallback_metrics["reranker_fallback"] = {
            "source_plus_target_best_score": source_best_score,
            "target_only_best_score": target_best_score,
            "eligible_score_floor": TARGET_ONLY_FALLBACK_MIN_SCORE,
            "used": True,
        }
        fallback_metrics["query_expansion"]["reranker_query_mode"] = (
            "source_plus_target_then_target_only")
        fallback_metrics["query_expansion"]["reranker_fallback_used"] = True
        result, metrics = fallback_result, fallback_metrics
    elif not result and merged:
        metrics["reranker_fallback"] = {
            "source_plus_target_best_score": source_best_score,
            "eligible_score_floor": TARGET_ONLY_FALLBACK_MIN_SCORE,
            "used": False,
            "reason": "source_plus_target_score_below_fallback_floor",
        }
        if metrics.get("query_expansion"):
            metrics["query_expansion"]["reranker_fallback_used"] = False
    if on_metrics:
        on_metrics(metrics)
    return result


def search_rag(query: str, organization_id: str, *, domain: str = "", metadata: dict | None = None,
               model_client: RAGModelClient | None = None, store: MilvusRAGStore | None = None,
               on_metrics=None, query_expander=None) -> list[dict]:
    try:
        return _search_rag(query, organization_id, domain=domain, metadata=metadata,
                           model_client=model_client, store=store, on_metrics=on_metrics,
                           query_expander=query_expander)
    except RAGUnavailableError:
        raise
    except Exception as exc:
        raise RAGUnavailableError("RAG 检索暂不可用") from exc
