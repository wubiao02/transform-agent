"""Content-hash identity for knowledge documents.

One organization may hold only one document per SHA-256 content hash. The
walkthrough is shared by the upload APIs, the source-directory batch API and
the indexing worker, so duplicates are refused before any vector is written.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from sqlalchemy import case, select

from ..models import KnowledgeDocument

logger = logging.getLogger(__name__)

UNKNOWN_LANGUAGE = "无法识别文档语言，请在文件名中包含语种（如 英文/中文）后重新入库"
DUPLICATE_CONFLICT = "已存在相同内容，请复用或修改已有文档元数据"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_language(value: object) -> str:
    return str(value or "").strip().casefold()


def language_problem(value: object) -> str:
    """Return a user-facing reason when a document language cannot be used."""
    return "" if normalize_language(value) not in ("", "auto") else UNKNOWN_LANGUAGE


def find_content_duplicate(db, organization_id: str, content_sha256: str, *,
                           exclude_id: str | None = None) -> KnowledgeDocument | None:
    """Return the document already holding this content, preferring active ones."""
    if not content_sha256:
        return None
    query = select(KnowledgeDocument).where(
        KnowledgeDocument.organization_id == organization_id,
        KnowledgeDocument.content_sha256 == content_sha256,
    )
    if exclude_id:
        query = query.where(KnowledgeDocument.id != exclude_id)
    query = query.order_by(
        case((KnowledgeDocument.status.in_(("ready", "indexed")), 0), else_=1),
        KnowledgeDocument.created_at,
    ).limit(1)
    return db.scalar(query)


def language_conflict(existing: KnowledgeDocument, language: object) -> bool:
    return normalize_language(existing.language) != normalize_language(language)


def conflict_message(existing: KnowledgeDocument) -> str:
    return f"{DUPLICATE_CONFLICT}（现有：{existing.title}）"


def backfill_content_hashes(db, source_dir: str) -> int:
    """Fill missing hashes for legacy rows without merging duplicates.

    A second row that would collide with an existing hash is left NULL and
    logged; the caller can then create the unique index without failing.
    """
    base = Path(source_dir)
    seen: dict[tuple[str, str], str] = {}
    for organization_id, digest in db.execute(select(KnowledgeDocument.organization_id,
                                                     KnowledgeDocument.content_sha256)
                                              .where(KnowledgeDocument.content_sha256.is_not(None))):
        seen[(organization_id, digest)] = "existing"
    rows = db.scalars(select(KnowledgeDocument).where(
        KnowledgeDocument.content_sha256.is_(None),
        KnowledgeDocument.status != "superseded",
    ).order_by(
        case((KnowledgeDocument.status.in_(("ready", "indexed")), 0), else_=1),
        KnowledgeDocument.created_at,
    )).all()
    changed = 0
    for document in rows:
        key = document.object_key or ""
        try:
            path = (base / key).resolve()
            if base.resolve() not in path.parents or not path.is_file():
                continue
            digest = sha256_file(path)
        except OSError:
            continue
        identity = (document.organization_id, digest)
        if identity in seen:
            logger.warning("legacy duplicate content left without hash document_id=%s other=%s",
                           document.id, seen[identity])
            continue
        seen[identity] = document.id
        document.content_sha256 = digest
        changed += 1
    if changed:
        db.commit()
    return changed
