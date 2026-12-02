"""Content-hash deduplication and language requirements for knowledge ingestion."""

import hashlib

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db import Base, SessionLocal, engine
from app.main import app
from app.models import KnowledgeDocument, Organization
from app.modules.knowledge_dedup import (DUPLICATE_CONFLICT, UNKNOWN_LANGUAGE,
                                        backfill_content_hashes)


@pytest.fixture
def client():
    Base.metadata.drop_all(engine)
    with TestClient(app) as test_client:
        yield test_client


def login_admin(client):
    response = client.post("/api/auth/login", json={"email": "admin@example.com",
                                                    "password": "test-password-12345"})
    assert response.status_code == 200


def organization_id():
    with SessionLocal() as db:
        return db.query(Organization).first().id


def add_document(*, title="original.pdf", language="en", status="ready", content_sha256=None,
                 object_key="original.pdf"):
    with SessionLocal() as db:
        document = KnowledgeDocument(organization_id=organization_id(), title=title,
                                     object_key=object_key, content_sha256=content_sha256,
                                     language=language, domain="汽车说明书", status=status,
                                     active_index_id="generation")
        db.add(document)
        db.commit()
        return document.id


def upload_batch(client, filename, content):
    return client.post("/api/knowledge/batch-upload", files=[
        ("files", (filename, content, "application/pdf"))])


def test_batch_upload_marks_ready_content_as_duplicate(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "rag_source_dir", str(tmp_path / "rag"))
    login_admin(client)
    content = b"%PDF-1.4 shared content"
    digest = hashlib.sha256(content).hexdigest()
    original_id = add_document(content_sha256=digest, language="en")

    response = upload_batch(client, "B30X-E05英文使用说明书20260203.pdf", content)

    assert response.status_code == 201, response.text
    item = response.json()["files"][0]
    assert item["status"] == "duplicate"
    assert item["duplicate_of"] == original_id
    with SessionLocal() as db:
        assert db.query(KnowledgeDocument).count() == 1


def test_batch_upload_requires_a_document_language(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "rag_source_dir", str(tmp_path / "rag"))
    login_admin(client)

    response = upload_batch(client, "manual.pdf", b"%PDF-1.4 no language")

    assert response.status_code == 201, response.text
    item = response.json()["files"][0]
    assert item["status"] == "scan_failed"
    assert item["error"] == UNKNOWN_LANGUAGE
    assert response.json()["counts"]["scan_failed"] == 1


def test_batch_upload_rejects_same_content_with_different_language(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "rag_source_dir", str(tmp_path / "rag"))
    login_admin(client)
    content = b"%PDF-1.4 shared content"
    add_document(content_sha256=hashlib.sha256(content).hexdigest(), language="zh")

    response = upload_batch(client, "B30X-E05英文使用说明书20260203.pdf", content)

    assert response.status_code == 201, response.text
    item = response.json()["files"][0]
    assert item["status"] == "failed"
    assert DUPLICATE_CONFLICT in item["error"]


def test_single_upload_requires_language_and_refuses_duplicates(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "rag_source_dir", str(tmp_path / "rag"))
    monkeypatch.setattr("app.main.parse_knowledge_document", lambda *_args, **_kwargs: [])
    monkeypatch.setattr("app.main.index_structure_blocks", lambda *_args, **_kwargs: 1)
    login_admin(client)
    content = b"duplicate me"

    missing = client.post("/api/knowledge", files={"file": ("note.txt", content, "text/plain")})
    assert missing.status_code == 422

    created = client.post("/api/knowledge", files={"file": ("note.txt", content, "text/plain")},
                          data={"language": "en"})
    assert created.status_code == 201, created.text

    repeated = client.post("/api/knowledge", files={"file": ("note.txt", content, "text/plain")},
                           data={"language": "en"})
    assert repeated.status_code == 409

    conflicting = client.post("/api/knowledge", files={"file": ("note.txt", content, "text/plain")},
                              data={"language": "zh"})
    assert conflicting.status_code == 409
    assert DUPLICATE_CONFLICT in conflicting.json()["detail"]


def test_worker_reuses_a_document_that_never_became_ready(client, tmp_path, monkeypatch):
    from app import worker

    monkeypatch.setattr(settings, "rag_source_dir", str(tmp_path / "rag"))
    monkeypatch.setattr(worker, "parse_knowledge_document", lambda *_args, **_kwargs: [object()])
    monkeypatch.setattr(worker, "index_structure_blocks", lambda *_args, **_kwargs: 1)
    login_admin(client)
    content = b"%PDF-1.4 retry content"
    digest = hashlib.sha256(content).hexdigest()
    original_id = add_document(content_sha256=digest, language="en", status="failed")

    response = upload_batch(client, "B30X-E05英文使用说明书20260203.pdf", content)
    assert response.status_code == 201, response.text
    assert response.json()["files"][0]["status"] == "pending"

    assert worker.run_once()

    with SessionLocal() as db:
        assert db.query(KnowledgeDocument).count() == 1
        document = db.get(KnowledgeDocument, original_id)
        assert document.status == "ready"
        assert document.content_sha256 == digest


def test_worker_marks_ready_content_as_duplicate_without_reindexing(client, tmp_path, monkeypatch):
    from app import worker

    monkeypatch.setattr(settings, "rag_source_dir", str(tmp_path / "rag"))
    indexed = []
    monkeypatch.setattr(worker, "parse_knowledge_document", lambda *_args, **_kwargs: [object()])
    monkeypatch.setattr(worker, "index_structure_blocks",
                        lambda *_args, **_kwargs: indexed.append(1) or 1)
    login_admin(client)
    content = b"%PDF-1.4 ready content"
    digest = hashlib.sha256(content).hexdigest()
    original_id = add_document(content_sha256=digest, language="en", status="ready")

    response = upload_batch(client, "B30X-E05英文使用说明书20260203.pdf", content)
    assert response.status_code == 201, response.text
    assert response.json()["files"][0]["status"] == "duplicate"

    assert worker.run_once()
    assert indexed == []
    with SessionLocal() as db:
        assert db.query(KnowledgeDocument).count() == 1
        assert db.get(KnowledgeDocument, original_id).status == "ready"


def test_backfill_hashes_legacy_rows_and_leaves_legacy_duplicates_unhashed(client, tmp_path):
    root = tmp_path / "rag"
    root.mkdir()
    content = b"same manual bytes"
    digest = hashlib.sha256(content).hexdigest()
    (root / "first.pdf").write_bytes(content)
    (root / "second.pdf").write_bytes(content)
    first_id = add_document(title="first.pdf", object_key="first.pdf", language="en", status="ready")
    second_id = add_document(title="second.pdf", object_key="second.pdf", language="en", status="indexing")

    with SessionLocal() as db:
        changed = backfill_content_hashes(db, str(root))
        assert changed == 1
        assert db.get(KnowledgeDocument, first_id).content_sha256 == digest
        assert db.get(KnowledgeDocument, second_id).content_sha256 is None
