from types import SimpleNamespace

from app.modules.retrieval import exact_memory_candidates, select_exact_memory
from app.worker import (_make_rag_query_expander, _memory_provenance, _rag_query_text,
                        _rag_query_with_audit, _reference_citations)


class ScalarRows:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class FakeDB:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def scalars(self, _statement):
        self.calls += 1
        return ScalarRows(self.rows)


def test_exact_memory_candidates_are_loaded_once_and_newest_valid_is_selected():
    rows = [
        SimpleNamespace(source="Battery", target="Wrong", revision_id="new"),
        SimpleNamespace(source="Battery", target="Battery", revision_id="older"),
    ]
    db = FakeDB(rows)

    candidates = exact_memory_candidates(db, "org", "zh", "en", "汽车说明书")

    assert db.calls == 1
    terms = [{"source": "Battery", "target": "Battery", "forbidden": "Wrong"}]
    chosen = select_exact_memory("  Battery\n", candidates, terms)
    assert chosen.revision_id == "older"
    assert select_exact_memory("Different", candidates, terms) is None


def test_worker_records_competing_memory_and_rag_citations_without_claiming_semantic_conflict():
    refs = [{"chunk_id": "chunk-1", "document_id": "doc-1", "title": "Manual",
             "position": 49, "pages": [49], "chapter_path": ["Seat belt"],
             "scores": {"reranker": 0.91}, "content": "not persisted in citation summary"}]

    citations = _reference_citations(refs)
    provenance = _memory_provenance(SimpleNamespace(revision_id="approved-revision"), citations)

    assert citations == [{key: refs[0][key] for key in (
        "chunk_id", "document_id", "title", "position", "pages", "chapter_path", "scores")}]
    assert provenance["provider"] == "approved_translation_memory"
    assert provenance["precedence"] == "approved_memory_over_rag"
    assert provenance["rag_reference_ids"] == ["chunk-1"]
    assert provenance["rag_precedence_conflict"] is True
    assert _memory_provenance(SimpleNamespace(revision_id="approved-revision"), [])[
        "rag_precedence_conflict"] is False


def test_rag_query_adds_bounded_context_without_changing_source():
    source = "BRAKE WARNING SOURCE " * 8
    context = {
        "section": "S" * 200,
        "previous_source": "P" * 200,
        "next_source": "N" * 200,
        "row_cells": [{"source": f"cell{index}-" + "X" * 50} for index in range(5)],
    }

    query = _rag_query_text(source, context)

    assert "Section: " + "S" * 80 in query
    assert "Previous context: " + "P" * 80 in query
    assert f"Source: {source}" in query
    assert "Next context: " + "N" * 80 in query
    assert "Table row context: cell0-" + "X" * 34 in query
    assert "cell3-" not in query
    assert "P" * 81 not in query
    assert _rag_query_text(source, None) == f"Source: {source}"


def test_rag_query_falls_back_to_cross_page_context_and_ignores_invalid_values():
    query = _rag_query_text("SOURCE", {
        "section": 12,
        "previous_source": 34,
        "previous_page_source": " prior page ",
        "next_source": [],
        "next_page_source": " next page ",
        "row_cells": [None, {"source": 7}, {"source": " "}, {"source": "ignored cell"}],
    })

    assert query == "\n".join((
        "Previous context: prior page",
        "Source: SOURCE",
        "Next context: next page",
    ))


def test_rag_query_audit_reports_truncation_without_recording_text():
    source = "PRIVATE_SOURCE " * 20
    query, audit = _rag_query_with_audit(source, {
        "section": "PRIVATE_SECTION " * 10,
        "previous_page_source": "PRIVATE_PREVIOUS " * 10,
        "next_page_source": "PRIVATE_NEXT " * 10,
        "row_cells": [{"source": f"PRIVATE_CELL_{index}_" + "X" * 50} for index in range(4)],
    })

    assert f"Source: {source}" in query
    assert len(query.splitlines()[0].removeprefix("Section: ")) == 80
    assert len(query.splitlines()[1].removeprefix("Previous context: ")) == 80
    assert len(query.splitlines()[3].removeprefix("Next context: ")) == 80
    assert audit == {
        "context_sources": ["next_page_source", "previous_page_source", "row_cells", "section"],
        "truncated_fields": ["next_page_source", "previous_page_source", "row_cells.count",
                             "row_cells.source", "section"],
    }
    assert not any(secret in repr(audit) for secret in (
        "PRIVATE_SOURCE", "PRIVATE_SECTION", "PRIVATE_PREVIOUS", "PRIVATE_NEXT", "PRIVATE_CELL_"))


def test_rag_query_expander_uses_explicit_language_pair_without_references(monkeypatch, caplog):
    from app import worker

    calls = []

    def fake_translate(query, source_language, target_language, terms, references, domain, *, purpose):
        calls.append((query, source_language, target_language, terms, references, domain, purpose))
        return {"text": "bateria de tração está abaixo de 5%", "duration_ms": 12}

    monkeypatch.setattr(worker, "translate", fake_translate)
    expander = _make_rag_query_expander("zh", "pt-BR", [{"source": "动力电池"}], "chat_completions")
    assert expander is not None
    assert expander("动力电池低于5%") == "bateria de tração está abaixo de 5%"
    assert calls == [("动力电池低于5%", "zh", "pt-BR", [{"source": "动力电池"}], [],
                     "汽车说明书", "retrieval_query")]
    assert "动力电池低于5%" not in caplog.text


def test_rag_query_expander_skips_auto_same_language_demo_and_long_query(monkeypatch):
    from app import worker

    def should_not_translate(*_args, **_kwargs):
        raise AssertionError("expansion should not call a model for ineligible queries")

    monkeypatch.setattr(worker, "translate", should_not_translate)
    assert _make_rag_query_expander("auto", "pt-BR", [], "chat_completions") is None
    assert _make_rag_query_expander("zh", "zh", [], "chat_completions") is None
    assert _make_rag_query_expander("zh", "pt-BR", [], "demo") is None
    expander = _make_rag_query_expander("zh", "pt-BR", [], "chat_completions")
    assert expander("x" * (worker.MAX_RAG_EXPANSION_CHARS + 1)) is None


def test_rag_query_expander_fails_closed_on_model_error_without_logging_query(monkeypatch, caplog):
    from app import worker
    from app.integrations.model_gateway import ModelError

    def fail_translation(*_args, **_kwargs):
        raise ModelError("private endpoint detail", retryable=True)

    monkeypatch.setattr(worker, "translate", fail_translation)
    expander = _make_rag_query_expander("zh", "pt-BR", [], "chat_completions")
    assert expander("PRIVATE_QUERY_TEXT") is None
    assert "RAG query expansion failed" in caplog.text
    assert "ModelError" in caplog.text
    assert "retryable=True" in caplog.text
    assert "PRIVATE_QUERY_TEXT" not in caplog.text
    assert "private endpoint detail" not in caplog.text


def test_rag_query_expander_fails_closed_on_unexpected_error(monkeypatch, caplog):
    from app import worker

    def fail_translation(*_args, **_kwargs):
        raise RuntimeError("provider adapter bug")

    monkeypatch.setattr(worker, "translate", fail_translation)
    expander = _make_rag_query_expander("zh", "pt-BR", [], "chat_completions")
    assert expander("short query") is None
    assert "RuntimeError" in caplog.text
    assert "provider adapter bug" not in caplog.text
