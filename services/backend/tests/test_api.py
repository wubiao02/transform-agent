import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


from app.main import app
from app.db import Base, engine, SessionLocal
from app.models import KnowledgeDocument, Organization, Project, User, uid
from app.auth import hash_password


@pytest.fixture
def client():
    Base.metadata.drop_all(engine)
    with TestClient(app) as client:
        yield client


def login(client):
    response = client.post("/api/auth/login", json={"email": "admin@example.com", "password": "test-password-12345"})
    assert response.status_code == 200
    assert "HttpOnly" in response.headers["set-cookie"]


def start_evaluation(client, task_id, reference_id=None):
    response = client.post(f"/api/manuals/tasks/{task_id}/evaluate",
                           json={"reference_id": reference_id})
    assert response.status_code == 202, response.text
    return response.json()


def finish_evaluation(client, task_id, job):
    from app import worker
    for _ in range(20):
        if job["status"] not in ("queued", "running"):
            break
        if not worker.run_once():
            break
        job = client.get(f"/api/manuals/tasks/{task_id}/evaluate/{job['id']}").json()
    assert job["status"] == "succeeded", job
    assert job["evaluation"] is not None
    return job["evaluation"]


def evaluate(client, task_id, reference_id=None):
    return finish_evaluation(client, task_id, start_evaluation(client, task_id, reference_id))


def test_auth_and_logout(client):
    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/api/projects").status_code == 401
    assert client.post("/api/auth/login", json={"email": "admin@example.com", "password": "wrong"}).status_code == 401
    login(client)
    assert client.get("/api/auth/me").json()["role"] == "admin"
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/auth/me").status_code == 401


def test_translation_edit_conflict_and_memory(client):
    login(client)
    response = client.post("/api/translate", json={"source": "Welcome to the translation workspace."})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["text"] == "欢迎来到翻译工作台。"
    segment = result["segment_id"]
    assert client.post(f"/api/segments/{segment}/approve").status_code == 409
    response = client.patch(f"/api/segments/{segment}", json={"text": "欢迎使用翻译工作台。", "expected_revision": 1})
    assert response.status_code == 200, response.text
    assert client.patch(f"/api/segments/{segment}", json={"text": "过期修改", "expected_revision": 1}).status_code == 409
    assert client.post(f"/api/segments/{segment}/approve").status_code == 200
    assert client.post(f"/api/segments/{segment}/approve").status_code == 200
    assert len(client.get("/api/memories").json()) == 1
    repeated = client.post("/api/translate", json={"source": "Welcome to the translation workspace."}).json()
    assert repeated["provider"] == "memory"
    assert repeated["text"] == "欢迎使用翻译工作台。"


def test_knowledge_upload_and_scoped_search(client, monkeypatch, caplog):
    indexed_by_org = {}
    rag_objects = {}

    class FakeRAGStorage:
        def object_key(self, *segments):
            return "/".join(("test-rag", *segments))

        def put(self, key, content):
            rag_objects[key] = content

        def get(self, key):
            return rag_objects[key]

    def fake_index(organization_id, _document_id, title, _blocks, **_kwargs):
        indexed_by_org.setdefault(organization_id, []).append(title)
        return 1

    def fake_search(_db, organization_id, _query, _domain="", limit=5, metadata=None,
                    query_expander=None):
        return [{"title": title} for title in indexed_by_org.get(organization_id, [])][:limit]

    monkeypatch.setattr("app.main.index_structure_blocks", fake_index)
    monkeypatch.setattr("app.main.search", fake_search)
    monkeypatch.setattr("app.main.rag_storage", FakeRAGStorage())
    login(client)
    response = client.post("/api/knowledge", files={"file": ("knowledge.txt", "translation knowledge base 123", "text/plain")}, data={"language": "en"})
    assert response.status_code == 201, response.text
    document_id = response.json()["id"]
    assert any(key.startswith("test-rag/") and value == b"translation knowledge base 123"
               for key, value in rag_objects.items())
    assert client.post("/api/knowledge/search", json={"query": "knowledge"}).json()[0]["title"] == "knowledge.txt"

    assert client.post("/api/knowledge", files={"file": ("wrong.pdf", b"pdf", "application/pdf")}, data={"language": "en"}).status_code == 422
    assert client.post("/api/knowledge", files={"file": ("large.txt", b"a" * (5 * 1024 * 1024 + 1))}, data={"language": "en"}).status_code == 422

    def fail_reindex(*_args, **_kwargs):
        raise RuntimeError("injected indexing failure")

    monkeypatch.setattr("app.main.parse_knowledge_document", lambda *_args, **_kwargs: [])
    monkeypatch.setattr("app.main.index_structure_blocks", fail_reindex)
    with caplog.at_level(logging.ERROR, logger="app.main"):
        failed_reindex = client.post(f"/api/knowledge/{document_id}/reindex")
    assert failed_reindex.status_code == 503
    assert "RAG reindex failed" in caplog.text
    assert "injected indexing failure" in caplog.text
    with SessionLocal() as db:
        document = db.get(KnowledgeDocument, document_id)
        assert document.status == "ready"
        assert document.active_index_id == document_id

    with SessionLocal() as db:
        org = Organization(id=uid(), name="另一组织")
        db.add(org)
        db.flush()
        db.add(User(organization_id=org.id, email="other@example.com", name="other", password_hash=hash_password("other-password")))
        db.commit()
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"email": "other@example.com", "password": "other-password"}).status_code == 200
    assert client.get("/api/knowledge").json() == []
    assert client.post("/api/knowledge/search", json={"query": "knowledge"}).json() == []


def test_project_isolation_and_document_import(client):
    login(client)
    project = client.post("/api/projects", json={"name": "测试项目"}).json()
    response = client.post(f"/api/projects/{project['id']}/documents", files={"file": ("doc.txt", b"First paragraph.\n\nSecond paragraph.")})
    assert response.status_code == 201, response.text
    segments = client.get(f"/api/documents/{response.json()['id']}/segments").json()
    assert len(segments) == 2
    assert segments[0]["translation"] == ""
    assert client.get(f"/api/documents/{response.json()['id']}/export").status_code == 409
    for segment in segments:
        translated = client.post(f"/api/segments/{segment['id']}/translate", json={"expected_revision": 0})
        assert translated.status_code == 200, translated.text
        assert client.post(f"/api/segments/{segment['id']}/translate", json={"expected_revision": 0}).status_code == 409
    exported = client.get(f"/api/documents/{response.json()['id']}/export")
    assert exported.status_code == 200
    assert "First paragraph." in exported.text
    with SessionLocal() as db:
        foreign = Project(id=uid(), organization_id="another-org", name="private")
        db.add(foreign)
        db.commit()
        foreign_id = foreign.id
    assert client.get(f"/api/projects/{foreign_id}/documents").status_code == 404
    assert client.post("/api/translate", json={"source": "secret", "project_id": foreign_id}).status_code == 404


def test_terms_and_quality_checks(client):
    login(client)
    term = {"source": "workspace", "target": "工作台"}
    assert client.post("/api/terms", json=term).status_code == 201
    assert client.post("/api/terms", json=term).status_code == 409
    result = client.post("/api/translate", json={"source": "Welcome to the translation workspace."}).json()
    response = client.patch(f"/api/segments/{result['segment_id']}", json={"text": "欢迎", "expected_revision": 1})
    assert any("指定术语" in warning for warning in response.json()["warnings"])


def test_read_only_role_cannot_modify(client):
    with SessionLocal() as db:
        org = db.query(Organization).first()
        db.add(User(organization_id=org.id, email="reader@example.com", name="reader", role="viewer",
                    password_hash=hash_password("reader-password")))
        db.commit()
    assert client.post("/api/auth/login", json={"email": "reader@example.com", "password": "reader-password"}).status_code == 200
    assert client.get("/api/projects").status_code == 200
    assert client.post("/api/projects", json={"name": "forbidden"}).status_code == 403
    assert client.post("/api/translate", json={"source": "forbidden"}).status_code == 403
    assert client.post("/api/terms", json={"source": "a", "target": "b"}).status_code == 403


def pdf_fakes(monkeypatch):
    from app.modules import manual_pdf
    monkeypatch.setattr(manual_pdf, "inspect_pdf", lambda path: 2)
    def page_blocks(path, index):
        # The fake distinguishes the human reference from the source PDF so the
        # reference comparison sees target-language text.
        text = ("Welcome to the translation workspace."
                if Path(path).read_bytes() == b"%PDF-reference" else "欢迎来到翻译工作台。")
        return [{"source": text, "bbox": [10, 10, 500, 100], "font_size": 12}]
    monkeypatch.setattr(manual_pdf, "page_blocks", page_blocks)
    monkeypatch.setattr(manual_pdf, "extract_text", lambda path: "Welcome to the translation workspace.\nWelcome to the translation workspace.")
    def render(source, destination, pages, options=None, heartbeat=None):
        if heartbeat:
            heartbeat()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"%PDF-test-output")
        return []
    monkeypatch.setattr(manual_pdf, "render_translation", render)


def test_pdf_source_language_persisted_validated_and_used(client, monkeypatch):
    from app import worker
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("direction.pdf", b"%PDF-test")}).json()
    body = {"asset_id": asset["id"], "source_language": "zh", "languages": ["英语"], "request_id": "direction"}
    response = client.post("/api/manuals/tasks", json=body)
    assert response.status_code == 201
    task = response.json()[0]
    assert task["source_language"] == "zh" and task["source_language_label"] == "中文"
    assert client.post("/api/manuals/tasks", json={**body, "source_language": "en"}).status_code == 422
    assert client.post("/api/manuals/tasks", json={**body, "source_language": "invalid"}).status_code == 422
    assert client.post("/api/manuals/tasks", json={**body, "source_language": "de"}).status_code == 409
    calls = []
    def translate(source, sl, tl, *args):
        calls.append((sl, tl)); return {"text": "Welcome to the translation workspace."}
    monkeypatch.setattr(worker, "translate", translate)
    assert worker.run_once()
    assert calls == [("zh", "en"), ("zh", "en")]


