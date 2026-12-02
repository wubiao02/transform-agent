"""HTTP API for the translation workspace. Translation runs synchronously in this MVP."""
import hashlib
import json
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import inspect as sqlalchemy_inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth import current_user, editor, hash_password, reviewer, sign_in, verify_password
from .config import settings
from .db import Base, SessionLocal, engine, get_db
from .integrations.model_gateway import ModelError, translate
from .integrations.rag_storage import RAGStorageError, rag_storage
from .integrations.storage import MAX_UPLOAD, paragraphs, parse_file, storage
from .models import (Document, KnowledgeDocument, LoginSession, Memory,
                     Job, Organization, Project, Revision, Segment, Term, User, ensure_job_indexes, uid)
from .modules.knowledge_dedup import (DUPLICATE_CONFLICT, backfill_content_hashes,
                                     conflict_message, find_content_duplicate,
                                     language_conflict, language_problem,
                                     normalize_language, sha256_bytes)
from .modules.quality import check
from .modules.rag_indexing import index_structure_blocks
from .modules.rag_parsing import parse_knowledge_document
from .modules.rag_retrieval import RAGUnavailableError
from .modules.rag_source_scan import (SUPPORTED_SUFFIXES, infer_filename_metadata,
                                     list_supported_source_paths, scan_source_directory)
from .modules.retrieval import exact_memory, glossary, search


@asynccontextmanager
async def lifespan(app: FastAPI):
    Path(settings.storage_dir).mkdir(parents=True, exist_ok=True)
    if settings.database_url.startswith("sqlite:///"):
        Path(settings.database_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine)
    # create_all() does not migrate indexes on an existing jobs table.
    ensure_job_indexes(engine)
    if engine.dialect.name in ("postgresql", "sqlite"):
        with engine.begin() as connection:
            for table, columns in {
                "projects": {"product": "VARCHAR(128) NOT NULL DEFAULT ''",
                             "model_year": "VARCHAR(64) NOT NULL DEFAULT ''",
                             "version": "VARCHAR(128) NOT NULL DEFAULT ''",
                             "market": "VARCHAR(128) NOT NULL DEFAULT ''",
                             "system": "VARCHAR(128) NOT NULL DEFAULT ''"},
                "knowledge_documents": {"product": "VARCHAR(128) NOT NULL DEFAULT ''",
                                        "model_year": "VARCHAR(64) NOT NULL DEFAULT ''",
                                        "version": "VARCHAR(128) NOT NULL DEFAULT ''",
                                        "document_date": "VARCHAR(16) NOT NULL DEFAULT ''",
                                        "market": "VARCHAR(128) NOT NULL DEFAULT ''",
                                        "system": "VARCHAR(128) NOT NULL DEFAULT ''",
                                        "active_index_id": "VARCHAR(36) NOT NULL DEFAULT ''",
                                        "content_sha256": "VARCHAR(64)"},
            }.items():
                existing_columns = {column["name"] for column in sqlalchemy_inspect(connection).get_columns(table)}
                for column, definition in columns.items():
                    if column not in existing_columns:
                        connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
    # Content identity is enforced here as well because create_all() never adds
    # indexes to tables that already exist. Keep it in its own transaction so a
    # legacy duplicate cannot abort the column migration above.
    try:
        with engine.begin() as connection:
            connection.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_documents_content_sha "
                "ON knowledge_documents (organization_id, content_sha256)"))
    except Exception:
        logging.getLogger(__name__).exception(
            "Failed to create the knowledge content-hash unique index; "
            "resolve duplicate content_sha256 rows and restart")
    with SessionLocal() as db:
        backfilled = backfill_content_hashes(db, settings.rag_source_dir)
    if backfilled:
        logging.getLogger(__name__).info("Backfilled content hashes for %s knowledge documents", backfilled)
    with SessionLocal() as db:
        if not db.scalar(select(User.id).limit(1)):
            if len(settings.bootstrap_password) < 12:
                raise RuntimeError("首次启动请设置至少 12 位的 BOOTSTRAP_PASSWORD")
            org = Organization(id=uid(), name="我的团队")
            db.add(org)
            db.flush()
            db.add(User(organization_id=org.id, email=settings.bootstrap_email,
                        name="管理员", role="admin", password_hash=hash_password(settings.bootstrap_password)))
            db.commit()
    yield


app = FastAPI(title="Transform Agent", version="0.1.0", lifespan=lifespan)
logger = logging.getLogger(__name__)
app.add_middleware(CORSMiddleware, allow_origins=settings.origins, allow_credentials=True,
                   allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Content-Type"])

from .manuals import router as manuals_router
app.include_router(manuals_router)


def owned(db: Session, model, record_id: str, user: User):
    record = db.scalar(select(model).where(model.id == record_id, model.organization_id == user.organization_id))
    if record is None:
        raise HTTPException(404, "记录不存在")
    return record


def public(record, fields):
    return {field: getattr(record, field) for field in fields.split()}


@app.exception_handler(ModelError)
async def model_error(request: Request, exc: ModelError):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=502, content={"detail": str(exc), "retryable": exc.retryable})


