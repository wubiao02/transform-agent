from io import BytesIO

import pytest

from app.config import settings
from app.integrations.rag_storage import RAGDocumentStorage, RAGStorageError


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.calls = []

    def put_object(self, **kwargs):
        self.calls.append(("put", kwargs["Bucket"], kwargs["Key"]))
        self.objects[kwargs["Key"]] = kwargs["Body"]

    def get_object(self, **kwargs):
        self.calls.append(("get", kwargs["Bucket"], kwargs["Key"]))
        return {"Body": BytesIO(self.objects[kwargs["Key"]])}


def test_rag_storage_writes_and_reads_only_the_configured_private_bucket(monkeypatch):
    monkeypatch.setattr(settings, "rag_storage_backend", "oss")
    monkeypatch.setattr(settings, "rag_oss_endpoint", "https://oss-cn-beijing.aliyuncs.com")
    monkeypatch.setattr(settings, "rag_oss_region", "cn-beijing")
    monkeypatch.setattr(settings, "rag_oss_bucket", "jinwu-back")
    monkeypatch.setattr(settings, "rag_oss_prefix", "transform-agent/rag")
    monkeypatch.setattr(settings, "rag_oss_access_key_id", "test-access-key")
    monkeypatch.setattr(settings, "rag_oss_access_key_secret", "test-secret")
    client = FakeS3()
    storage = RAGDocumentStorage(client=client)
    key = storage.object_key("org-1", "documents", "doc-1", "manual.pdf")

    storage.put(key, b"private source document")

    assert storage.get(key) == b"private source document"
    assert key == "transform-agent/rag/org-1/documents/doc-1/manual.pdf"
    assert client.calls == [
        ("put", "jinwu-back", key),
        ("get", "jinwu-back", key),
    ]


def test_rag_storage_uses_local_fallback_only_when_oss_endpoint_is_disabled(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "rag_storage_backend", "local")
    monkeypatch.setattr(settings, "rag_source_dir", str(tmp_path))
    storage = RAGDocumentStorage()
    key = storage.object_key("org-1", "documents", "doc-1", "manual.pdf")

    storage.put(key, b"local test source")

    assert storage.get(key) == b"local test source"
    assert (tmp_path / key).read_bytes() == b"local test source"


def test_rag_storage_fails_closed_when_oss_is_enabled_without_credentials(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "rag_storage_backend", "oss")
    monkeypatch.setattr(settings, "rag_oss_endpoint", "https://oss-cn-beijing.aliyuncs.com")
    monkeypatch.setattr(settings, "rag_oss_bucket", "jinwu-back")
    monkeypatch.setattr(settings, "rag_oss_access_key_id", "")
    monkeypatch.setattr(settings, "rag_oss_access_key_secret", "")
    storage = RAGDocumentStorage()
    key = storage.object_key("org-1", "documents", "doc-1", "manual.pdf")

    with pytest.raises(RAGStorageError, match="凭证尚未配置"):
        storage.put(key, b"must not silently go local")

    assert not list(tmp_path.rglob("*"))


def test_rag_storage_rejects_relative_path_traversal(monkeypatch):
    monkeypatch.setattr(settings, "rag_oss_prefix", "transform-agent/../other")
    with pytest.raises(ValueError, match="相对路径"):
        RAGDocumentStorage.object_key("org-1", "documents", "doc-1", "manual.pdf")


def test_rag_storage_rejects_local_path_traversal(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "rag_storage_backend", "local")
    monkeypatch.setattr(settings, "rag_source_dir", str(tmp_path))
    with pytest.raises(ValueError, match="本地对象路径无效"):
        RAGDocumentStorage().put("../outside.txt", b"must not escape")