def test_pdf_queue_idempotency_reference_history_and_layout_lock(client, monkeypatch):
    from app import worker
    from app.models import Job
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("manual.pdf", b"%PDF-test")})
    assert asset.status_code == 201, asset.text
    asset_id = asset.json()["id"]
    body = {"asset_id": asset_id, "languages": ["英语"], "request_id": "request-1"}
    response = client.post("/api/manuals/tasks", json=body)
    assert response.status_code == 201, response.text
    task_id = response.json()[0]["id"]
    assert client.post("/api/manuals/tasks", json=body).json()[0]["id"] == task_id
    assert len(client.get("/api/manuals/tasks").json()) == 1
    assert client.post("/api/manuals/tasks", json={**body, "languages": ["德语"]}).status_code == 409
    assert client.get(f"/api/manuals/tasks/{task_id}/download").status_code == 409
    assert worker.run_once()
    task = client.get(f"/api/manuals/tasks/{task_id}").json()
    assert task["state"] == "completed"
    assert task["progress"] == 100
    assert task["demo"]
    assert client.get(f"/api/manuals/tasks/{task_id}/download").content == b"%PDF-test-output"
    original_pages = task["pages_data"]
    assert client.post(f"/api/manuals/tasks/{task_id}/layout", json={"font": True}).status_code == 200
    assert client.get(f"/api/manuals/tasks/{task_id}").json()["pages_data"] == original_pages
    before = evaluate(client, task_id)
    assert before["score"] is None and before["reference_id"] is None
    reference = client.post("/api/manuals/references", files={"file": ("reference.pdf", b"%PDF-reference")},
                            data={"language": "英语", "product": "Model A", "version": "v1", "original_id": asset_id})
    assert reference.status_code == 201, reference.text
    assert client.get(f"/api/manuals/tasks/{task_id}").json()["evaluations"] == [before]
    after = evaluate(client, task_id)
    assert after["reference_id"] == reference.json()["id"]
    assert after["score"] is None and after["similarity"] == 100
    assert len(client.get(f"/api/manuals/tasks/{task_id}").json()["evaluations"]) == 2
    with SessionLocal() as db:
        job = db.get(Job, task_id)
        assert job.attempt == 1 and job.completed == 2


@pytest.mark.parametrize("resume_action", ["retry", "start"])
def test_pdf_worker_failure_resumes_completed_pages(client, monkeypatch, resume_action):
    from app import worker
    from app.models import Job
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("resume.pdf", b"%PDF-test")}).json()
    task_id = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"], "request_id": "resume"}).json()[0]["id"]
    calls = []
    real_translate = worker.translate
    def fail_on_second(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("temporary service failure")
        return real_translate(*args, **kwargs)
    monkeypatch.setattr(worker, "translate", fail_on_second)
    assert worker.run_once()
    failed = client.get(f"/api/manuals/tasks/{task_id}").json()
    assert failed["state"] == "failed" and len(failed["pages_data"]) == 1
    assert client.post(f"/api/manuals/tasks/{task_id}/{resume_action}").status_code == 200
    assert worker.run_once()
    completed = client.get(f"/api/manuals/tasks/{task_id}").json()
    assert completed["state"] == "completed" and len(completed["pages_data"]) == 2
    assert len(calls) == 3  # The already-persisted first page was not translated again.
    with SessionLocal() as db:
        job = db.get(Job, task_id)
        assert job.attempt == 2


@pytest.mark.parametrize("broken", ["W", "", "   "])
def test_resume_retranslates_invalid_saved_pages_instead_of_reusing_cache(client, monkeypatch, broken):
    from app import worker
    from app.models import Job
    pdf_fakes(monkeypatch)
    login(client)
    monkeypatch.setattr(worker.settings, "model_provider", "ollama")
    asset = client.post("/api/manuals/uploads", files={"file": ("broken.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "source_language": "zh",
                       "languages": ["英语"], "request_id": "broken-checkpoint"}).json()[0]
    with SessionLocal() as db:
        job = db.get(Job, task["id"])
        job.completed = 1
        job.result = {"pages": [{"page": 1, "blocks": [{"source": "欢迎来到翻译工作台。", "text": broken}]}],
                      "quality_issues": [{"page": 1, "title": "stale warning"}]}
        db.commit()
    calls = []
    def batch(sources, *args, **kwargs):
        calls.extend(sources)
        return ["Welcome to the translation workspace."] * len(sources)
    monkeypatch.setattr(worker, "translate_batch", batch)
    assert worker.run_once()
    result = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert result["state"] == "completed"
    assert len(result["pages_data"]) == 2
    assert calls == ["欢迎来到翻译工作台。"]
    assert all(b["text"] == "Welcome to the translation workspace."
               for page in result["pages_data"] for b in page["blocks"])
    assert not result["quality_issues"]


@pytest.mark.parametrize("limit", [0, -1, 3, 1.5, True, "1"])
def test_pdf_page_limit_rejects_invalid_counts(client, monkeypatch, limit):
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("limits.pdf", b"%PDF-test")}).json()
    response = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"],
                          "request_id": "invalid-limit", "page_limit": limit})
    assert response.status_code == 422
    assert client.get("/api/manuals/tasks").json() == []


def test_pdf_page_limit_idempotency_and_legacy_all_pages(client, monkeypatch):
    from app.models import Job
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("limits.pdf", b"%PDF-test")}).json()
    body = {"asset_id": asset["id"], "languages": ["英语", "德语"], "request_id": "all-pages"}
    response = client.post("/api/manuals/tasks", json=body)
    assert response.status_code == 201
    original = response.json()
    assert len(original) == 2
    assert all(t["pages"] == t["translation_pages"] == 2 and t["completed_pages"] == 0 for t in original)
    for limit in (None, 2):
        repeated = client.post("/api/manuals/tasks", json={**body, "page_limit": limit})
        assert repeated.status_code == 201
        assert [t["id"] for t in repeated.json()] == [t["id"] for t in original]
    assert client.post("/api/manuals/tasks", json={**body, "page_limit": 1}).status_code == 409
    partial_body = {**body, "request_id": "first-page", "page_limit": 1}
    partial = client.post("/api/manuals/tasks", json=partial_body).json()
    assert all(t["pages"] == 2 and t["translation_pages"] == 1 for t in partial)
    assert [t["id"] for t in client.post("/api/manuals/tasks", json=partial_body).json()] == [t["id"] for t in partial]
    assert client.post("/api/manuals/tasks", json={**partial_body, "page_limit": None}).status_code == 409
    # Tasks created before this field existed retain their full-document meaning.
    with SessionLocal() as db:
        job = db.get(Job, original[0]["id"])
        job.payload = {key: value for key, value in job.payload.items() if key != "document_pages"}
        db.commit()
    legacy = client.get(f"/api/manuals/tasks/{original[0]['id']}").json()
    assert legacy["pages"] == legacy["translation_pages"] == 2


def test_partial_pdf_retry_keeps_limit_and_completed_pages(client, monkeypatch):
    from app import worker
    from app.modules import manual_pdf
    from app.models import Job
    pdf_fakes(monkeypatch)
    monkeypatch.setattr(manual_pdf, "inspect_pdf", lambda path: 3)
    visited = []
    def blocks(path, index):
        visited.append(index)
        if visited == [0, 1]:
            raise RuntimeError("temporary page failure")
        return [{"source": f"Source page {index + 1}", "bbox": [10, 10, 500, 100], "font_size": 12}]
    monkeypatch.setattr(manual_pdf, "page_blocks", blocks)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("partial.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"],
                       "request_id": "resume-partial", "page_limit": 2}).json()[0]
    assert worker.run_once()
    failed = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert failed["state"] == "failed" and failed["completed_pages"] == 1
    assert failed["progress"] == 50 and failed["pages"] == 3 and failed["translation_pages"] == 2
    assert client.post(f"/api/manuals/tasks/{task['id']}/retry").status_code == 200
    assert worker.run_once()
    finished = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert finished["state"] == "completed" and finished["progress"] == 100
    assert finished["completed_pages"] == finished["translation_pages"] == 2 and finished["pages"] == 3
    assert finished["pages_data"][0] == failed["pages_data"][0]
    assert visited == [0, 1, 1]  # Page 1 is reused; page 3 is never translated.
    with SessionLocal() as db:
        job = db.get(Job, task["id"])
        assert job.total == 2 and job.payload["document_pages"] == 3