@app.exception_handler(RAGUnavailableError)
async def rag_unavailable(request: Request, exc: RAGUnavailableError):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok", "model_provider": settings.model_provider,
            "model_name": settings.ollama_model if settings.model_provider == "ollama" else settings.model_name}


class LoginInput(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=1024)


@app.post("/api/auth/login")
def login(body: LoginInput, response: Response, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email, User.active.is_(True)))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "邮箱或密码错误")
    sign_in(db, user, response)
    return public(user, "id email name role")


@app.get("/api/auth/me")
def me(user: User = Depends(current_user)):
    return public(user, "id email name role")


@app.post("/api/auth/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    token = request.cookies.get("lingua_session", "")
    session = db.scalar(select(LoginSession).where(LoginSession.token_hash == hashlib.sha256(token.encode()).hexdigest()))
    if session:
        db.delete(session)
        db.commit()
    response.delete_cookie("lingua_session", path="/")


class ProjectInput(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    source_language: str = Field(default="en", min_length=1, max_length=10)
    target_language: str = Field(default="zh", min_length=1, max_length=10)
    domain: str = Field(default="通用", min_length=1, max_length=100)
    product: str = Field(default="", max_length=128)
    model_year: str = Field(default="", max_length=64)
    version: str = Field(default="", max_length=128)
    market: str = Field(default="", max_length=128)
    system: str = Field(default="", max_length=128)


@app.get("/api/projects")
def projects(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return [public(p, "id name source_language target_language domain product model_year version market system created_at") for p in
            db.scalars(select(Project).where(Project.organization_id == user.organization_id).order_by(Project.created_at.desc()))]


@app.post("/api/projects", status_code=201)
def create_project(body: ProjectInput, user: User = Depends(editor), db: Session = Depends(get_db)):
    project = Project(organization_id=user.organization_id, **body.model_dump())
    db.add(project)
    db.commit()
    return public(project, "id name source_language target_language domain product model_year version market system")


class TranslationInput(ProjectInput):
    name: str = "文本翻译"
    source: str = Field(min_length=1, max_length=20000)
    project_id: str | None = None


@app.post("/api/translate")
def translate_text(body: TranslationInput, user: User = Depends(editor), db: Session = Depends(get_db)):
    if not body.source.strip():
        raise HTTPException(422, "原文不能为空")
    project = owned(db, Project, body.project_id, user) if body.project_id else Project(
        organization_id=user.organization_id, **body.model_dump(exclude={"source", "project_id"}))
    terms = glossary(db, user.organization_id, project.source_language, project.target_language, project.domain)
    references = search(db, user.organization_id, body.source, project.domain, metadata={
        "language": project.target_language, "product": project.product, "model_year": project.model_year,
        "version": project.version, "market": project.market, "system": project.system,
    })
    memory = exact_memory(db, user.organization_id, body.source, project.source_language,
                          project.target_language, project.domain, terms)
    result = {"text": memory.target, "model": "translation-memory", "provider": "memory"} if memory else translate(
        body.source, project.source_language, project.target_language, terms, references, project.domain)
    db.add(project)
    db.flush()
    document = Document(organization_id=user.organization_id, project_id=project.id, title=body.name)
    db.add(document)
    db.flush()
    segment = Segment(organization_id=user.organization_id, document_id=document.id, position=0, source=body.source, revision=1)
    db.add(segment)
    db.flush()
    revision = Revision(id=uid(), organization_id=user.organization_id, segment_id=segment.id, number=1,
                        text=result["text"], author=result["model"], kind="candidate",
                        warnings=check(body.source, result["text"], terms), references=references)
    db.add(revision)
    segment.current_revision_id = revision.id
    db.commit()
    return {**result, "project_id": project.id, "document_id": document.id, "segment_id": segment.id,
            "revision": 1, "revision_id": revision.id, "warnings": revision.warnings, "references": references}


@app.get("/api/projects/{project_id}/documents")
def documents(project_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned(db, Project, project_id, user)
    return [public(d, "id title status created_at") for d in db.scalars(select(Document).where(
        Document.project_id == project_id, Document.organization_id == user.organization_id).order_by(Document.created_at.desc()))]


@app.get("/api/documents/{document_id}/segments")
def segments(document_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned(db, Document, document_id, user)
    result = []
    for segment in db.scalars(select(Segment).where(Segment.document_id == document_id,
                              Segment.organization_id == user.organization_id).order_by(Segment.position)):
        revision = db.get(Revision, segment.current_revision_id) if segment.current_revision_id else None
        result.append({**public(segment, "id position source revision approved_revision_id"),
                       "translation": revision.text if revision else "", "warnings": revision.warnings if revision else []})
    return result


class EditInput(BaseModel):
    text: str = Field(min_length=1, max_length=40000)
    expected_revision: int = Field(ge=0)


class TranslateSegmentInput(BaseModel):
    expected_revision: int = Field(ge=0)


@app.post("/api/segments/{segment_id}/translate")
def translate_segment(segment_id: str, body: TranslateSegmentInput, user: User = Depends(editor), db: Session = Depends(get_db)):
    segment = owned(db, Segment, segment_id, user)
    if segment.revision != body.expected_revision:
        raise HTTPException(409, "译文已更新，请刷新后重试")
    document = owned(db, Document, segment.document_id, user)
    project = owned(db, Project, document.project_id, user)
    terms = glossary(db, user.organization_id, project.source_language, project.target_language, project.domain)
    references = search(db, user.organization_id, segment.source, project.domain, metadata={
        "language": project.target_language, "product": project.product, "model_year": project.model_year,
        "version": project.version, "market": project.market, "system": project.system,
    })
    memory = exact_memory(db, user.organization_id, segment.source, project.source_language,
                          project.target_language, project.domain, terms)
    result = {"text": memory.target, "model": "translation-memory", "provider": "memory"} if memory else translate(
        segment.source, project.source_language, project.target_language, terms, references, project.domain)
    revision = Revision(id=uid(), organization_id=user.organization_id, segment_id=segment.id,
                        number=body.expected_revision + 1, text=result["text"], author=result["model"], kind="candidate",
                        warnings=check(segment.source, result["text"], terms), references=references)
    from sqlalchemy import update
    changed = db.execute(update(Segment).where(Segment.id == segment.id, Segment.revision == body.expected_revision)
                         .values(revision=revision.number, current_revision_id=revision.id))
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "模型生成期间译文已修改，请刷新后重试")
    db.add(revision)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "译文已更新，请刷新后重试")
    return {**result, "revision_id": revision.id, "revision": revision.number,
            "warnings": revision.warnings, "references": references}


@app.get("/api/documents/{document_id}/export")
def export_document(document_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned(db, Document, document_id, user)
    lines = []
    for segment in db.scalars(select(Segment).where(Segment.document_id == document_id,
                              Segment.organization_id == user.organization_id).order_by(Segment.position)):
        revision = db.get(Revision, segment.current_revision_id) if segment.current_revision_id else None
        if revision is None:
            raise HTTPException(409, "文档仍有未翻译的段落")
        lines.append(segment.source + "\n" + revision.text)
    return Response("\n\n".join(lines), media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="translation.txt"'})


@app.patch("/api/segments/{segment_id}")
def edit_segment(segment_id: str, body: EditInput, user: User = Depends(editor), db: Session = Depends(get_db)):
    segment = owned(db, Segment, segment_id, user)
    document = owned(db, Document, segment.document_id, user)
    project = owned(db, Project, document.project_id, user)
    if segment.revision != body.expected_revision:
        raise HTTPException(409, "译文已更新，请刷新后重试")
    terms = glossary(db, user.organization_id, project.source_language, project.target_language, project.domain)
    revision = Revision(id=uid(), organization_id=user.organization_id, segment_id=segment.id,
                        number=segment.revision + 1, text=body.text, author=user.id, kind="human",
                        warnings=check(segment.source, body.text, terms))
    # Atomic compare-and-swap also protects against concurrent requests.
    from sqlalchemy import update
    changed = db.execute(update(Segment).where(Segment.id == segment.id, Segment.revision == body.expected_revision)
                         .values(revision=revision.number, current_revision_id=revision.id))
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "译文已更新，请刷新后重试")
    db.add(revision)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "译文已更新，请刷新后重试")
    return public(revision, "id number text warnings")


@app.post("/api/segments/{segment_id}/approve")
def approve(segment_id: str, user: User = Depends(reviewer), db: Session = Depends(get_db)):
    segment = db.scalar(select(Segment).where(Segment.id == segment_id, Segment.organization_id == user.organization_id).with_for_update())
    if segment is None:
        raise HTTPException(404, "记录不存在")
    if not segment.current_revision_id:
        raise HTTPException(409, "当前段落尚无译文")
    revision = owned(db, Revision, segment.current_revision_id, user)
    if revision.author == "demo-fixtures":
        raise HTTPException(409, "演示译文不能批准入库，请编辑确认译文或配置真实模型")
    document = owned(db, Document, segment.document_id, user)
    project = owned(db, Project, document.project_id, user)
    segment.approved_revision_id = revision.id
    if not db.scalar(select(Memory.id).where(Memory.revision_id == revision.id)):
        db.add(Memory(organization_id=user.organization_id, source=segment.source, target=revision.text,
                      source_language=project.source_language, target_language=project.target_language,
                      domain=project.domain, revision_id=revision.id))
    db.commit()
    return {"approved_revision_id": revision.id}


class TermInput(BaseModel):
    source: str = Field(min_length=1, max_length=300)
    target: str = Field(min_length=1, max_length=300)
    source_language: str = Field(default="en", min_length=1, max_length=10)
    target_language: str = Field(default="zh", min_length=1, max_length=10)
    domain: str = Field(default="通用", min_length=1, max_length=100)
    forbidden: str = Field(default="", max_length=300)


@app.get("/api/terms")
def terms(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return [public(t, "id source target source_language target_language domain forbidden") for t in
            db.scalars(select(Term).where(Term.organization_id == user.organization_id).order_by(Term.created_at.desc()))]


@app.post("/api/terms", status_code=201)
def create_term(body: TermInput, user: User = Depends(editor), db: Session = Depends(get_db)):
    term = Term(organization_id=user.organization_id, **body.model_dump())
    db.add(term)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "同领域和语言对的术语已存在")
    return public(term, "id source target source_language target_language domain forbidden")


@app.delete("/api/terms/{term_id}", status_code=204)
def delete_term(term_id: str, user: User = Depends(editor), db: Session = Depends(get_db)):
    db.delete(owned(db, Term, term_id, user))
    db.commit()


@app.get("/api/memories")
def memories(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return [public(m, "id source target source_language target_language domain created_at") for m in
            db.scalars(select(Memory).where(Memory.organization_id == user.organization_id).order_by(Memory.created_at.desc()).limit(500))]


async def read_upload(file: UploadFile):
    content = await file.read(MAX_UPLOAD + 1)
    try:
        return content, parse_file(file.filename or "", content)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/projects/{project_id}/documents", status_code=201)
async def upload_document(project_id: str, file: UploadFile = File(...), user: User = Depends(editor), db: Session = Depends(get_db)):
    owned(db, Project, project_id, user)
    content, source = await read_upload(file)
    key = f"{user.organization_id}/{uid()}"
    storage.put(key, content)
    document = Document(organization_id=user.organization_id, project_id=project_id,
                        title=(file.filename or "文档")[:200], object_key=key)
    db.add(document)
    db.flush()
    for i, paragraph in enumerate(paragraphs(source)):
        db.add(Segment(organization_id=user.organization_id, document_id=document.id, position=i, source=paragraph))
    db.commit()
    return public(document, "id title status")


@app.get("/api/knowledge")
def knowledge(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return [public(d, "id title language domain product model_year version document_date market system status created_at") for d in db.scalars(select(KnowledgeDocument)
            .where(KnowledgeDocument.organization_id == user.organization_id).order_by(KnowledgeDocument.created_at.desc()))]


@app.post("/api/knowledge/source-scan")
def scan_knowledge_source(user: User = Depends(editor)):
    """Preview supported files in the configured local RAG source directory."""
    try:
        result = scan_source_directory()
        # Nanosecond timestamps exceed JavaScript's exact integer range. Keep
        # them as decimal strings across the browser boundary; the batch input
        # model converts the string back to a Python int before validation.
        for item in result["items"]:
            item["modified_ns"] = str(item["modified_ns"])
        return result
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc


class RagSourceMetadataInput(BaseModel):
    product: str = Field(default="", max_length=128)
    model_year: str = Field(default="", max_length=64)
    version: str = Field(default="", max_length=128)
    market: str = Field(default="", max_length=128)
    language: str = Field(default="", max_length=40)
    document_date: str = Field(default="", max_length=16)
    warnings: list[str] = Field(default_factory=list, max_length=10)


class RagSourceFileInput(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    name: str = Field(min_length=1, max_length=240)
    size_bytes: int = Field(ge=0)
    modified_ns: int = Field(default=0, ge=0)
    sha256: str = Field(default="", max_length=64)
    duplicate_of: str = Field(default="", max_length=1000)
    scan_error: str = Field(default="", max_length=180)
    metadata: RagSourceMetadataInput = Field(default_factory=RagSourceMetadataInput)


class RagSourceBatchInput(BaseModel):
    request_id: str = Field(min_length=1, max_length=100)
    files: list[RagSourceFileInput] = Field(min_length=1, max_length=2000)


def rag_source_batch_dict(job: Job, *, details: bool = False):
    result = job.result or {}
    value = {
        "id": job.id,
        "status": job.status,
        "total": job.total,
        "completed": job.completed,
        "attempt": job.attempt,
        "created_at": job.created_at,
        "stage": result.get("stage", ""),
        "error": job.error,
        "counts": result.get("counts", {}),
    }
    if details:
        value["files"] = result.get("files", [])
    return value


@app.post("/api/knowledge/source-batches", status_code=201)
def create_knowledge_source_batch(body: RagSourceBatchInput, user: User = Depends(editor),
                                  db: Session = Depends(get_db)):
    file_values = [item.model_dump(mode="json") for item in body.files]
    canonical_files = sorted(file_values, key=lambda item: item["path"])
    request_hash = hashlib.sha256(json.dumps(canonical_files, ensure_ascii=False, sort_keys=True,
                                             separators=(",", ":")).encode("utf-8")).hexdigest()
    idempotency_key = f"rag-source:{body.request_id}"
    existing_query = select(Job).where(Job.organization_id == user.organization_id,
                                       Job.kind == "rag_index_batch",
                                       Job.idempotency_key == idempotency_key)
    existing = db.scalar(existing_query)
    if existing:
        if existing.request_hash != request_hash:
            raise HTTPException(409, "同一批次标识对应的校正清单已变化，请重新扫描后另存批次")
        return rag_source_batch_dict(existing, details=True)

    root = Path(settings.rag_source_dir).resolve()
    if not root.is_dir():
        raise HTTPException(503, "配置的 RAG 资料目录不存在或不可访问")
    paths = set()
    stored_files = []
    seen_hashes = {}
    seen_languages: dict[str, str] = {}
    for item in canonical_files:
        relative = PurePosixPath(item["path"].replace("\\", "/"))
        if relative.is_absolute() or any(part in ("", ".", "..") or part.startswith(".")
                                          for part in relative.parts):
            raise HTTPException(422, "清单中包含无效的资料相对路径")
        relative_path = relative.as_posix()
        if relative_path in paths:
            raise HTTPException(422, "清单中包含重复的资料路径")
        paths.add(relative_path)
        candidate = root.joinpath(*relative.parts)
        if candidate.is_symlink():
            raise HTTPException(422, "不接受指向资料目录之外的符号链接")
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            resolved = None
        if resolved is not None and (resolved == root or root not in resolved.parents):
            raise HTTPException(422, "清单中的资料路径超出配置目录")
        if Path(relative_path).suffix.casefold() not in SUPPORTED_SUFFIXES:
            raise HTTPException(422, "清单中包含当前不支持的文件格式")

        file_status, error, size_bytes = "pending", "", item["size_bytes"]
        if item["scan_error"]:
            file_status, error = "scan_failed", item["scan_error"]
        else:
            if resolved is None or not resolved.is_file():
                raise HTTPException(409, f"扫描后资料已移除或不可读：{relative_path}")
            try:
                current = resolved.stat()
            except OSError as exc:
                raise HTTPException(409, f"扫描后资料已移除或不可读：{relative_path}") from exc
            if current.st_size != item["size_bytes"] or current.st_mtime_ns != item["modified_ns"]:
                raise HTTPException(409, f"扫描后资料已变化，请重新扫描：{relative_path}")
            if not re.fullmatch(r"[0-9a-fA-F]{64}", item["sha256"]):
                raise HTTPException(422, f"资料缺少有效 SHA-256：{relative_path}")
            sha = item["sha256"].lower()
            size_bytes = current.st_size
            metadata = dict(item.get("metadata") or {})
            language = str(metadata.get("language", ""))
            problem = language_problem(language)
            existing = find_content_duplicate(db, user.organization_id, sha)
            duplicate_of = ""
            if problem:
                file_status, error = "scan_failed", problem
            elif existing is not None:
                if language_conflict(existing, language):
                    file_status, error = "failed", conflict_message(existing)
                elif existing.status in ("ready", "indexed"):
                    file_status, duplicate_of = "duplicate", existing.id
                    seen_hashes.setdefault(sha, existing.id)
                    seen_languages.setdefault(sha, language)
                else:
                    # Not ready yet: the worker reuses this row instead of
                    # creating a second document for the same content.
                    seen_hashes.setdefault(sha, existing.id)
                    seen_languages.setdefault(sha, language)
            elif sha in seen_hashes:
                if normalize_language(seen_languages.get(sha, "")) != normalize_language(language):
                    file_status, error = "failed", DUPLICATE_CONFLICT
                else:
                    file_status, duplicate_of = "duplicate", seen_hashes[sha]
            else:
                seen_hashes[sha] = relative_path
                seen_languages[sha] = language
        stored_files.append({
            "path": relative_path,
            "name": resolved.name if resolved is not None else Path(relative_path).name,
            "document_id": str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"rag-source:{user.organization_id}:{relative_path}:{item['sha256'].lower()}:"
                f"{json.dumps(item['metadata'], ensure_ascii=False, sort_keys=True)}",
            )),
            "size_bytes": size_bytes,
            "modified_ns": item["modified_ns"],
            "sha256": item["sha256"].lower(),
            "status": file_status,
            "error": error,
            "duplicate_of": duplicate_of,
            "metadata": item["metadata"],
        })

    counts = {
        "pending": sum(file["status"] == "pending" for file in stored_files),
        "duplicate": sum(file["status"] == "duplicate" for file in stored_files),
        "scan_failed": sum(file["status"] == "scan_failed" for file in stored_files),
        "failed": sum(file["status"] == "failed" for file in stored_files),
    }
    manifest_complete = paths == set(list_supported_source_paths(root))
    job = Job(
        organization_id=user.organization_id,
        kind="rag_index_batch",
        status="prepared",
        total=len(stored_files),
        completed=counts["duplicate"] + counts["scan_failed"] + counts["failed"],
        payload={"request_id": body.request_id, "source": "configured_rag_directory",
                 "manifest_complete": manifest_complete},
        result={"files": stored_files, "counts": counts},
        idempotency_key=idempotency_key,
        request_hash=request_hash,
    )
    db.add(job)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(existing_query)
        if existing and existing.request_hash == request_hash:
            return rag_source_batch_dict(existing, details=True)
        raise HTTPException(409, "批次同时创建中，请用相同标识重试")
    db.refresh(job)
    return rag_source_batch_dict(job, details=True)


@app.get("/api/knowledge/source-batches")
def list_knowledge_source_batches(user: User = Depends(current_user), db: Session = Depends(get_db)):
    jobs = db.scalars(select(Job).where(Job.organization_id == user.organization_id,
                                        Job.kind == "rag_index_batch")
                      .order_by(Job.created_at.desc()).limit(100))
    return [rag_source_batch_dict(job) for job in jobs]


@app.get("/api/knowledge/source-batches/{batch_id}")
def knowledge_source_batch_details(batch_id: str, user: User = Depends(current_user),
                                   db: Session = Depends(get_db)):
    job = db.scalar(select(Job).where(Job.id == batch_id, Job.organization_id == user.organization_id,
                                      Job.kind == "rag_index_batch"))
    if job is None:
        raise HTTPException(404, "批次不存在")
    return rag_source_batch_dict(job, details=True)


@app.post("/api/knowledge/source-batches/{batch_id}/start")
def start_knowledge_source_batch(batch_id: str, user: User = Depends(editor),
                                 db: Session = Depends(get_db)):
    job = db.scalar(select(Job).where(Job.id == batch_id, Job.organization_id == user.organization_id,
                                      Job.kind == "rag_index_batch").with_for_update())
    if job is None:
        raise HTTPException(404, "批次不存在")
    if job.status == "queued":
        return rag_source_batch_dict(job, details=True)
    if job.status != "prepared":
        raise HTTPException(409, "只有待启动批次可以启动")
    result = dict(job.result or {})
    result["stage"] = "排队中"
    job.result = result
    job.status = "queued"
    job.available_at = time.time()
    job.error = ""
    job.lease_token, job.lease_until = "", 0
    db.commit()
    db.refresh(job)
    return rag_source_batch_dict(job, details=True)


@app.post("/api/knowledge/source-batches/{batch_id}/retry")
def retry_knowledge_source_batch(batch_id: str, user: User = Depends(editor),
                                 db: Session = Depends(get_db)):
    job = db.scalar(select(Job).where(Job.id == batch_id, Job.organization_id == user.organization_id,
                                      Job.kind == "rag_index_batch").with_for_update())
    if job is None:
        raise HTTPException(404, "批次不存在")
    if job.status != "failed":
        raise HTTPException(409, "只有失败批次可以重试")

    result = dict(job.result or {})
    files = [dict(item) for item in result.get("files", [])]
    retryable = 0
    for item in files:
        if item.get("status") in ("pending", "indexing", "failed"):
            item["status"] = "pending"
            item["stage"] = ""
            item["error"] = ""
            item.pop("chunk_count", None)
            item.pop("progress", None)
            item.pop("timing", None)
            retryable += 1
    if not retryable:
        raise HTTPException(409, "没有可重试的索引文件；扫描失败的资料请重新扫描并另存批次")

    states = ("pending", "indexing", "indexed", "duplicate", "scan_failed", "failed")
    counts = {state: sum(item.get("status") == state for item in files) for state in states}
    result.update({"files": files, "counts": counts, "stage": "重试排队中"})
    job.result = result
    job.completed = counts["indexed"] + counts["duplicate"] + counts["scan_failed"]
    job.status = "queued"
    job.available_at = time.time()
    job.error = ""
    job.lease_token, job.lease_until = "", 0
    db.commit()
    db.refresh(job)
    return rag_source_batch_dict(job, details=True)


@app.post("/api/knowledge/source-batches/{batch_id}/pause")
def pause_knowledge_source_batch(batch_id: str, user: User = Depends(editor),
                                 db: Session = Depends(get_db)):
    job = db.scalar(select(Job).where(Job.id == batch_id, Job.organization_id == user.organization_id,
                                      Job.kind == "rag_index_batch").with_for_update())
    if job is None:
        raise HTTPException(404, "批次不存在")
    if job.status in ("paused", "pausing"):
        return rag_source_batch_dict(job, details=True)
    if job.status not in ("queued", "running"):
        raise HTTPException(409, "只有排队中或索引中的批次可以暂停")
    if job.status == "running" and job.lease_until > time.time():
        job.status = "pausing"
    else:
        job.status = "paused"
        job.lease_token, job.lease_until = "", 0
    db.commit()
    db.refresh(job)
    return rag_source_batch_dict(job, details=True)


@app.post("/api/knowledge/source-batches/{batch_id}/resume")
def resume_knowledge_source_batch(batch_id: str, user: User = Depends(editor),
                                  db: Session = Depends(get_db)):
    job = db.scalar(select(Job).where(Job.id == batch_id, Job.organization_id == user.organization_id,
                                      Job.kind == "rag_index_batch").with_for_update())
    if job is None:
        raise HTTPException(404, "批次不存在")
    if job.status != "paused":
        raise HTTPException(409, "只有已暂停的批次可以继续；暂停请求尚未完成时请稍候")
    job.status = "queued"
    job.available_at = time.time()
    job.error = ""
    job.lease_token, job.lease_until = "", 0
    result = dict(job.result or {})
    result["stage"] = "恢复排队中"
    job.result = result
    db.commit()
    db.refresh(job)
    return rag_source_batch_dict(job, details=True)


@app.post("/api/knowledge", status_code=201)
async def upload_knowledge(file: UploadFile = File(...), language: str = Form(default="auto", max_length=10),
                           domain: str = Form(default="通用", max_length=100),
                           product: str = Form(default="", max_length=128),
                           model_year: str = Form(default="", max_length=64),
                           version: str = Form(default="", max_length=128),
                           market: str = Form(default="", max_length=128),
                           system: str = Form(default="", max_length=128),
                           user: User = Depends(editor), db: Session = Depends(get_db)):
    content = await file.read(MAX_UPLOAD + 1)
    if len(content) > MAX_UPLOAD:
        raise HTTPException(422, "文件不能超过 5 MB；大批量资料请使用本地批量索引入口")
    problem = language_problem(language)
    if problem:
        raise HTTPException(422, problem)
    digest = sha256_bytes(content)
    existing = find_content_duplicate(db, user.organization_id, digest)
    if existing is not None:
        if language_conflict(existing, language):
            raise HTTPException(409, conflict_message(existing))
        if existing.status in ("ready", "indexed"):
            raise HTTPException(409, f"已存在相同内容（{existing.title}），请直接复用已有文档")
        raise HTTPException(409, f"已存在相同内容（{existing.title}），但尚未就绪，请在知识库中重试该文档")
    document_id = uid()
    key = rag_storage.object_key(user.organization_id, "documents", document_id,
                                 Path(file.filename or "knowledge-document").name)
    try:
        rag_storage.put(key, content)
    except RAGStorageError as exc:
        raise HTTPException(503, "RAG 原始文档无法保存到 OSS；请检查本地凭证和 Bucket 权限") from exc

    def store_asset(data: bytes, filename: str) -> str:
        asset_key = rag_storage.object_key(user.organization_id, "assets", document_id, Path(filename).name)
        rag_storage.put(asset_key, data)
        return asset_key

    try:
        blocks = parse_knowledge_document(file.filename or "", content, document_key=document_id,
                                          asset_writer=store_asset)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RAGStorageError as exc:
        raise HTTPException(503, "RAG 文档中的图片资源无法保存到 OSS") from exc
    document = KnowledgeDocument(id=document_id, organization_id=user.organization_id,
                                 title=(file.filename or "知识文档")[:200], object_key=key,
                                 content_sha256=digest,
                                 language=language, domain=domain, product=product, model_year=model_year,
                                 version=version, market=market, system=system, status="indexing")
    db.add(document)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "已存在相同内容，请直接复用已有文档")
    try:
        index_structure_blocks(user.organization_id, document.id, document.title, blocks,
                               metadata={"language": language, "domain": domain, "product": product,
                                         "model_year": model_year, "version": version, "market": market,
                                         "system": system})
    except Exception as exc:
        document.status = "failed"
        db.commit()
        raise HTTPException(503, "RAG 索引服务暂不可用；原文件已保留，可稍后重试") from exc
    document.active_index_id = document.id
    document.status = "ready"
    db.commit()
    return public(document, "id title market status")


KNOWLEDGE_UPLOAD_LIMIT = 200 * 1024 * 1024


@app.post("/api/knowledge/batch-upload", status_code=201)
async def upload_knowledge_batch(files: list[UploadFile] = File(...), user: User = Depends(editor),
                                 db: Session = Depends(get_db)):
    """Store uploaded manuals in the RAG inbox and queue parsing/indexing automatically."""
    if not files:
        raise HTTPException(422, "请选择要入库的文件")
    root = Path(settings.rag_source_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    batch_id = uid()
    inbox = root / "_inbox" / batch_id
    inbox.mkdir(parents=True, exist_ok=True)
    stored = []
    seen_hashes = {}
    seen_languages: dict[str, str] = {}
    for upload in files[:50]:
        name = Path(upload.filename or "document.pdf").name[:200]
        if Path(name).suffix.casefold() not in SUPPORTED_SUFFIXES:
            raise HTTPException(422, f"不支持的文件格式：{name}")
        target = inbox / name
        if target.exists():
            target = inbox / f"{target.stem}-{uid()[:6]}{target.suffix}"
        digest = hashlib.sha256()
        size = 0
        try:
            with target.open("wb") as output:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > KNOWLEDGE_UPLOAD_LIMIT:
                        raise HTTPException(413, f"文件超过 200 MB：{name}")
                    digest.update(chunk)
                    output.write(chunk)
        except Exception:
            target.unlink(missing_ok=True)
            raise
        finally:
            await upload.close()
        if not size:
            target.unlink(missing_ok=True)
            raise HTTPException(422, f"文件为空：{name}")
        meta = infer_filename_metadata(name)
        meta["version"] = meta["version"] or "未标注"
        sha = digest.hexdigest()
        relative = target.relative_to(root).as_posix()
        language = str(meta.get("language", ""))
        problem = language_problem(language)
        existing = find_content_duplicate(db, user.organization_id, sha)
        file_status, error, duplicate_of = "pending", "", ""
        if problem:
            file_status, error = "scan_failed", problem
        elif existing is not None:
            if language_conflict(existing, language):
                file_status, error = "failed", conflict_message(existing)
            elif existing.status in ("ready", "indexed"):
                file_status, duplicate_of = "duplicate", existing.id
                seen_hashes.setdefault(sha, existing.id)
                seen_languages.setdefault(sha, language)
            else:
                # Not ready yet: the worker reuses this row instead of
                # creating a second document for the same content.
                seen_hashes.setdefault(sha, existing.id)
                seen_languages.setdefault(sha, language)
        elif sha in seen_hashes:
            if normalize_language(seen_languages.get(sha, "")) != normalize_language(language):
                file_status, error = "failed", DUPLICATE_CONFLICT
            else:
                file_status, duplicate_of = "duplicate", seen_hashes[sha]
        else:
            seen_hashes[sha] = relative
            seen_languages[sha] = language
        stored.append({
            "path": relative,
            "name": name,
            "document_id": str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"rag-source:{user.organization_id}:{relative}:{sha}:"
                f"{json.dumps(meta, ensure_ascii=False, sort_keys=True)}")),
            "size_bytes": size,
            "modified_ns": target.stat().st_mtime_ns,
            "sha256": sha,
            "status": file_status,
            "error": error,
            "duplicate_of": duplicate_of,
            "metadata": meta,
        })
    counts = {
        "pending": sum(file["status"] == "pending" for file in stored),
        "duplicate": sum(file["status"] == "duplicate" for file in stored),
        "scan_failed": sum(file["status"] == "scan_failed" for file in stored),
        "failed": sum(file["status"] == "failed" for file in stored),
    }
    job = Job(
        organization_id=user.organization_id,
        kind="rag_index_batch",
        status="queued",
        total=len(stored),
        completed=counts["duplicate"] + counts["scan_failed"] + counts["failed"],
        payload={"source": "upload", "manifest_complete": False},
        result={"files": stored, "counts": counts},
        idempotency_key=f"knowledge-upload:{batch_id}",
        request_hash=hashlib.sha256(
            json.dumps(stored, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest(),
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return rag_source_batch_dict(job, details=True)


@app.post("/api/knowledge/{document_id}/reindex")
def reindex_knowledge(document_id: str, user: User = Depends(editor), db: Session = Depends(get_db)):
    document = owned(db, KnowledgeDocument, document_id, user)
    previous_status = document.status
    document_info = {key: getattr(document, key) for key in (
        "id", "organization_id", "title", "object_key", "language", "domain",
        "product", "model_year", "version", "market", "system",
    )}
    generation_id = uid()
    db.commit()

    def store_asset(data: bytes, filename: str) -> str:
        asset_key = rag_storage.object_key(document_info["organization_id"], "assets", generation_id,
                                           Path(filename).name)
        rag_storage.put(asset_key, data)
        return asset_key

    try:
        content = rag_storage.get(document_info["object_key"])
    except (RAGStorageError, OSError) as exc:
        raise HTTPException(503, "RAG 原始文档无法读取；原始资料仍已保留") from exc
    digest = sha256_bytes(content)
    duplicate = find_content_duplicate(db, document_info["organization_id"], digest,
                                       exclude_id=document_id)
    if duplicate is not None:
        raise HTTPException(409, conflict_message(duplicate))
    try:
        blocks = parse_knowledge_document(document_info["title"], content, document_key=generation_id,
                                          asset_writer=store_asset)
        index_structure_blocks(document_info["organization_id"], generation_id,
                               document_info["title"], blocks,
                               metadata={"language": document_info["language"],
                                         "domain": document_info["domain"],
                                         "product": document_info["product"],
                                         "model_year": document_info["model_year"],
                                         "version": document_info["version"],
                                         "market": document_info["market"],
                                         "system": document_info["system"]})
    except Exception as exc:
        logger.exception("RAG reindex failed document_id=%s generation_id=%s",
                         document_id, generation_id)
        document = db.get(KnowledgeDocument, document_id)
        if document is not None:
            document.status = previous_status if previous_status in ("ready", "indexed") else "failed"
            db.commit()
        raise HTTPException(503, "RAG 重建索引失败；原始资料仍已保留") from exc
    document = db.get(KnowledgeDocument, document_id)
    if document is None:
        raise HTTPException(409, "文档已移除，重建索引未切换")
    document.active_index_id = generation_id
    document.content_sha256 = digest
    document.status = "ready"
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "已存在相同内容，请复用已有文档")
    return public(document, "id title market status")


class SearchInput(BaseModel):
    query: str = Field(min_length=1, max_length=10000)
    domain: str = Field(default="", max_length=100)
    language: str = Field(default="", max_length=10)
    product: str = Field(default="", max_length=128)
    model_year: str = Field(default="", max_length=64)
    version: str = Field(default="", max_length=128)
    market: str = Field(default="", max_length=128)
    system: str = Field(default="", max_length=128)


@app.post("/api/knowledge/search")
def search_knowledge(body: SearchInput, user: User = Depends(current_user), db: Session = Depends(get_db)):
    metadata = {key: value for key, value in body.model_dump().items()
                if key not in ("query", "domain") and value}
    return search(db, user.organization_id, body.query, body.domain, metadata=metadata)
