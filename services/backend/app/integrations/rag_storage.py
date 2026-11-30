"""Local-first storage for RAG source documents and extracted assets."""

from pathlib import Path, PurePosixPath

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from ..config import settings


class RAGStorageError(RuntimeError):
    """RAG storage configuration or object operation failed."""


class RAGDocumentStorage:
    def __init__(self, client=None):
        self.client = client

    @staticmethod
    def object_key(*segments: str) -> str:
        parts = []
        prefix = settings.rag_oss_prefix.strip("/")
        if prefix:
            prefix_parts = [piece for piece in prefix.split("/") if piece]
            if any(piece in (".", "..") for piece in prefix_parts):
                raise ValueError("RAG OSS 前缀不能包含相对路径片段")
            parts.extend(prefix_parts)
        for value in segments:
            segment = str(value).replace("\\", "/").rsplit("/", 1)[-1]
            if segment in ("", ".", ".."):
                raise ValueError("OSS 对象路径片段无效")
            parts.append(segment)
        if not parts:
            raise ValueError("OSS 对象路径不能为空")
        return PurePosixPath(*parts).as_posix()

    def _get_client(self):
        backend = settings.rag_storage_backend.strip().lower()
        if backend == "local":
            return None
        if backend != "oss":
            raise RAGStorageError("RAG_STORAGE_BACKEND 仅支持 local 或 oss")
        if not settings.rag_oss_endpoint:
            raise RAGStorageError("RAG OSS Endpoint 尚未配置")
        if not settings.rag_oss_bucket:
            raise RAGStorageError("RAG OSS_BUCKET 尚未配置")
        if not settings.rag_oss_access_key_id or not settings.rag_oss_access_key_secret:
            raise RAGStorageError("RAG OSS 凭证尚未配置到本地环境")
        if self.client is None:
            try:
                self.client = boto3.client(
                    "s3",
                    endpoint_url=settings.rag_oss_endpoint,
                    region_name=settings.rag_oss_region,
                    aws_access_key_id=settings.rag_oss_access_key_id,
                    aws_secret_access_key=settings.rag_oss_access_key_secret,
                    config=Config(signature_version="s3v4"),
                )
            except BotoCoreError as exc:
                raise RAGStorageError("无法初始化 RAG OSS 客户端") from exc
        return self.client

    @staticmethod
    def _local_path(key: str) -> Path:
        relative = PurePosixPath(str(key).replace("\\", "/"))
        if relative.is_absolute() or any(part in ("", ".", "..") for part in relative.parts):
            raise ValueError("RAG 本地对象路径无效")
        root = Path(settings.rag_source_dir).resolve()
        path = (root / Path(*relative.parts)).resolve()
        if path != root and root not in path.parents:
            raise ValueError("RAG 本地对象路径超出资料目录")
        return path

    def put(self, key: str, data: bytes) -> None:
        client = self._get_client()
        if client is None:
            path = self._local_path(key)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return
        try:
            client.put_object(Bucket=settings.rag_oss_bucket, Key=key, Body=data)
        except (BotoCoreError, ClientError) as exc:
            raise RAGStorageError("RAG 原始资料写入 OSS 失败") from exc

    def get(self, key: str) -> bytes:
        client = self._get_client()
        if client is None:
            return self._local_path(key).read_bytes()
        try:
            return client.get_object(Bucket=settings.rag_oss_bucket, Key=key)["Body"].read()
        except (BotoCoreError, ClientError) as exc:
            raise RAGStorageError("从 OSS 读取 RAG 原始资料失败") from exc


rag_storage = RAGDocumentStorage()