def test_partial_pdf_exports_full_document_and_limits_reference_comparison(client, monkeypatch):
    import pymupdf as pdf
    from unicodedata import normalize
    from app import worker
    def make_pdf(texts):
        with pdf.open() as document:
            for text in texts:
                document.new_page().insert_text((40, 60), text, fontsize=12)
            return document.tobytes()
    source = make_pdf(["First page source", "Second page original", "Third page original"])
    calls = []
    def translate(text, *args, **kwargs):
        calls.append(text)
        return {"text": "Translated first page"}
    monkeypatch.setattr(worker, "translate", translate)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("three-pages.pdf", source)}).json()
    response = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "source_language": "en",
                           "languages": ["德语"], "request_id": "real-partial", "page_limit": 1})
    assert response.status_code == 201
    task_id = response.json()[0]["id"]
    assert worker.run_once()
    details = client.get(f"/api/manuals/tasks/{task_id}").json()
    assert details["completed_pages"] == details["translation_pages"] == 1 and details["pages"] == 3
    assert calls == ["First page source"]
    downloaded = client.get(f"/api/manuals/tasks/{task_id}/download")
    assert downloaded.status_code == 200 and "first-1-pages" in downloaded.headers["content-disposition"]
    with pdf.open(stream=downloaded.content, filetype="pdf") as output, pdf.open(stream=source, filetype="pdf") as original:
        assert output.page_count == original.page_count == 3
        assert "Translated first page" in normalize("NFKC", output[0].get_text())
        for page in (1, 2):
            assert output[page].get_text() == original[page].get_text()
            assert output[page].get_pixmap().samples == original[page].get_pixmap().samples
    assert client.get(f"/api/manuals/tasks/{task_id}/pages/3?translated=true").status_code == 200
    assert client.post(f"/api/manuals/tasks/{task_id}/layout", json={"font": True}).status_code == 200
    adjusted = client.get(f"/api/manuals/tasks/{task_id}/download")
    with pdf.open(stream=adjusted.content, filetype="pdf") as output:
        assert output.page_count == 3 and "Second page original" in output[1].get_text()
    reference = make_pdf(["Translated first page", "Different unselected page", "Another unselected page"])
    uploaded = client.post(f"/api/manuals/tasks/{task_id}/reference", files={"file": ("reference.pdf", reference)}).json()
    report = evaluate(client, task_id, uploaded["id"])
    assert report["similarity"] == 100
    library = client.get("/api/manuals/references").json()
    assert uploaded["kind"] == "comparison"
    assert any(item["id"] == uploaded["id"] and item["kind"] == "comparison" for item in library)


def test_pdf_access_and_lease_isolation(client, monkeypatch):
    from app import worker
    from app.models import Job
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("private.pdf", b"%PDF-test")}).json()
    task_id = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"], "request_id": "private"}).json()[0]["id"]
    first_claim = worker.claim()
    assert first_claim[0] == task_id
    assert worker.claim() is None
    with SessionLocal() as db:
        job = db.get(Job, task_id)
        job.lease_until = 0
        db.commit()
    second_claim = worker.claim()
    assert second_claim[0] == task_id and second_claim[1] != first_claim[1]
    with SessionLocal() as db:
        with pytest.raises(RuntimeError, match="租约"):
            worker.checkpoint(db, *first_claim, completed=1)
        org = Organization(id=uid(), name="private org")
        db.add(org)
        db.flush()
        db.add(User(organization_id=org.id, email="isolated@example.com", name="isolated", password_hash=hash_password("isolated-password")))
        db.commit()
    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"email": "isolated@example.com", "password": "isolated-password"})
    assert client.get("/api/manuals/tasks").json() == []
    assert client.get(f"/api/manuals/tasks/{task_id}").status_code == 404
    assert client.get(f"/api/manuals/assets/{asset['id']}/pdf").status_code == 404
    assert client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"], "request_id": "steal"}).status_code == 404
    assert client.post(f"/api/manuals/tasks/{task_id}/pause").status_code == 404
    assert client.post(f"/api/manuals/tasks/{task_id}/start").status_code == 404
    assert client.get(f"/api/manuals/tasks/{task_id}/pages/1?translated=true").status_code == 404


def test_queued_task_can_pause_and_start_without_losing_page_limit(client, monkeypatch):
    from app import worker
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("pause.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"],
                       "request_id": "pause-queued", "page_limit": 1}).json()[0]
    path = f"/api/manuals/tasks/{task['id']}"
    for _ in range(2):
        paused = client.post(path + "/pause")
        assert paused.status_code == 200 and paused.json()["state"] == "paused"
    assert worker.claim() is None
    for _ in range(2):
        started = client.post(path + "/start")
        assert started.status_code == 200 and started.json()["state"] == "queued"
    assert worker.run_once()
    result = client.get(path).json()
    assert result["state"] == "completed" and result["completed_pages"] == result["translation_pages"] == 1
    assert result["pages"] == 2
    assert client.post(path + "/start").status_code == 409
    assert client.post(path + "/pause").status_code == 409


def test_running_task_pause_saves_completed_pages_and_resumes(client, monkeypatch):
    from app import worker
    from app.modules import manual_pdf
    from app.models import Job
    pdf_fakes(monkeypatch)
    monkeypatch.setattr(manual_pdf, "inspect_pdf", lambda path: 3)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("pause-running.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"],
                       "request_id": "pause-running"}).json()[0]
    path = f"/api/manuals/tasks/{task['id']}"
    calls = []
    original = worker.translate
    def translate(*args):
        calls.append(1)
        if len(calls) == 2:
            paused = client.post(path + "/pause")
            assert paused.status_code == 200 and paused.json()["state"] == "pausing"
            assert client.post(path + "/pause").json()["state"] == "pausing"
            assert client.post(path + "/start").status_code == 409
        return original(*args)
    monkeypatch.setattr(worker, "translate", translate)
    assert worker.run_once()
    paused = client.get(path).json()
    assert paused["state"] == "paused" and paused["completed_pages"] == 2 and len(calls) == 2
    assert paused["error"] == "" and worker.claim() is None
    assert client.post(path + "/start").status_code == 200
    assert worker.run_once()
    finished = client.get(path).json()
    assert finished["state"] == "completed" and finished["completed_pages"] == 3
    assert finished["pages_data"][:2] == paused["pages_data"]
    assert len(calls) == 3
    with SessionLocal() as db:
        assert db.get(Job, task["id"]).attempt == 2


def test_pause_stops_ollama_batch_recovery_before_another_request(client, monkeypatch):
    import json
    from app import worker
    from app.config import settings
    from app.integrations import model_gateway
    from app.modules import manual_pdf
    pdf_fakes(monkeypatch)
    monkeypatch.setattr(settings, "model_provider", "ollama")
    monkeypatch.setattr(manual_pdf, "page_blocks", lambda path, index: [
        {"source": source, "bbox": [10, 10, 500, 100], "font_size": 12} for source in ("阅读灯", "车内灯")])
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("pause-batch.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"],
                       "request_id": "pause-batch"}).json()[0]
    calls = []
    def chat(*args, **kwargs):
        calls.append(1)
        assert client.post(f"/api/manuals/tasks/{task['id']}/pause").json()["state"] == "pausing"
        return json.dumps({"translations": {"0": "", "1": ""}}), {}
    monkeypatch.setattr(model_gateway, "ollama_chat", chat)
    assert worker.run_once()
    paused = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert paused["state"] == "paused" and paused["completed_pages"] == 0
    assert len(calls) == 1 and paused["error"] == ""


def test_model_error_after_pause_does_not_leave_task_stuck(client, monkeypatch):
    from app import worker
    from app.integrations.model_gateway import ModelError
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("pause-error.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"],
                       "request_id": "pause-error"}).json()[0]
    def translate(*args):
        client.post(f"/api/manuals/tasks/{task['id']}/pause")
        raise ModelError("model timeout")
    monkeypatch.setattr(worker, "translate", translate)
    assert worker.run_once()
    result = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert result["state"] == "paused" and result["error"] == ""


def test_expired_pausing_lease_is_finalized_and_stale_worker_cannot_write(client, monkeypatch):
    from app import worker
    from app.models import Job
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("pause-expired.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"],
                       "request_id": "pause-expired"}).json()[0]
    claim = worker.claim()
    assert client.post(f"/api/manuals/tasks/{task['id']}/pause").json()["state"] == "pausing"
    with SessionLocal() as db:
        db.get(Job, task["id"]).lease_until = 0
        db.commit()
    assert worker.claim() is None
    assert client.get(f"/api/manuals/tasks/{task['id']}").json()["state"] == "paused"
    assert client.post(f"/api/manuals/tasks/{task['id']}/start").status_code == 200
    next_claim = worker.claim()
    assert next_claim[1] != claim[1]
    with SessionLocal() as db:
        with pytest.raises(RuntimeError, match="租约"):
            worker.checkpoint(db, *claim, completed=100)


def test_viewer_cannot_start_or_pause_tasks(client, monkeypatch):
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("pause-viewer.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"],
                       "request_id": "pause-viewer"}).json()[0]
    with SessionLocal() as db:
        org = db.query(Organization).first()
        db.add(User(organization_id=org.id, email="queue-viewer@example.com", name="viewer", role="viewer",
                    password_hash=hash_password("viewer-password")))
        db.commit()
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"email": "queue-viewer@example.com", "password": "viewer-password"}).status_code == 200
    for action in ("start", "pause"):
        assert client.post(f"/api/manuals/tasks/{task['id']}/{action}").status_code == 403


@pytest.mark.parametrize("state", ["running", "paused", "pausing", "failed"])
def test_saved_translation_pages_are_visible_before_task_finishes(client, state):
    import pymupdf as pdf
    from app.models import Job, ManualAsset
    from app.manuals import asset_path
    from app.modules import manual_pdf
    with pdf.open() as document:
        for number in range(3):
            document.new_page(width=420, height=595).insert_text((40, 60), f"Original page {number + 1}")
        source = document.tobytes()
    login(client)
    uploaded = client.post("/api/manuals/uploads", files={"file": ("progressive.pdf", source)}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": uploaded["id"], "languages": ["英语"],
                       "request_id": "progressive-pages", "page_limit": 2}).json()[0]
    path = f"/api/manuals/tasks/{task['id']}"
    with SessionLocal() as db:
        asset = db.get(ManualAsset, uploaded["id"])
        blocks = manual_pdf.page_blocks(asset_path(asset), 0)
        for block in blocks:
            block["text"] = "Translated page one"
        record = {"page": 1, "blocks": blocks}
        job = db.get(Job, task["id"])
        job.status, job.completed, job.result = state, 1, {"pages": [record]}
        db.commit()
        expected = manual_pdf.translated_page_image(asset_path(asset), record)
    response = client.get(path + "/pages/1?translated=true")
    assert response.status_code == 200 and response.content == expected
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "private, no-store"
    assert client.get(path + "/pages/2?translated=true").status_code == 409
    assert client.get(path + "/pages/2").status_code == 200
    # Pages outside the selected range are available as original pages immediately.
    assert client.get(path + "/pages/3?translated=true").content == client.get(path + "/pages/3").content
    assert client.get(path + "/pages/0?translated=true").status_code == 422
    assert client.get(path + "/pages/4?translated=true").status_code == 422
    assert client.get(path + "/download").status_code == 409
    assert client.get(f"/api/manuals/assets/{uploaded['id']}/pdf").content == source
    with SessionLocal() as db:
        job = db.get(Job, task["id"])
        assert job.status == state and job.completed == 1 and job.result["pages"] == [record]


