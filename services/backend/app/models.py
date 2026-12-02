import time
import uuid
from sqlalchemy import String, Text, Integer, Float, JSON, ForeignKey, UniqueConstraint, Index, Boolean
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base


def uid():
    return str(uuid.uuid4())


class Record:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    created_at: Mapped[float] = mapped_column(Float, default=time.time)


class Scoped(Record):
    organization_id: Mapped[str] = mapped_column(String(36), index=True)


class Organization(Record, Base):
    __tablename__ = "organizations"
    name: Mapped[str] = mapped_column(String(160))


class User(Scoped, Base):
    __tablename__ = "users"
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(Text, default="")
    role: Mapped[str] = mapped_column(String(20), default="admin")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class LoginSession(Record, Base):
    __tablename__ = "login_sessions"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[float] = mapped_column(Float)


class Project(Scoped, Base):
    __tablename__ = "projects"
    name: Mapped[str] = mapped_column(String(160))
    source_language: Mapped[str] = mapped_column(String(10), default="en")
    target_language: Mapped[str] = mapped_column(String(10), default="zh")
    domain: Mapped[str] = mapped_column(String(100), default="通用")
    product: Mapped[str] = mapped_column(String(128), default="")
    model_year: Mapped[str] = mapped_column(String(64), default="")
    version: Mapped[str] = mapped_column(String(128), default="")
    market: Mapped[str] = mapped_column(String(128), default="")
    system: Mapped[str] = mapped_column(String(128), default="")


class Document(Scoped, Base):
    __tablename__ = "documents"
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    object_key: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="ready")


class Segment(Scoped, Base):
    __tablename__ = "segments"
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    current_revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    approved_revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    __table_args__ = (UniqueConstraint("document_id", "position"),)


class Revision(Scoped, Base):
    __tablename__ = "translation_revisions"
    segment_id: Mapped[str] = mapped_column(ForeignKey("segments.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20), default="human")
    warnings: Mapped[list] = mapped_column(JSON, default=list)
    references: Mapped[list] = mapped_column(JSON, default=list)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    __table_args__ = (UniqueConstraint("segment_id", "number"), UniqueConstraint("job_id", "segment_id"))


class Term(Scoped, Base):
    __tablename__ = "terms"
    source: Mapped[str] = mapped_column(String(300))
    target: Mapped[str] = mapped_column(String(300))
    source_language: Mapped[str] = mapped_column(String(10))
    target_language: Mapped[str] = mapped_column(String(10))
    domain: Mapped[str] = mapped_column(String(100), default="通用")
    forbidden: Mapped[str] = mapped_column(String(300), default="")
    __table_args__ = (UniqueConstraint("organization_id", "source", "source_language", "target_language", "domain"),)


class Memory(Scoped, Base):
    __tablename__ = "translation_memories"
    source: Mapped[str] = mapped_column(Text)
    target: Mapped[str] = mapped_column(Text)
    source_language: Mapped[str] = mapped_column(String(10))
    target_language: Mapped[str] = mapped_column(String(10))
    domain: Mapped[str] = mapped_column(String(100))
    revision_id: Mapped[str] = mapped_column(ForeignKey("translation_revisions.id"), unique=True)
    demo: Mapped[bool] = mapped_column(Boolean, default=False)


class KnowledgeDocument(Scoped, Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = (
        # One organization holds one document per content hash; legacy rows
        # without a hash stay NULL and are intentionally allowed.
        Index("uq_knowledge_documents_content_sha", "organization_id", "content_sha256", unique=True),
    )
    title: Mapped[str] = mapped_column(String(200))
    object_key: Mapped[str] = mapped_column(Text)
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    language: Mapped[str] = mapped_column(String(10), default="zh")
    domain: Mapped[str] = mapped_column(String(100), default="通用")
    product: Mapped[str] = mapped_column(String(128), default="")
    model_year: Mapped[str] = mapped_column(String(64), default="")
    version: Mapped[str] = mapped_column(String(128), default="")
    document_date: Mapped[str] = mapped_column(String(16), default="")
    market: Mapped[str] = mapped_column(String(128), default="")
    system: Mapped[str] = mapped_column(String(128), default="")
    active_index_id: Mapped[str] = mapped_column(String(36), default="")
    status: Mapped[str] = mapped_column(String(20), default="indexing")


class Job(Scoped, Base):
    __tablename__ = "jobs"
    kind: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    payload: Mapped[dict] = mapped_column(JSON)
    completed: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[str] = mapped_column(String(36), default="")
    lease_until: Mapped[float] = mapped_column(Float, default=0)
    available_at: Mapped[float] = mapped_column(Float, default=time.time)
    error: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    __table_args__ = (UniqueConstraint("organization_id", "kind", "idempotency_key"),)


class JobEvent(Record, Base):
    __tablename__ = "job_events"
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint("job_id", "sequence"),)


class Outbox(Scoped, Base):
    __tablename__ = "outbox_events"
    topic: Mapped[str] = mapped_column(String(30))
    payload: Mapped[dict] = mapped_column(JSON)
    processed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)


class ModelCall(Scoped, Base):
    __tablename__ = "model_calls"
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), index=True)
    segment_id: Mapped[str] = mapped_column(ForeignKey("segments.id"))
    model: Mapped[str] = mapped_column(String(100))
    provider: Mapped[str] = mapped_column(String(30))
    duration_ms: Mapped[int] = mapped_column(Integer)
    usage: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20))


class Audit(Scoped, Base):
    __tablename__ = "audit_logs"
    user_id: Mapped[str] = mapped_column(String(36))
    action: Mapped[str] = mapped_column(String(50))
    entity_id: Mapped[str] = mapped_column(String(36))


Index("job_schedule", Job.status, Job.available_at)
Index("job_queue_schedule", Job.kind, Job.status, Job.available_at, Job.created_at, Job.id)
Index("job_lease_schedule", Job.kind, Job.status, Job.lease_until, Job.id)


def ensure_job_indexes(bind):
    """Migrate queue indexes on existing tables as well as fresh databases."""
    for index in Job.__table__.indexes:
        if index.name in ("job_queue_schedule", "job_lease_schedule"):
            index.create(bind=bind, checkfirst=True)


class ManualAsset(Scoped, Base):
    __tablename__ = "manual_assets"
    name: Mapped[str] = mapped_column(String(240))
    object_key: Mapped[str] = mapped_column(String(200))
    size: Mapped[int] = mapped_column(Integer)
    pages: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(20), default="source")
    language: Mapped[str] = mapped_column(String(40), default="")
    product: Mapped[str] = mapped_column(String(100), default="")
    version: Mapped[str] = mapped_column(String(100), default="")
    original_id: Mapped[str] = mapped_column(String(36), default="")
