from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.config import settings
from app.db import Base, SessionLocal, engine
from app.main import app
from app.models import Organization, User, uid


@pytest.fixture
def client():
    Base.metadata.drop_all(engine)
    with TestClient(app) as test_client:
        yield test_client


def test_scan_timestamp_round_trips_exactly_through_batch_api(tmp_path, monkeypatch, client):
    source = tmp_path / "B30X_E12巴西版用户手册混动车型20260924.pdf"
    source.write_bytes(b"sample PDF bytes")
    monkeypatch.setattr(settings, "rag_source_dir", str(tmp_path))

    with SessionLocal() as db:
        organization = db.query(Organization).first()
        db.add(User(organization_id=organization.id, email="editor@example.com", name="编辑",
                    role="admin", password_hash=hash_password("editor-password-12345")))
        db.commit()
    login = client.post("/api/auth/login", json={"email": "editor@example.com",
                                                   "password": "editor-password-12345"})
    assert login.status_code == 200

    scan = client.post("/api/knowledge/source-scan")
    assert scan.status_code == 200, scan.text
    item = scan.json()["items"][0]
    expected_timestamp = source.stat().st_mtime_ns
    assert item["modified_ns"] == str(expected_timestamp)
    assert expected_timestamp > 2**53

    batch = client.post("/api/knowledge/source-batches", json={
        "request_id": "timestamp-round-trip",
        "files": [item],
    })
    assert batch.status_code == 201, batch.text
    assert batch.json()["files"][0]["modified_ns"] == expected_timestamp


@pytest.mark.parametrize("filename, product, version, language", [
    ("N51as_E01增程（中文）使用说明书20260911.pdf", "N51as_E01", "增程", "zh"),
    ("N51as_E01增程（英语）使用说明书20260911.pdf", "N51as_E01", "增程", "en"),
    ("N51as_E01增程（希腊语）使用说明书20260911.pdf", "N51as_E01", "增程", "el"),
    ("N80KS-E02西班牙语20260922.pdf", "N80KS-E02", "", "es"),
    ("B30X_E12巴西版用户手册混动车型20260924.pdf", "B30X_E12", "混动车型", "pt-BR"),
])
def test_infer_filename_metadata_for_uploaded_manuals(filename, product, version, language):
    from app.modules.rag_source_scan import infer_filename_metadata

    meta = infer_filename_metadata(filename)

    assert (meta["product"], meta["version"], meta["language"]) == (product, version, language)


def test_infer_filename_keeps_version_wording_from_filename():
    from app.modules.rag_source_scan import infer_filename_metadata

    meta = infer_filename_metadata("B30X-E05英文使用说明书燃油版20260203.pdf")

    assert meta["product"] == "B30X-E05"
    assert meta["version"] == "燃油版"
    assert meta["language"] == "en"
    assert meta["document_date"] == "20260203"