def test_real_pdf_parser_and_render_when_dependency_available(tmp_path):
    pdf = pytest.importorskip("pymupdf", reason="Local environment cannot download PyMuPDF; Docker installs requirements.txt")
    from app.modules import manual_pdf
    source = tmp_path / "source.pdf"
    output = tmp_path / "translation.pdf"
    with pdf.open() as document:
        page = document.new_page()
        page.insert_text((40, 60), "Welcome to the translation workspace.")
        document.save(source)
    assert manual_pdf.inspect_pdf(source) == 1
    blocks = manual_pdf.page_blocks(source, 0)
    assert "Welcome" in blocks[0]["source"]
    blocks[0]["text"] = "Translated text."
    issues = manual_pdf.render_translation(source, output, [{"page": 1, "blocks": blocks}], {"font": True, "textBox": True})
    assert issues == []
    with pdf.open(output) as document:
        assert document.page_count == 1
        assert "Translated text." in document[0].get_text()
    assert manual_pdf.page_image(output, 1).startswith(b"\x89PNG")


def test_numeric_differences_do_not_stop_pdf_and_survive_layout_adjustment(client, monkeypatch):
    from app import worker
    pdf_fakes(monkeypatch)
    login(client)
    monkeypatch.setattr(worker.settings, 'model_provider', 'ollama')
    sources = ['长按2秒', '短按此键2次']
    monkeypatch.setattr(worker.manual_pdf, 'page_blocks', lambda path, index: [
        {'source': sources[index], 'bbox': [10, 10, 500, 100], 'font_size': 12}])
    monkeypatch.setattr(worker, 'translate_batch', lambda batch, *a, **k: [
        {'长按2秒': 'Hold for 3 seconds.', '短按此键2次': 'Press this button twice.'}[s] for s in batch])
    asset = client.post('/api/manuals/uploads', files={'file': ('quantities.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={'asset_id': asset['id'], 'source_language': 'zh',
                       'languages': ['英语'], 'request_id': 'quantity-review'}).json()[0]
    assert worker.run_once()
    result = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert result['state'] == 'completed' and result['completed_pages'] == 2
    assert result['layout'] == 'warning' and result['layout_issue_count'] == 1
    assert [issue['type'] for issue in result['layout_issues']] == ['数字单位']
    assert result['layout_issues'][0]['retry_count'] == 0
    assert result['layout_issues'][0]['source'] == '长按2秒'
    assert result['layout_issues'][0]['machine'] == 'Hold for 3 seconds.'
    assert {issue['type'] for issue in result['quality_issues']} == {'数字单位'}
    assert all(issue['status'] == 'pending' for issue in result['quality_issues'])
    adjusted = client.post(f"/api/manuals/tasks/{task['id']}/layout", json={'font': True}).json()
    assert adjusted['layout_issues'] == result['layout_issues']
    assert adjusted['pages_data'] == result['pages_data']


def test_single_translation_defect_is_recorded_and_translation_continues(client, monkeypatch):
    from app import worker
    pdf_fakes(monkeypatch)
    login(client)
    monkeypatch.setattr(worker.settings, 'model_provider', 'ollama')
    def defective(batch, *args, on_defect=None, **kwargs):
        for source in batch:
            on_defect({'source': source, 'machine': '', 'reason': '模型返回空译文'})
        return list(batch)
    monkeypatch.setattr(worker, 'translate_batch', defective)
    asset = client.post('/api/manuals/uploads', files={'file': ('defect.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={'asset_id': asset['id'], 'source_language': 'zh',
                       'languages': ['英语'], 'request_id': 'single-defect'}).json()[0]
    assert worker.run_once()
    result = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert result['state'] == 'completed' and result['completed_pages'] == 2
    assert result['layout'] == 'warning'
    assert [issue['type'] for issue in result['layout_issues']] == ['译文']
    assert result['layout_issues'][0]['title'] == '译文为空或异常缩短，已保留原文'
    assert result['layout_issues'][0]['explanation'] == '模型返回空译文'
    adjusted = client.post(f"/api/manuals/tasks/{task['id']}/layout", json={'font': True}).json()
    assert [issue['type'] for issue in adjusted['layout_issues']] == ['译文']


def test_pdf_stops_after_five_consecutive_translation_defects(client, monkeypatch):
    from app import worker
    pdf_fakes(monkeypatch)
    login(client)
    monkeypatch.setattr(worker.settings, 'model_provider', 'ollama')
    sources = [f'第{index}段说明' for index in range(6)]
    monkeypatch.setattr(worker.manual_pdf, 'page_blocks', lambda path, index: [
        {'source': source, 'bbox': [10, 10, 500, 100], 'font_size': 12} for source in sources])
    def defective(batch, *args, on_defect=None, **kwargs):
        for source in batch:
            on_defect({'source': source, 'machine': '', 'reason': '模型返回空译文'})
        return list(batch)
    monkeypatch.setattr(worker, 'translate_batch', defective)
    asset = client.post('/api/manuals/uploads', files={'file': ('defects.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={'asset_id': asset['id'], 'source_language': 'zh',
                       'languages': ['英语'], 'request_id': 'consecutive-defects'}).json()[0]
    assert worker.run_once()
    result = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert result['state'] == 'failed'
    assert '连续 5 段' in result['error']
    assert result['completed_pages'] == 0
    defects = [issue for issue in result['layout_issues'] if issue['type'] == '译文']
    assert len(defects) == 5 and defects[-1]['page'] == 1


def test_reference_only_alignment_gap_is_reviewed_and_counted_in_api_metrics(client, monkeypatch):
    from app import manuals, worker
    from app.modules import manual_pdf
    pdf_fakes(monkeypatch)
    login(client)
    machine_sources = ["源文甲", "源文乙"]
    translations = {"源文甲": "Alpha instruction is complete.",
                    "源文乙": "Beta instruction is complete."}
    reference_texts = [translations["源文甲"], translations["源文乙"],
                       "A reference-only warning is present in this paragraph."]
    monkeypatch.setattr(manual_pdf, "inspect_pdf", lambda _path: 1)
    def page_blocks(path, _index):
        is_reference = Path(path).read_bytes() == b"%PDF-reference"
        texts = reference_texts if is_reference else machine_sources
        return [{"source": text, "bbox": [10, 10, 500, 100], "font_size": 12}
                for text in texts]
    monkeypatch.setattr(manual_pdf, "page_blocks", page_blocks)
    monkeypatch.setattr(worker, "translate", lambda source, *args, **kwargs: {
        "text": translations[source]})
    monkeypatch.setattr(manuals, "semantic_available", lambda: False)
    alignment_calls = []
    original_align = manuals.align_blocks
    def counted_align(machine, reference):
        alignment_calls.append((machine, reference))
        return original_align(machine, reference)
    monkeypatch.setattr(manuals, "align_blocks", counted_align)

    asset = client.post("/api/manuals/uploads", files={"file": ("paragraphs.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"],
                       "request_id": "reference-only-paragraph"}).json()[0]
    assert worker.run_once()
    reference = client.post(f"/api/manuals/tasks/{task['id']}/reference",
                            files={"file": ("reference.pdf", b"%PDF-reference")}).json()
    report = evaluate(client, task["id"], reference["id"])

    assert len(alignment_calls) == 1
    assert report["alignment"]["machine_segments"] == 2
    assert report["alignment"]["reference_segments"] == 3
    assert report["alignment"]["unmatched_reference"] == 1
    missing = next(issue for issue in report["issues"]
                   if issue["type"] == "未对齐" and issue["segment"] is None)
    assert missing["human"] == reference_texts[2]
    metrics = report["metrics"]
    assert metrics["machine_segments"] == 2 and metrics["total_segments"] == 3
    assert metrics["missing_segments"] == 1 and metrics["problem_segments"] == 1
    assert metrics["accuracy_segments"] == 66.7
    assert metrics["accuracy_segments_upper"] == 100.0
    assert metrics["pending_missing"] == 1 and metrics["accuracy_status"] == "provisional"
    reviewed = client.post(f"/api/manuals/tasks/{task['id']}/review", json={
        "evaluation_id": report["id"], "issue_id": missing["id"], "decision": "忽略"}).json()
    assert reviewed["metrics"]["total_segments"] == 2
    assert reviewed["metrics"]["missing_segments"] == 0
    assert reviewed["metrics"]["accuracy_segments"] == 100.0
    assert reviewed["metrics"]["accuracy_final"] is True


def test_reference_comparison_uses_meaning_review_not_paragraph_shape(client, monkeypatch):
    from app import manuals, worker
    from app.modules import manual_pdf
    pdf_fakes(monkeypatch)
    login(client)
    def page_blocks(path, index):
        reference = Path(path).read_bytes() == b"%PDF-reference"
        return [{"source": "Tap this key twice to open the tailgate." if reference else "欢迎来到翻译工作台。",
                 "bbox": [10, 10, 500, 100], "font_size": 12}]
    monkeypatch.setattr(manual_pdf, "page_blocks", page_blocks)
    monkeypatch.setattr(manuals, "semantic_available", lambda: True)
    monkeypatch.setattr(manuals, "semantic_issues", lambda blocks, **kwargs: [
        {"index": 0, "type": "语义差异", "explanation": "参考译文表示按两下打开尾门，机器译文意思不同。"}])
    asset = client.post("/api/manuals/uploads", files={"file": ("aligned.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"],
                       "request_id": "reference-alignment"}).json()[0]
    assert worker.run_once()
    reference = client.post(f"/api/manuals/tasks/{task['id']}/reference",
                            files={"file": ("reference.pdf", b"%PDF-reference")}).json()
    report = evaluate(client, task["id"], reference["id"])
    assert report["alignment"]["matched"] == 2 and report["alignment"]["coverage"] == 100.0
    assert report["reference_flagged"] == 2 and report["issues_truncated"] == 0
    assert [page["page"] for page in report["pages"]] == [1, 2]
    assert report["semantic_review"]["reviewed_pages"] == 2 and report["semantic_review"]["candidate_pages"] == 2
    issues = [issue for issue in report["issues"] if issue["type"] == "语义差异"]
    assert [issue["page"] for issue in issues] == [1, 2]
    assert issues[0]["machine"] == "Welcome to the translation workspace."
    assert issues[0]["human"] == "Tap this key twice to open the tailgate."
    assert report["score"] is None and report["method"].startswith("页级内容对齐")
    metrics = report["metrics"]
    assert metrics["total_segments"] == 2 and metrics["aligned_segments"] == 2
    assert metrics["unaligned_segments"] == 0 and metrics["confirmed"] == 0
    assert metrics["ignored"] == 0 and metrics["pending"] == 2
    assert metrics["provisional"] is True and metrics["accuracy_final"] is False
    assert metrics["accuracy_status"] == "provisional"
    assert metrics["accuracy"] == 0.0 and metrics["accuracy_upper"] == 100.0
    assert metrics["component_metrics"]["reference_text_similarity"]["status"] == "available"
    assert metrics["review_coverage"] == 0.0 and metrics["score"] == 98
    reviewed = client.post(f"/api/manuals/tasks/{task['id']}/review", json={
        "evaluation_id": report["id"], "issue_id": issues[0]["id"], "decision": "确认问题"}).json()
    assert reviewed["metrics"]["problem_segments"] == 2
    assert reviewed["metrics"]["accuracy"] == 0.0 and reviewed["metrics"]["pending"] == 1
    assert reviewed["metrics"]["provisional"] is True
    assert reviewed["metrics"]["score"] == 98 and reviewed["metrics"]["review_coverage"] == 50.0
    settled = client.post(f"/api/manuals/tasks/{task['id']}/review", json={
        "evaluation_id": report["id"], "issue_id": issues[1]["id"], "decision": "忽略"}).json()
    assert settled["metrics"]["accuracy"] == 50.0
    assert settled["metrics"]["pending"] == 0 and settled["metrics"]["provisional"] is False
    assert settled["metrics"]["accuracy_final"] is True
    assert settled["metrics"]["score"] == 99
    assert settled["metrics"]["review_coverage"] == 100.0


def test_reference_comparison_matches_shifted_reference_pages_by_content(client, monkeypatch):
    from app import worker
    from pathlib import Path as FilePath
    from app.modules import manual_pdf
    pdf_fakes(monkeypatch)
    login(client)
    reference_text = ["Copyright notice and legal information.",
                      "Welcome to the translation workspace.",
                      "Press the button twice to open the tailgate."]
    source_text = ["First page source", "Second page source"]

    def inspect_pdf(path):
        return 3 if FilePath(path).read_bytes() == b"%PDF-reference-shifted" else 2

    def page_blocks(path, index):
        if FilePath(path).read_bytes() == b"%PDF-reference-shifted":
            return [{"source": reference_text[index], "bbox": [10, 10, 500, 100], "font_size": 12}]
        return [{"source": source_text[index], "bbox": [10, 10, 500, 100], "font_size": 12}]

    monkeypatch.setattr(manual_pdf, "inspect_pdf", inspect_pdf)
    monkeypatch.setattr(manual_pdf, "page_blocks", page_blocks)
    translations = {"First page source": "Welcome to the translation workspace.",
                    "Second page source": "Press the button to open the tailgate."}
    monkeypatch.setattr(worker, "translate",
                        lambda source, *args: {"text": translations[source]})
    asset = client.post("/api/manuals/uploads", files={"file": ("shifted.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"],
                       "request_id": "shifted-reference"}).json()[0]
    assert worker.run_once()
    reference = client.post(f"/api/manuals/tasks/{task['id']}/reference",
                            files={"file": ("reference.pdf", b"%PDF-reference-shifted")}).json()
    assert reference["pages"] == 3
    report = evaluate(client, task["id"], reference["id"])
    assert [page["reference_page"] for page in report["pages"]] == [2, 3]
    assert report["page_alignment"]["matched_pages"] == 2
    assert report["page_alignment"]["reference_only_pages"] == [1]
    assert report["alignment"]["matched"] == 2 and report["alignment"]["coverage"] == 100.0
    assert report["similarity"] >= 96 and report["reference_flagged"] == 0
    assert report["metrics"]["accuracy"] == 100.0 and report["metrics"]["provisional"] is False


def test_reference_comparison_rejects_reference_without_text(client, monkeypatch):
    from app import worker
    from app.modules import manual_pdf
    pdf_fakes(monkeypatch)
    login(client)
    def page_blocks(path, index):
        if Path(path).read_bytes() == b"%PDF-reference":
            return []
        return [{"source": "欢迎来到翻译工作台。", "bbox": [10, 10, 500, 100], "font_size": 12}]
    monkeypatch.setattr(manual_pdf, "page_blocks", page_blocks)
    asset = client.post("/api/manuals/uploads", files={"file": ("scanned-reference.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "languages": ["英语"],
                       "request_id": "scanned-reference"}).json()[0]
    assert worker.run_once()
    reference = client.post(f"/api/manuals/tasks/{task['id']}/reference",
                            files={"file": ("reference.pdf", b"%PDF-reference")}).json()
    job = start_evaluation(client, task["id"], reference["id"])
    from app import worker
    assert worker.run_once()
    failed = client.get(f"/api/manuals/tasks/{task['id']}/evaluate/{job['id']}").json()
    assert failed["status"] == "failed" and "可复制文本" in failed["error"]


def test_pdf_output_failure_exposes_page_source_translation_and_reason(client, monkeypatch):
    from app import worker
    from app.integrations.model_gateway import ModelOutputError
    pdf_fakes(monkeypatch)
    login(client)
    monkeypatch.setattr(worker.settings, 'model_provider', 'ollama')
    def fail(*args, **kwargs):
        raise ModelOutputError('重试后输出仍无效', source='欢迎来到翻译工作台。', machine='W', reason='多字原文被缩短为单个字符')
    monkeypatch.setattr(worker, 'translate_batch', fail)
    asset = client.post('/api/manuals/uploads', files={'file': ('invalid.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={'asset_id': asset['id'], 'source_language': 'zh',
                       'languages': ['英语'], 'request_id': 'output-diagnostics'}).json()[0]
    assert worker.run_once()
    result = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert result['state'] == 'failed'
    assert '第 1 页' in result['error'] and '单个字符' in result['error']
    issue = result['layout_issues'][0]
    assert issue['page'] == 1 and issue['source'] == '欢迎来到翻译工作台。' and issue['machine'] == 'W'
    assert issue['explanation'] == '多字原文被缩短为单个字符'


def test_pdf_numeric_mismatch_is_reported_without_inline_repair(client, monkeypatch):
    from app import worker
    from app.modules import numeric_repair
    from app.models import Job
    pdf_fakes(monkeypatch)
    login(client)
    monkeypatch.setattr(worker.settings, 'model_provider', 'ollama')
    monkeypatch.setattr(worker.manual_pdf, 'page_blocks', lambda path, index: [
        {'source': '长按2秒', 'bbox': [10, 10, 500, 100], 'font_size': 12}])
    monkeypatch.setattr(worker, 'translate_batch', lambda batch, *a, **k: ['Hold for 3 seconds.'] * len(batch))
    calls = []
    monkeypatch.setattr(numeric_repair, 'review_json', lambda *args, **kwargs: calls.append(1))
    asset = client.post('/api/manuals/uploads', files={'file': ('repaired.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={'asset_id': asset['id'], 'source_language': 'zh',
                       'languages': ['英语'], 'request_id': 'numeric-repaired'}).json()[0]
    assert worker.run_once()
    result = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert result['state'] == 'completed' and result['layout'] == 'warning'
    assert any(issue['type'] == '数字单位' for issue in result['layout_issues'])
    assert calls == []  # Phase 1 never repairs during first translation.
    assert all(page['blocks'][0]['text'] == 'Hold for 3 seconds.' for page in result['pages_data'])
    issue = next(item for item in result['quality_issues'] if item['type'] == '数字单位')
    assert issue['status'] == 'pending' and issue['machine'] == 'Hold for 3 seconds.'
    with SessionLocal() as db:
        assert 'numeric_review' not in db.get(Job, task['id']).result['pages'][0]['blocks'][0]
    adjusted = client.post(f"/api/manuals/tasks/{task['id']}/layout", json={'font': True}).json()
    assert adjusted['layout_issue_count'] >= 1 and adjusted['pages_data'] == result['pages_data']


def test_historical_equivalent_quantity_notice_is_hidden_in_list_and_details(client, monkeypatch):
    from app.models import Job
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post('/api/manuals/uploads', files={'file': ('legacy.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={'asset_id': asset['id'], 'languages': ['英语'],
                       'request_id': 'legacy-equivalent'}).json()[0]
    old = {'id': 'numeric-1-0', 'page': 1, 'type': '数字表达', 'severity': '提示',
           'title': '数量表达差异（归一化一致，已放行）', 'explanation': 'old',
           'source': '按2次', 'machine': 'Press twice.', 'human': ''}
    with SessionLocal() as db:
        job = db.get(Job, task['id'])
        job.status = 'succeeded'
        job.result = {'layout_issues': [old]}
        db.commit()
    assert client.get(f"/api/manuals/tasks/{task['id']}").json()['layout_issues'] == []
    assert client.get('/api/manuals/tasks').json()[0]['layout_issue_count'] == 0
    with SessionLocal() as db:
        assert db.get(Job, task['id']).result['layout_issues'] == [old]


def test_evaluation_runs_as_a_reusable_background_job(client, monkeypatch):
    from app import worker
    from app.models import Job
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post('/api/manuals/uploads', files={'file': ('async-eval.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={'asset_id': asset['id'], 'languages': ['英语'],
                       'request_id': 'async-eval'}).json()[0]
    assert worker.run_once()
    job = start_evaluation(client, task['id'])
    assert job['status'] == 'queued' and job['progress'] == 0
    # A second click while the evaluation is queued reuses the same job.
    assert start_evaluation(client, task['id'])['id'] == job['id']
    assert client.get(f"/api/manuals/tasks/{task['id']}").json()['evaluations'] == []
    report = finish_evaluation(client, task['id'], job)
    assert report['reference_id'] is None and report['issues'] == []
    assert report['metrics']['accuracy_status'] == 'no_reference'
    assert report['metrics']['accuracy'] is None and report['metrics']['accuracy_final'] is False
    status = client.get(f"/api/manuals/tasks/{task['id']}/evaluate/{job['id']}").json()
    assert status['status'] == 'succeeded' and status['progress'] == 100
    assert status['evaluation']['id'] == report['id']
    assert len(client.get(f"/api/manuals/tasks/{task['id']}").json()['evaluations']) == 1
    # Once finished, a new request creates a new evaluation version.
    assert start_evaluation(client, task['id'])['id'] != job['id']
    with SessionLocal() as db:
        assert db.get(Job, job['id']).payload['task_id'] == task['id']


def test_evaluation_without_reference_id_uses_latest_task_reference(client, monkeypatch):
    from app import worker
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post('/api/manuals/uploads', files={'file': ('auto-reference.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={'asset_id': asset['id'], 'languages': ['英语'],
                       'request_id': 'auto-reference'}).json()[0]
    assert worker.run_once()
    reference = client.post(f"/api/manuals/tasks/{task['id']}/reference",
                            files={'file': ('reference.pdf', b'%PDF-reference')}).json()
    job = start_evaluation(client, task['id'])
    report = finish_evaluation(client, task['id'], job)
    assert report['reference_id'] == reference['id']


def test_structured_pdf_context_cache_and_provenance_survive_resume(client, monkeypatch, caplog):
    import pymupdf as pdf
    from app import worker
    from app.integrations.model_gateway import ModelError
    caplog.set_level(logging.INFO, logger="app.worker")
    monkeypatch.setattr(worker.settings, 'model_provider', 'ollama')
    with pdf.open() as document:
        for index, heading in enumerate(('座椅加热', '后视镜加热'), 1):
            page = document.new_page(width=420, height=595)
            page.insert_text((40, 90), heading, fontname='china-s', fontsize=16)
            page.insert_text((40, 140), '再次按下即可关闭。', fontname='china-s', fontsize=10)
            page.insert_text((200, 580), str(index), fontsize=10)
        source = document.tobytes()
    seen = []
    rag_queries = []
    monkeypatch.setattr(worker, 'search', lambda _db, _org, query, *args, **kwargs:
                        rag_queries.append(query) or [])
    fail = True
    def batch(sources, *args, contexts=None, **kwargs):
        nonlocal fail
        seen.extend(zip(sources, contexts))
        if any(c['section'] == '后视镜加热' for c in contexts) and fail:
            fail = False
            raise ModelError('temporary model failure')
        return [('Seat heating' if s == '座椅加热' else 'Mirror heating') if c['role'] == 'heading'
                else 'Press again to turn off ' + ('seat heating.' if c['section'] == '座椅加热' else 'mirror heating.')
                for s, c in zip(sources, contexts)]
    monkeypatch.setattr(worker, 'translate_batch', batch)
    login(client)
    asset = client.post('/api/manuals/uploads', files={'file': ('context.pdf', source)}).json()
    task = client.post('/api/manuals/tasks', json={'asset_id': asset['id'], 'source_language': 'zh',
                       'languages': ['英语'], 'request_id': 'structured-resume'}).json()[0]
    assert worker.run_once()
    partial = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert partial['state'] == 'failed' and partial['completed_pages'] == 1
    first_page = partial['pages_data'][0]
    assert first_page['structure']['coverage']['status'] == 'passed'
    assert first_page['structure']['coverage']['original_count'] == 3
    assert client.post(f"/api/manuals/tasks/{task['id']}/retry").status_code == 200
    assert worker.run_once()
    result = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert result['state'] == 'completed', result['error']
    assert result['pages_data'][0] == first_page
    repeated = [b for page in result['pages_data'] for b in page['blocks'] if b['source'] == '再次按下即可关闭。']
    assert [b['text'] for b in repeated] == ['Press again to turn off seat heating.', 'Press again to turn off mirror heating.']
    assert all(b['source_ids'] and b['original_blocks'] for b in repeated)
    assert sum(s == '再次按下即可关闭。' and c['section'] == '座椅加热' for s, c in seen) == 1
    assert any('Section: 座椅加热' in query and 'Source: 座椅加热' in query
               for query in rag_queries)
    audits = [record.args for record in caplog.records
              if record.name == "app.worker" and record.msg == "RAG query audit=%s"]
    assert len(audits) == len(rag_queries)
    assert all(audit["task_id"] == task["id"] for audit in audits)
    assert [audit["query_chars"] for audit in audits] == [len(query) for query in rag_queries]
    assert all(audit["query_mode"] == "batch" and audit["source_count"] == 2
               for audit in audits)
    assert all("section" in audit["context_sources"] for audit in audits)
    assert not any(secret in repr(audits) for secret in (
        "座椅加热", "后视镜加热", "再次按下即可关闭。"))
    assert not any(s in ('1', '2') for s, _ in seen)
    assert client.get(f"/api/manuals/tasks/{task['id']}/pages/1?translated=true").status_code == 200


@pytest.mark.parametrize('previous_source,expect_candidate', [
    ('松开制动踏板后，车辆可能短暂', True),
    ('松开制动踏板后，车辆可能短暂。', False),
])
def test_cross_page_candidates_are_saved_without_changing_page_translation(
        client, monkeypatch, previous_source, expect_candidate):
    from app import worker
    from app.modules import manual_pdf
    from app.modules.document_structure import build_units

    pdf_fakes(monkeypatch)
    monkeypatch.setattr(manual_pdf, 'recurring_margins', lambda *args, **kwargs: {})
    originals = [
        [{'id': 'p1-body', 'page': 1, 'source': previous_source, 'bbox': [40, 120, 300, 134],
          'font_size': 10, 'bold': False, 'color': '#000000', 'rotation': 0}],
        [{'id': 'p2-body', 'page': 2, 'source': '继续滑行。', 'bbox': [40, 90, 180, 104],
          'font_size': 10, 'bold': False, 'color': '#000000', 'rotation': 0}],
    ]

    def page_blocks(path, index, margins=None):
        return build_units(originals[index], index + 1, 595)

    rendered = []
    def render(source, destination, pages, options=None, heartbeat=None):
        if heartbeat:
            heartbeat()
        rendered.extend(pages)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b'%PDF-test-output')
        return []

    translations = []
    def translate(source, *args, **kwargs):
        translations.append(source)
        return {'text': f'translated<{source}>'}

    monkeypatch.setattr(manual_pdf, 'page_blocks', page_blocks)
    monkeypatch.setattr(manual_pdf, 'render_translation', render)
    monkeypatch.setattr(worker, 'translate', translate)
    login(client)
    asset = client.post('/api/manuals/uploads', files={'file': ('cross-page.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={
        'asset_id': asset['id'], 'source_language': 'zh', 'languages': ['英语'],
        'request_id': f'cross-page-{expect_candidate}',
    }).json()[0]

    assert worker.run_once()
    result = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert result['state'] == 'completed', result['error']
    pages = result['pages_data']
    assert [block['source'] for page in pages for block in page['blocks']] == [previous_source, '继续滑行。']
    assert [block['text'] for page in pages for block in page['blocks']] == [
        f'translated<{previous_source}>', 'translated<继续滑行。>'
    ]
    assert translations == [previous_source, '继续滑行。']
    assert [block['source'] for page in rendered for block in page['blocks']] == [previous_source, '继续滑行。']
    candidates = pages[1].get('cross_page_candidates', [])
    assert bool(candidates) is expect_candidate, pages
    if expect_candidate:
        candidate = candidates[0]
        assert candidate['status'] == 'candidate_requires_semantic_confirmation'
        assert candidate['source'] == f'{previous_source}\n继续滑行。'
        assert [member['page'] for member in candidate['members']] == [1, 2]
        assert [member['source_ids'] for member in candidate['members']] == [['p1-body'], ['p2-body']]
    else:
        assert not candidates


@pytest.mark.parametrize('continues', [True, False, 'model_error'])
def test_cross_page_joint_translation_maps_to_original_page_units_or_falls_back(
        client, monkeypatch, continues):
    from app import worker
    from app.config import settings
    from app.modules import manual_pdf
    from app.modules.document_structure import build_units

    monkeypatch.setattr(settings, 'model_provider', 'responses')
    pdf_fakes(monkeypatch)
    monkeypatch.setattr(manual_pdf, 'recurring_margins', lambda *args, **kwargs: {})
    originals = [
        [{'id': 'p1-body', 'page': 1, 'source': '松开制动踏板后，车辆可能短暂', 'bbox': [40, 120, 300, 134],
          'font_size': 10, 'bold': False, 'color': '#000000', 'rotation': 0}],
        [{'id': 'p2-body', 'page': 2, 'source': '继续滑行。', 'bbox': [40, 90, 180, 104],
          'font_size': 10, 'bold': False, 'color': '#000000', 'rotation': 0}],
    ]
    def page_blocks(path, index, margins=None):
        return build_units(originals[index], index + 1, 595)

    translation_calls, joint_calls, rendered = [], [], []
    def translate(source, *args, **kwargs):
        translation_calls.append(source)
        return {'text': f'local<{source}>'}

    def translate_cross_page(members, *args):
        joint_calls.append([(member['segment_id'], member['source']) for member in members])
        if continues == 'model_error':
            raise worker.ModelError('temporary model failure')
        return {
            'continues': continues,
            'reason': '续页片段在语法和语义上构成同一句。' if continues else '两段内容可以独立成立。',
            'translations': {
                'p1-u-p1-body': 'After releasing the brake pedal, the vehicle',
                'p2-u-p2-body': 'may continue moving briefly.',
            },
        }

    def render(source, destination, pages, options=None, heartbeat=None):
        if heartbeat:
            heartbeat()
        rendered.extend(pages)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b'%PDF-test-output')
        return []

    monkeypatch.setattr(manual_pdf, 'page_blocks', page_blocks)
    monkeypatch.setattr(manual_pdf, 'render_translation', render)
    monkeypatch.setattr(worker, 'translate', translate)
    monkeypatch.setattr(worker, 'translate_cross_page_candidate', translate_cross_page)
    login(client)
    asset = client.post('/api/manuals/uploads', files={'file': ('cross-page-joint.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={
        'asset_id': asset['id'], 'source_language': 'zh', 'languages': ['英语'],
        'request_id': f'cross-page-joint-{continues}',
    }).json()[0]

    assert worker.run_once()
    result = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert result['state'] == 'completed', result['error']
    pages = result['pages_data']
    assert [block['source_ids'] for page in pages for block in page['blocks']] == [['p1-body'], ['p2-body']]
    assert len(joint_calls) == 1
    candidate = pages[1]['cross_page_candidates'][0]
    if continues is True:
        expected = ['After releasing the brake pedal, the vehicle', 'may continue moving briefly.']
        assert candidate['status'] == 'model_classified_continuation'
        assert candidate['translation_mode'] == 'joint_by_segment_id'
        assert candidate['model_decision_reason'] == '续页片段在语法和语义上构成同一句。'
        assert translation_calls == ['松开制动踏板后，车辆可能短暂']
    else:
        expected = [f'local<{source}>' for source in ('松开制动踏板后，车辆可能短暂', '继续滑行。')]
        assert candidate['status'] == ('model_classified_separate_content' if continues is False
                                       else 'model_decision_failed')
        assert translation_calls == ['松开制动踏板后，车辆可能短暂', '继续滑行。']
    assert [block['text'] for page in pages for block in page['blocks']] == expected
    assert [block['text'] for page in rendered for block in page['blocks']] == expected


def test_cross_page_retry_keeps_previous_page_unchanged_until_both_pages_checkpoint(client, monkeypatch):
    from app import worker
    from app.config import settings
    from app.modules import manual_pdf
    from app.modules.document_structure import build_units

    monkeypatch.setattr(settings, 'model_provider', 'responses')
    pdf_fakes(monkeypatch)
    monkeypatch.setattr(manual_pdf, 'recurring_margins', lambda *args, **kwargs: {})
    originals = [
        [{'id': 'p1-body', 'page': 1, 'source': '松开制动踏板后，车辆可能短暂', 'bbox': [40, 120, 300, 134],
          'font_size': 10, 'bold': False, 'color': '#000000', 'rotation': 0}],
        [{'id': 'p2-body', 'page': 2, 'source': '继续滑行。', 'bbox': [40, 90, 180, 104],
          'font_size': 10, 'bold': False, 'color': '#000000', 'rotation': 0},
         {'id': 'p2-extra', 'page': 2, 'source': '随后检查制动系统。', 'bbox': [40, 150, 220, 164],
          'font_size': 10, 'bold': False, 'color': '#000000', 'rotation': 0}],
    ]
    def page_blocks(path, index, margins=None):
        return build_units(originals[index], index + 1, 595)

    fail_once = [True]
    translation_calls, joint_calls = [], []
    def translate(source, *args, **kwargs):
        translation_calls.append(source)
        if source == '随后检查制动系统。' and fail_once[0]:
            fail_once[0] = False
            raise RuntimeError('temporary translation failure')
        return {'text': f'local<{source}>'}

    def translate_joint(members, *args):
        joint_calls.append([member['segment_id'] for member in members])
        return {'continues': True, 'reason': '第二片段承接前页句子。',
                'translations': {'p1-u-p1-body': 'After releasing the brake pedal, the vehicle',
                                'p2-u-p2-body': 'may continue moving briefly.'}}

    monkeypatch.setattr(manual_pdf, 'page_blocks', page_blocks)
    monkeypatch.setattr(worker, 'translate', translate)
    monkeypatch.setattr(worker, 'translate_cross_page_candidate', translate_joint)
    login(client)
    asset = client.post('/api/manuals/uploads', files={'file': ('cross-page-retry.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={
        'asset_id': asset['id'], 'source_language': 'zh', 'languages': ['英语'],
        'request_id': 'cross-page-before-checkpoint',
    }).json()[0]

    assert worker.run_once()
    failed = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert failed['state'] == 'failed' and failed['completed_pages'] == 1
    assert len(failed['pages_data']) == 1
    assert failed['pages_data'][0]['blocks'][0]['text'] == 'local<松开制动踏板后，车辆可能短暂>'
    assert 'cross_page_candidates' not in failed['pages_data'][0]
    assert joint_calls == [['p1-u-p1-body', 'p2-u-p2-body']]

    assert client.post(f"/api/manuals/tasks/{task['id']}/retry").status_code == 200
    assert worker.run_once()
    completed = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert completed['state'] == 'completed' and completed['completed_pages'] == 2
    assert [block['text'] for page in completed['pages_data'] for block in page['blocks']] == [
        'After releasing the brake pedal, the vehicle', 'may continue moving briefly.',
        'local<随后检查制动系统。>',
    ]
    assert len(joint_calls) == 2
    assert translation_calls.count('松开制动踏板后，车辆可能短暂') == 1


def test_cross_page_checkpoint_survives_render_failure_without_retranslation(client, monkeypatch):
    from app import worker
    from app.config import settings
    from app.modules import manual_pdf
    from app.modules.document_structure import build_units

    monkeypatch.setattr(settings, 'model_provider', 'responses')
    pdf_fakes(monkeypatch)
    monkeypatch.setattr(manual_pdf, 'recurring_margins', lambda *args, **kwargs: {})
    originals = [
        [{'id': 'p1-body', 'page': 1, 'source': '松开制动踏板后，车辆可能短暂', 'bbox': [40, 120, 300, 134],
          'font_size': 10, 'bold': False, 'color': '#000000', 'rotation': 0}],
        [{'id': 'p2-body', 'page': 2, 'source': '继续滑行。', 'bbox': [40, 90, 180, 104],
          'font_size': 10, 'bold': False, 'color': '#000000', 'rotation': 0}],
    ]
    def page_blocks(path, index, margins=None):
        return build_units(originals[index], index + 1, 595)

    translation_calls, joint_calls, render_calls = [], [], [0]
    def translate(source, *args, **kwargs):
        translation_calls.append(source)
        return {'text': f'local<{source}>'}

    def translate_joint(members, *args):
        joint_calls.append([member['segment_id'] for member in members])
        return {'continues': True, 'reason': '第二片段承接前页句子。',
                'translations': {'p1-u-p1-body': 'After releasing the brake pedal, the vehicle',
                                'p2-u-p2-body': 'may continue moving briefly.'}}

    def render(source, destination, pages, options=None, heartbeat=None):
        if heartbeat:
            heartbeat()
        render_calls[0] += 1
        if render_calls[0] == 1:
            raise RuntimeError('temporary render failure')
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b'%PDF-test-output')
        return []

    monkeypatch.setattr(manual_pdf, 'page_blocks', page_blocks)
    monkeypatch.setattr(manual_pdf, 'render_translation', render)
    monkeypatch.setattr(worker, 'translate', translate)
    monkeypatch.setattr(worker, 'translate_cross_page_candidate', translate_joint)
    login(client)
    asset = client.post('/api/manuals/uploads', files={'file': ('cross-page-checkpoint.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={
        'asset_id': asset['id'], 'source_language': 'zh', 'languages': ['英语'],
        'request_id': 'cross-page-render-checkpoint',
    }).json()[0]

    assert worker.run_once()
    failed = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert failed['state'] == 'failed' and failed['completed_pages'] == 2
    saved_pages = failed['pages_data']
    assert [block['text'] for page in saved_pages for block in page['blocks']] == [
        'After releasing the brake pedal, the vehicle', 'may continue moving briefly.',
    ]
    assert saved_pages[1]['cross_page_candidates'][0]['status'] == 'model_classified_continuation'

    assert client.post(f"/api/manuals/tasks/{task['id']}/retry").status_code == 200
    assert worker.run_once()
    completed = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert completed['state'] == 'completed' and completed['pages_data'] == saved_pages
    assert len(joint_calls) == 1 and translation_calls == ['松开制动踏板后，车辆可能短暂']
    assert render_calls[0] == 2


def test_confident_ocr_units_translate_and_survive_page_retry(client, monkeypatch):
    from app import worker
    from app.integrations.model_gateway import ModelOutputError
    from app.modules import manual_pdf
    from app.modules.document_structure import attach_context, build_units

    pdf_fakes(monkeypatch)
    monkeypatch.setattr(manual_pdf, "recurring_margins", lambda *args, **kwargs: {})
    high_source, low_source, next_source = "图示中控开关", "低置信度标签", "第二页正文"
    calls, first_result = [], []
    should_fail = True

    def unit(identifier, source, page, y, disposition, confidence=None):
        original = {"id": identifier, "page": page, "page_height": 595, "source": source,
                    "bbox": [40, y, 180, y + 12], "font_size": 10, "color": "#000000",
                    "bold": False, "rotation": 0, "spans": [], "disposition": disposition}
        if confidence is not None:
            original.update(ocr_only=True, ocr_evidence=[{"engine": "aliyun_docmind_vlm", "language": "auto",
                              "confidence": confidence, "text": source, "bbox": original["bbox"], "duplicate": False}])
        return attach_context(build_units([original], page, 595))

    def page_blocks(path, index, margins=None):
        if index == 0:
            return unit("ocr-high", high_source, 1, 100, "translate", 92) + unit(
                "ocr-low", low_source, 1, 140, "preserve", 55)
        return [{"source": next_source, "bbox": [40, 100, 180, 112], "font_size": 10}]

    def translate(source, *args, **kwargs):
        calls.append(source)
        if source == next_source and should_fail:
            raise ModelOutputError("temporary failure")
        return {"text": "Translated OCR label" if source == high_source else "Translated next page"}

    def retry_translation(*args, **kwargs):
        nonlocal should_fail
        if should_fail:
            should_fail = False
            raise ModelOutputError("temporary failure")
        return "Translated next page", None

    def render(source, destination, pages, options=None, heartbeat=None):
        if heartbeat:
            heartbeat()
        first_result.extend(pages[0]["blocks"])
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"%PDF-test-output")
        return []

    monkeypatch.setattr(manual_pdf, "page_blocks", page_blocks)
    monkeypatch.setattr(manual_pdf, "render_translation", render)
    monkeypatch.setattr(worker, "translate", translate)
    monkeypatch.setattr(worker, "retry_translation", retry_translation)
    login(client)
    asset = client.post("/api/manuals/uploads", files={"file": ("ocr.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={"asset_id": asset["id"], "source_language": "zh",
                       "languages": ["英语"], "request_id": "ocr-page-retry"}).json()[0]

    assert worker.run_once()
    failed = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert failed["state"] == "failed" and failed["completed_pages"] == 1
    assert [block["text"] for block in failed["pages_data"][0]["blocks"]] == ["Translated OCR label", low_source]
    assert client.post(f"/api/manuals/tasks/{task['id']}/retry").status_code == 200
    assert worker.run_once()

    completed = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert completed["state"] == "completed"
    assert calls.count(high_source) == 1 and low_source not in calls
    assert first_result[0]["text"] == "Translated OCR label"


def test_pdf_worker_prefers_approved_memory_and_persists_rag_audit(client, monkeypatch):
    from app import worker

    pdf_fakes(monkeypatch)
    login(client)
    project = client.post("/api/projects", json={
        "name": "记忆优先级测试", "source_language": "zh", "target_language": "en",
        "domain": "汽车说明书",
    }).json()
    source = "已确认记忆优先级的测试原文"
    translated = client.post("/api/translate", json={
        "name": "记忆来源", "source": source, "project_id": project["id"],
    }).json()
    edited = client.patch(f"/api/segments/{translated['segment_id']}", json={
        "text": "Approved memory translation", "expected_revision": 1,
    })
    assert edited.status_code == 200, edited.text
    assert client.post(f"/api/segments/{translated['segment_id']}/approve").status_code == 200

    from app.modules import manual_pdf
    monkeypatch.setattr(manual_pdf, "page_blocks", lambda _path, index, **_kwargs: [
        {"source": source, "bbox": [10, 10, 500, 100], "font_size": 12}
    ] if index == 0 else [])
    reference = {"chunk_id": "rag-chunk", "document_id": "rag-document", "title": "Reference",
                "position": 7, "pages": [7], "chapter_path": ["Test"],
                "scores": {"reranker": 0.91}, "content": "RAG evidence"}
    queries = []
    def fake_search(_db, _organization_id, query, _domain="", limit=5, metadata=None,
                    query_expander=None):
        queries.append((query, metadata))
        return [reference][:limit]
    monkeypatch.setattr(worker, "search", fake_search)
    monkeypatch.setattr(worker, "translate", lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("approved memory must bypass model translation")))

    asset = client.post("/api/manuals/uploads", files={"file": ("memory.pdf", b"%PDF-test")}).json()
    task = client.post("/api/manuals/tasks", json={
        "asset_id": asset["id"], "source_language": "zh", "languages": ["英语"],
        "request_id": "memory-precedence-worker",
    }).json()[0]
    assert worker.run_once()

    result = client.get(f"/api/manuals/tasks/{task['id']}").json()
    block = result["pages_data"][0]["blocks"][0]
    assert block["text"] == "Approved memory translation"
    assert block["references"] == [{key: reference[key] for key in (
        "chunk_id", "document_id", "title", "position", "pages", "chapter_path", "scores")}]
    assert block["translation_provenance"]["provider"] == "approved_translation_memory"
    assert block["translation_provenance"]["rag_precedence_conflict"] is True
    assert queries[0][0] == f"Source: {source}"
    assert queries[0][1]["language"] == "en"


def test_reference_metadata_infers_from_filename(client, tmp_path):
    import pymupdf as pdf

    source = tmp_path / "source.pdf"
    with pdf.open() as document:
        document.new_page(width=300, height=200).insert_text((20, 40), "manual")
        document.save(source)
    login(client)
    original = client.post("/api/manuals/uploads", files={
        "file": ("N51as_E01增程（中文）使用说明书20260911.pdf", source.read_bytes())})
    assert original.status_code == 201, original.text

    response = client.post("/api/manuals/reference-metadata", json={"filenames": [
        "N51as_E01增程（英语）使用说明书20260911.pdf",
        "N51as_E01增程（希腊语）使用说明书20260911.pdf",
    ]})

    assert response.status_code == 200, response.text
    items = response.json()
    assert items[0]["product"] == "N51as_E01"
    assert items[0]["version"] == "增程"
    assert items[0]["language"] == "英语"
    assert items[0]["suggested_original_id"] == original.json()["id"]
    assert items[1]["language"] == "希腊语"


def test_knowledge_batch_upload_infers_metadata_and_queues_indexing(client, tmp_path, monkeypatch):
    import pymupdf as pdf
    from app.config import settings

    monkeypatch.setattr(settings, "rag_source_dir", str(tmp_path / "rag"))

    source = tmp_path / "manual.pdf"
    with pdf.open() as document:
        document.new_page(width=300, height=200).insert_text((20, 40), "manual")
        document.save(source)
    login(client)
    response = client.post("/api/knowledge/batch-upload", files=[(
        "files", ("B30X-E05英文使用说明书燃油版20260203.pdf", source.read_bytes(), "application/pdf"))])

    assert response.status_code == 201, response.text
    batch = response.json()
    assert batch["status"] == "queued"
    item = batch["files"][0]
    assert item["metadata"]["product"] == "B30X-E05"
    assert item["metadata"]["version"] == "燃油版"
    assert item["metadata"]["language"] == "en"
    assert item["metadata"]["document_date"] == "20260203"
    assert item["status"] == "pending"


def test_reference_upload_infers_metadata_without_form(client, tmp_path):
    import pymupdf as pdf

    source = tmp_path / "reference.pdf"
    with pdf.open() as document:
        document.new_page(width=300, height=200).insert_text((20, 40), "reference")
        document.save(source)
    login(client)
    response = client.post("/api/manuals/references", files={
        "file": ("N80KS-E02西班牙语20260922.pdf", source.read_bytes(), "application/pdf")})

    assert response.status_code == 201, response.text
    asset = response.json()
    assert asset["product"] == "N80KS-E02"
    assert asset["language"] == "西班牙语"
    assert asset["version"] == "未标注"
    assert asset["original_id"] == ""
    assert asset["kind"] == "reference"
    listed = client.get("/api/manuals/references").json()
    assert any(item["id"] == asset["id"] and item["kind"] == "reference" for item in listed)


def test_semantic_sampling_is_a_separate_job_that_never_blocks_download(client, monkeypatch):
    from sqlalchemy import select
    from app import worker
    from app.models import Job
    pdf_fakes(monkeypatch)
    login(client)
    asset = client.post('/api/manuals/uploads', files={'file': ('sample.pdf', b'%PDF-test')}).json()
    task = client.post('/api/manuals/tasks', json={'asset_id': asset['id'], 'source_language': 'zh',
                       'languages': ['英语'], 'request_id': 'semantic-sample'}).json()[0]
    assert worker.run_once()
    result = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert result['state'] == 'completed'
    with SessionLocal() as db:
        sample = db.scalar(select(Job).where(Job.kind == 'semantic_sampling',
                                             Job.idempotency_key == f"semantic-sample:{task['id']}"))
        assert sample is not None and sample.status == 'queued'
    # The finished PDF is downloadable while semantic sampling is still queued.
    assert client.get(f"/api/manuals/tasks/{task['id']}/download").status_code == 200
    assert worker.run_once()  # demo provider: the read-only job is skipped without touching pages
    after = client.get(f"/api/manuals/tasks/{task['id']}").json()
    assert after['state'] == 'completed' and after['pages_data'] == result['pages_data']
    assert after['semantic_sampling']['status'] == 'succeeded'
