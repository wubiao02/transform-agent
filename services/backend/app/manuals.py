import hashlib
import json
import time
from collections import Counter
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth import current_user, editor
from .config import settings
from .db import get_db
from .models import Job, ManualAsset, User, uid
from .integrations.model_gateway import ModelError
from .modules import manual_pdf
from .modules.evaluation import (MAX_REFERENCE_ISSUES, SEVERITY_BY_TYPE, SEVERITY_LABELS,
                                 align_blocks, align_pages, char_length, evaluation_metrics,
                                 reference_issues, review_units, summarize_alignment)
from .modules.quality import numeric_layout_issues, visible_layout_issues
from .modules.rag_source_scan import infer_filename_metadata
from .modules.semantic_review import semantic_available, semantic_issues


router = APIRouter(prefix="/api/manuals", tags=["PDF 工作台"])
LANGUAGES = {
    "中文": "zh", "英语": "en", "韩语": "ko", "西班牙语": "es", "西班牙语（欧洲）": "es-ES",
    "西班牙语（拉美）": "es-419", "葡萄牙语": "pt", "葡萄牙语（欧洲）": "pt-PT",
    "葡萄牙语（巴西）": "pt-BR", "德语": "de", "法语": "fr", "意大利语": "it",
    "荷兰语": "nl", "瑞典语": "sv", "挪威语": "no", "波兰语": "pl", "捷克语": "cs",
    "斯洛伐克语": "sk", "斯洛文尼亚语": "sl", "匈牙利语": "hu", "保加利亚语": "bg",
    "克罗地亚语": "hr", "塞尔维亚语": "sr", "希腊语": "el", "希伯来语": "he",
    "阿拉伯语": "ar", "俄语": "ru", "泰语": "th", "印尼语": "id", "马来语": "ms", "日语": "ja",
}


def scoped(db, model, record_id, user):
    record = db.scalar(select(model).where(model.id == record_id, model.organization_id == user.organization_id))
    if record is None:
        raise HTTPException(404, "记录不存在")
    return record


def task_for(db, task_id, user, lock=False):
    statement = select(Job).where(Job.id == task_id, Job.organization_id == user.organization_id)
    task = db.scalar(statement.with_for_update() if lock else statement)
    if task is None:
        raise HTTPException(404, "记录不存在")
    if task.kind != "pdf_translation":
        raise HTTPException(404, "记录不存在")
    return task


def asset_path(asset):
    return Path(settings.storage_dir) / asset.object_key


def output_path(task):
    return Path(settings.storage_dir) / task.organization_id / "results" / f"{task.id}.pdf"


def asset_dict(asset):
    return {"id": asset.id, "name": asset.name, "size_bytes": asset.size, "pages": asset.pages,
            "kind": asset.kind,
            "language": asset.language, "product": asset.product, "version": asset.version,
            "original_id": asset.original_id, "created_at": asset.created_at, "status": "ready"}


def evaluation_view(evaluation):
    # Metrics follow the latest review decisions; evaluations are stored raw.
    # Level makes the S1/S2/S3 classification visible and stable in the UI.
    issues = [{**issue, "level": SEVERITY_LABELS[SEVERITY_BY_TYPE.get(issue.get("type"), 2)]}
              for issue in evaluation.get("issues", [])]
    return {**evaluation, "issues": issues, "metrics": evaluation_metrics(evaluation)}


def task_dict(task, details=False, evaluation_summary=False):
    payload, result = task.payload, task.result or {}
    document_pages = payload.get("document_pages", task.total)
    layout_issues = visible_layout_issues(result.get('layout_issues', []))
    value = {"id": task.id, "file": payload["filename"], "language": payload["language"],
             "source_language": payload.get("source_language", "auto"),
             "source_language_label": next((label for label, code in LANGUAGES.items() if code == payload.get("source_language")), "自动识别"),
             "model_provider": payload.get("model_provider", "demo" if payload.get("demo") else ""),
             "model_name": payload.get("model_name", ""),
             "state": {"running": "processing", "succeeded": "completed"}.get(task.status, task.status),
             "progress": min(100 if task.status == "succeeded" else 99, round(100 * task.completed / max(1, task.total))),
             "pages": document_pages, "translation_pages": task.total, "completed_pages": task.completed,
             "layout": "warning" if layout_issues else "passed" if task.status == "succeeded" else "pending",
             "layout_issue_count": len(layout_issues), "score": None, "created_at": task.created_at,
             "error": task.error, "asset_id": payload["asset_id"], "demo": payload.get("demo", False),
             "evaluations": ([{key: item.get(key) for key in
                               ("id", "created_at", "reference_id", "reference_name", "reference_version",
                                "score", "method")}
                              for item in result.get("evaluations", [])]
                             if evaluation_summary else
                             [evaluation_view(item) for item in result.get("evaluations", [])])}
    if details:
        value.update(pages_data=result.get("pages", []), layout_issues=layout_issues,
                     quality_issues=result.get("quality_issues", []))
    return value


async def save_pdf(file, user, db, **metadata):
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(422, "请上传 PDF 文件")
    asset = ManualAsset(id=uid(), organization_id=user.organization_id, name=Path(file.filename).name[:240],
                        object_key=f"{user.organization_id}/uploads/{uid()}.pdf", size=0, pages=0, **metadata)
    path = asset_path(asset)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                asset.size += len(chunk)
                if asset.size > 500 * 1024 * 1024:
                    raise HTTPException(413, "文件超过 500 MB")
                output.write(chunk)
        try:
            asset.pages = manual_pdf.inspect_pdf(path)
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(422, "PDF 无法解析：" + str(exc)[:160]) from exc
        db.add(asset)
        db.commit()
    except Exception:
        db.rollback()
        path.unlink(missing_ok=True)
        raise
    finally:
        await file.close()
    return asset


@router.post("/uploads", status_code=201)
async def upload(file: UploadFile = File(...), user: User = Depends(editor), db: Session = Depends(get_db)):
    return asset_dict(await save_pdf(file, user, db, kind="source"))


@router.get("/uploads")
def uploads(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return [asset_dict(asset) for asset in db.scalars(select(ManualAsset).where(
        ManualAsset.organization_id == user.organization_id, ManualAsset.kind == "source").order_by(ManualAsset.created_at.desc()).limit(500))]


class TaskInput(BaseModel):
    asset_id: str
    source_language: str = "auto"
    languages: list[str] = Field(min_length=1, max_length=30)
    request_id: str = Field(min_length=1, max_length=100)
    page_limit: int | None = Field(default=None, ge=1, le=3000, strict=True)


@router.post("/tasks", status_code=201)
def create_tasks(body: TaskInput, user: User = Depends(editor), db: Session = Depends(get_db)):
    asset = scoped(db, ManualAsset, body.asset_id, user)
    if asset.kind != "source" or any(language not in LANGUAGES for language in body.languages):
        raise HTTPException(422, "原文件或目标语言无效")
    if body.source_language not in {"auto", *LANGUAGES.values()}:
        raise HTTPException(422, "源语言无效")
    if body.source_language != "auto" and any(LANGUAGES[language] == body.source_language for language in body.languages):
        raise HTTPException(422, "目标语言不能与源语言相同")
    if body.page_limit is not None and body.page_limit > asset.pages:
        raise HTTPException(422, f"翻译页数不能超过文档总页数（{asset.pages} 页）")
    translation_pages = body.page_limit if body.page_limit is not None else asset.pages
    fingerprint_data = [body.asset_id, sorted(set(body.languages))]
    if body.source_language != "auto":
        fingerprint_data.append(body.source_language)
    if translation_pages < asset.pages:
        fingerprint_data.append({"page_limit": translation_pages})
    fingerprint = hashlib.sha256(json.dumps(fingerprint_data).encode()).hexdigest()
    filename_scope = infer_filename_metadata(asset.name)
    rag_scope = {key: filename_scope.get(key, "") for key in
                 ("product", "model_year", "version", "market")}
    existing_query = select(Job).where(Job.organization_id == user.organization_id, Job.kind == "pdf_translation",
                                       Job.idempotency_key.startswith(f"pdf:{body.request_id}:", autoescape=True))
    previous = db.scalars(existing_query).all()
    if any(task.request_hash != fingerprint for task in previous):
        raise HTTPException(409, "同一请求标识已用于不同的任务")
    tasks = []
    for language in dict.fromkeys(body.languages):
        key = f"pdf:{body.request_id}:{language}"
        task = db.scalar(select(Job).where(Job.organization_id == user.organization_id, Job.kind == "pdf_translation", Job.idempotency_key == key))
        if task and task.request_hash != fingerprint:
            raise HTTPException(409, "同一请求标识已用于不同的任务")
        if not task:
            task = Job(organization_id=user.organization_id, kind="pdf_translation", total=translation_pages,
                       payload={"asset_id": asset.id, "filename": asset.name, "language": language,
                                "document_pages": asset.pages,
                                "source_language": body.source_language,
                                "target_language": LANGUAGES[language], "demo": settings.model_provider == "demo",
                                "rag_scope": rag_scope,
                                "model_provider": settings.model_provider,
                                "model_name": settings.ollama_model if settings.model_provider == "ollama" else settings.model_name},
                       idempotency_key=key, request_hash=fingerprint)
            db.add(task)
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                previous = db.scalars(existing_query).all()
                if len(previous) == len(set(body.languages)) and all(task.request_hash == fingerprint for task in previous):
                    return [task_dict(task) for task in previous]
                raise HTTPException(409, "任务同时创建中，请使用相同请求标识重试")
        tasks.append(task)
    db.commit()
    return [task_dict(task) for task in tasks]


_TASK_LIST_CACHE: dict[str, tuple[float, list]] = {}


@router.get("/tasks")
def tasks(user: User = Depends(current_user), db: Session = Depends(get_db)):
    cached = _TASK_LIST_CACHE.get(user.organization_id)
    if cached and cached[0] > time.time():
        return cached[1]
    # Do not load the full result JSON (pages can be tens of MB per task);
    # extract only the small fields the task list needs.
    from types import SimpleNamespace
    from sqlalchemy import func
    if db.bind.dialect.name == "sqlite":
        layout_field = func.json_extract(Job.result, "$.layout_issues")
        evaluation_field = func.json_extract(Job.result, "$.evaluations")
    else:
        layout_field = func.json_extract_path(Job.result, "layout_issues")
        evaluation_field = func.json_extract_path(Job.result, "evaluations")
    rows = db.execute(select(Job.id, Job.payload, Job.status, Job.completed, Job.total, Job.created_at,
                             Job.error, layout_field.label("layout_issues"),
                             evaluation_field.label("evaluations"))
                      .where(Job.organization_id == user.organization_id, Job.kind == "pdf_translation")
                      .order_by(Job.created_at.desc()).limit(500)).all()

    def decoded(value):
        return json.loads(value) if isinstance(value, str) else (value or [])

    items = [task_dict(SimpleNamespace(
        id=row.id, payload=row.payload, status=row.status, completed=row.completed, total=row.total,
        created_at=row.created_at, error=row.error,
        result={"layout_issues": decoded(row.layout_issues), "evaluations": decoded(row.evaluations)}),
        evaluation_summary=True) for row in rows]
    _TASK_LIST_CACHE[user.organization_id] = (time.time() + 20, items)
    return items


@router.get("/tasks/{task_id}")
def task_details(task_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    value = task_dict(task_for(db, task_id, user), details=True)
    sample = db.scalar(select(Job).where(Job.organization_id == user.organization_id,
                                         Job.kind == "semantic_sampling",
                                         Job.idempotency_key == f"semantic-sample:{task_id}"))
    value["semantic_sampling"] = ({"status": sample.status, "result": sample.result or {}}
                                  if sample else None)
    return value


@router.post("/tasks/{task_id}/start")
def start_task(task_id: str, user: User = Depends(editor), db: Session = Depends(get_db)):
    task = task_for(db, task_id, user, lock=True)
    if task.status not in ("queued", "paused", "failed"):
        raise HTTPException(409, "请等待暂停完成后再开始" if task.status == "pausing" else "当前任务无需开始")
    task.status, task.error, task.available_at = "queued", "", time.time()
    task.lease_token, task.lease_until = "", 0
    db.commit()
    return task_dict(task)


@router.post("/tasks/{task_id}/pause")
def pause_task(task_id: str, user: User = Depends(editor), db: Session = Depends(get_db)):
    task = task_for(db, task_id, user, lock=True)
    if task.status in ("paused", "pausing"):
        return task_dict(task)
    if task.status not in ("queued", "running"):
        raise HTTPException(409, "仅排队中或正在翻译的任务可以暂停")
    task.status = "pausing" if task.status == "running" and task.lease_until > time.time() else "paused"
    if task.status == "paused":
        task.lease_token, task.lease_until = "", 0
    db.commit()
    return task_dict(task)


@router.post("/tasks/{task_id}/retry")
def retry(task_id: str, user: User = Depends(editor), db: Session = Depends(get_db)):
    task = task_for(db, task_id, user, lock=True)
    if task.status != "failed":
        raise HTTPException(409, "仅失败的任务可以重试")
    task.status, task.error, task.available_at = "queued", "", time.time()
    db.commit()
    return task_dict(task)


@router.get("/assets/{asset_id}/pdf")
def asset_pdf(asset_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    asset = scoped(db, ManualAsset, asset_id, user)
    return FileResponse(asset_path(asset), media_type="application/pdf", filename=asset.name)


@router.get("/tasks/{task_id}/download")
def download(task_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    task = task_for(db, task_id, user)
    if task.status != "succeeded" or not output_path(task).is_file():
        raise HTTPException(409, "译文尚未生成")
    scope = f"_first-{task.total}-pages" if task.total < task.payload.get("document_pages", task.total) else ""
    return FileResponse(output_path(task), media_type="application/pdf",
                        filename=f"{Path(task.payload['filename']).stem}_{task.payload['target_language']}{scope}.pdf")


@router.get("/tasks/{task_id}/pages/{page}")
def page_preview(task_id: str, page: int, translated: bool = False, user: User = Depends(current_user), db: Session = Depends(get_db)):
    task = task_for(db, task_id, user)
    asset = scoped(db, ManualAsset, task.payload["asset_id"], user)
    if not 1 <= page <= asset.pages:
        raise HTTPException(422, "页码超出范围")
    try:
        if not translated or page > task.total:
            data = manual_pdf.page_image(asset_path(asset), page)
        elif task.status == "succeeded" and output_path(task).is_file():
            data = manual_pdf.page_image(output_path(task), page)
        else:
            record = next((item for item in (task.result or {}).get("pages", []) if item["page"] == page), None)
            if record is None:
                raise HTTPException(409, f"第 {page} 页尚未完成翻译")
            data = manual_pdf.translated_page_image(asset_path(asset), record, (task.result or {}).get("layout_options"))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.get("/references")
def references(user: User = Depends(current_user), db: Session = Depends(get_db)):
    # The library lists both kinds: references uploaded before the workbench entry
    # existed (kind="reference") and references uploaded through a task
    # (kind="comparison"). Both are readable; only the latter is bound to a task.
    return [asset_dict(asset) for asset in db.scalars(select(ManualAsset).where(
        ManualAsset.organization_id == user.organization_id,
        ManualAsset.kind.in_(("reference", "comparison"))
    ).order_by(ManualAsset.created_at.desc()).limit(500))]


class ReferenceMetadataInput(BaseModel):
    filenames: list[str] = Field(min_length=1, max_length=200)


@router.post("/reference-metadata")
def reference_metadata(body: ReferenceMetadataInput, user: User = Depends(editor),
                       db: Session = Depends(get_db)):
    """Infer reference metadata from filenames and suggest the matching source manual."""
    sources = [(asset, infer_filename_metadata(asset.name)) for asset in db.scalars(
        select(ManualAsset).where(ManualAsset.organization_id == user.organization_id,
                                  ManualAsset.kind == "source"))]
    items = []
    for filename in body.filenames:
        meta = infer_filename_metadata(filename)
        language = next((label for label, code in LANGUAGES.items() if code == meta["language"]), "")
        matches = [asset for asset, other in sources
                   if meta["product"] and other["product"].casefold() == meta["product"].casefold()
                   and (not meta["version"] or not other["version"]
                        or other["version"].casefold() == meta["version"].casefold())]
        warnings = list(meta["warnings"])
        if not matches:
            warnings.append("未匹配到对应的原说明书，请手动选择")
        items.append({
            "filename": filename[:240],
            "product": meta["product"],
            "version": meta["version"],
            "language": language,
            "language_code": meta["language"],
            "market": meta["market"],
            "model_year": meta["model_year"],
            "suggested_original_id": matches[0].id if len(matches) == 1 else "",
            "warnings": warnings,
        })
    return items


@router.post("/references", status_code=201)
async def create_reference(file: UploadFile = File(...), language: str = Form(default=""),
                           product: str = Form(default=""), version: str = Form(default=""),
                           original_id: str = Form(default=""),
                           user: User = Depends(editor), db: Session = Depends(get_db)):
    """Store a reference manual without requiring manual metadata entry.

    Missing fields are inferred from the filename; an unlinked reference is
    still parsed and indexed, it simply cannot be used for page alignment.
    """
    inferred = infer_filename_metadata(file.filename or "")
    language = language or next((label for label, code in LANGUAGES.items()
                                 if code == inferred["language"]), "")
    product = product or inferred["product"]
    version = version or inferred["version"] or "未标注"
    if language and language not in LANGUAGES:
        raise HTTPException(422, "不支持的语言")
    if len(product) > 100 or len(version) > 100:
        raise HTTPException(422, "车型或版本名称过长")
    original_id = original_id.strip()
    if original_id:
        original = scoped(db, ManualAsset, original_id, user)
        if original.kind != "source":
            raise HTTPException(422, "关联文件不是原说明书")
    return asset_dict(await save_pdf(file, user, db, kind="reference", language=language,
                                    product=product, version=version, original_id=original_id))


@router.post("/tasks/{task_id}/reference", status_code=201)
async def task_reference(task_id: str, file: UploadFile = File(...), user: User = Depends(editor), db: Session = Depends(get_db)):
    task = task_for(db, task_id, user)
    asset = await save_pdf(file, user, db, kind="comparison", language=task.payload["language"],
                           original_id=task.payload["asset_id"])
    return asset_dict(asset)


class EvaluateInput(BaseModel):
    reference_id: str | None = None


SEMANTIC_TITLES = {
    "语义差异": "译文与原文意思不一致",
    "可能漏译": "译文可能遗漏原文内容",
    "可能多译": "译文可能增加原文没有的内容",
    "未对齐": "译文与原文段落不对应",
}


def semantic_issue(page, block_index, block, reference_text, reference_page, kind, explanation):
    return {"id": f"sem-{page}-{block_index}", "page": page, "type": kind,
            "severity": "待复核", "title": SEMANTIC_TITLES[kind], "explanation": explanation,
            "source": (block.get("source") or "")[:1000],
            "machine": (block.get("text") or "")[:1000], "human": (reference_text or "")[:1000],
            "segment": block_index, "reference_page": reference_page,
            "machine_chars": char_length(block.get("text", "")),
            "human_chars": char_length(reference_text)}


EVALUATION_KIND = "manual_evaluation"


def evaluation_job_view(job):
    result = job.result or {}
    return {"id": job.id, "status": job.status,
            "progress": 100 if job.status == "succeeded" else min(99, max(0, job.completed or 0)),
            "stage": result.get("stage", ""), "error": job.error,
            "evaluation_id": result.get("evaluation_id")}


def active_evaluation_job(db, task_id, reference_id, organization_id):
    jobs = db.scalars(select(Job).where(
        Job.organization_id == organization_id, Job.kind == EVALUATION_KIND,
        Job.status.in_(("queued", "running"))).order_by(Job.created_at.desc())).all()
    return next((job for job in jobs if job.payload.get("task_id") == task_id
                 and job.payload.get("reference_id") == reference_id), None)


def build_evaluation(task, reference, db, progress=None):
    """Build one evaluation. The worker is responsible for persisting it.

    ``progress`` receives (stage, percent) so a long meaning review can report
    progress without exposing the eventual result before it is complete.
    """
    step = progress or (lambda stage, percent: None)
    step("正在准备评估", 2)
    issues = visible_layout_issues(list(task.result.get("quality_issues", []))
                                   + list(task.result.get("translation_issues", [])))
    # Paragraph-level scoring needs an attributable segment; stale page-level
    # notices from older pipelines would otherwise flood the review list.
    issues = [issue for issue in issues
              if issue.get("segment") is not None or issue.get("type") == "译文"]
    similarity = alignment = page_alignment = semantic_summary = None
    pages, reference_flagged, issues_truncated, candidates = [], 0, 0, []
    if reference:
        step("正在读取参考译文", 8)
        if reference.pages < task.total:
            raise HTTPException(422, f"参考文档至少需要 {task.total} 页，请提供覆盖翻译范围的参考译文")
        reference_pages = []
        for index in range(reference.pages):
            reference_pages.append(manual_pdf.page_blocks(asset_path(reference), index))
            if index % 10 == 0:
                step(f"正在读取参考译文 {index + 1}/{reference.pages}",
                     8 + round(12 * (index + 1) / max(1, reference.pages)))
        if not any(reference_pages):
            raise HTTPException(422, "参考译文没有可提取的文字，请上传可复制文本的参考 PDF，而不是扫描件")
        step("正在按内容对齐页面", 22)
        pages_data = task.result.get("pages", [])
        page_pairs = align_pages(
            [[block["text"] for block in page["blocks"]] for page in pages_data],
            [[block["source"] for block in blocks] for blocks in reference_pages])
        mapped = {pair["machine_index"]: pair["reference_index"] for pair in page_pairs
                  if pair["machine_index"] is not None and pair["reference_index"] is not None}
        page_similarity = {pair["machine_index"]: pair["similarity"] for pair in page_pairs
                           if pair["machine_index"] is not None and pair["reference_index"] is not None}
        reference_only_pages = [index + 1 for index, blocks in enumerate(reference_pages)
                                if index not in set(mapped.values()) and blocks]
        page_alignment = {"machine_pages": len(pages_data), "reference_pages": len(reference_pages),
                          "matched_pages": len(mapped), "reference_only_pages": reference_only_pages}

        # Page matching is used to decide which pages merit semantic review;
        # paragraph coverage/similarity is calculated separately for reporting.
        paragraph_pairs = []
        paragraph_alignment_by_page = {}
        paragraph_pairs_by_page = {}
        machine_offset = reference_offset = 0
        for page_index, page in enumerate(pages_data):
            machine_blocks = page["blocks"]
            reference_index = mapped.get(page_index)
            reference_blocks = (reference_pages[reference_index]
                                if reference_index is not None else [])
            if reference_index is None:
                pairs = [{"machine_index": index, "reference_index": None,
                          "similarity": 0.0} for index in range(len(machine_blocks))]
            else:
                pairs = align_blocks(
                    [block.get("text", "") for block in machine_blocks],
                    [block.get("source", "") for block in reference_blocks])
            paragraph_pairs_by_page[page_index] = pairs
            paragraph_alignment_by_page[page_index] = summarize_alignment(pairs)
            gap_pairs = [pair for pair in pairs
                         if (pair["machine_index"] is None) != (pair["reference_index"] is None)]
            if gap_pairs:
                candidates.extend(reference_issues(
                    page["page"], machine_blocks, reference_blocks, gap_pairs,
                    reference_index + 1 if reference_index is not None else None))
            for pair in pairs:
                paragraph_pairs.append({
                    "machine_index": (machine_offset + pair["machine_index"]
                                      if pair["machine_index"] is not None else None),
                    "reference_index": (reference_offset + pair["reference_index"]
                                        if pair["reference_index"] is not None else None),
                    "similarity": pair["similarity"],
                })
            machine_offset += len(machine_blocks)
            reference_offset += len(reference_blocks)
        alignment = summarize_alignment(paragraph_pairs)
        similarity = alignment["similarity"] if alignment["matched"] else None

        # The reference is an independent translation: paragraph splitting and
        # wording are not comparable. Only low-similarity pages are worth a
        # meaning review, and the model decides from source + translation;
        # surface similarity never becomes an issue by itself.
        reviewable = sorted(
            (page_similarity.get(page_index, 0.0), page_index, reference_index)
            for page_index, reference_index in mapped.items()
            if pages_data[page_index]["blocks"] and reference_pages[reference_index]
            and page_similarity.get(page_index, 0.0) < settings.semantic_page_threshold)
        limit = settings.semantic_max_pages if settings.semantic_max_pages > 0 else len(reviewable)
        selected = reviewable[:limit]
        reviewed = failed = 0
        last_error = ""
        consecutive = 0
        if semantic_available():
            for _, page_index, reference_index in selected:
                step(f"正在复核可疑页 {reviewed + 1}/{len(selected)}",
                     30 + round(60 * reviewed / max(1, len(selected))))
                page = pages_data[page_index]
                reference_blocks = reference_pages[reference_index]
                display_reference = "\n".join(block.get("source", "") for block in reference_blocks)
                try:
                    findings = semantic_issues(
                        page["blocks"],
                        source_language=task.payload.get("source_language", "auto"),
                        target_language=task.payload.get("language", ""),
                        domain=task.payload.get("domain", "technical manual"),
                        heartbeat=lambda: step(
                            f"正在复核可疑页 {reviewed + 1}/{len(selected)}",
                            30 + round(60 * reviewed / max(1, len(selected)))))
                except ModelError as exc:
                    failed += 1
                    consecutive += 1
                    last_error = str(exc)
                    if consecutive >= 3:
                        break
                    continue
                consecutive = 0
                reviewed += 1
                for finding in findings:
                    block_index = finding["index"]
                    candidates.append(semantic_issue(
                        page["page"], block_index, page["blocks"][block_index],
                        display_reference, reference_index + 1,
                        finding["type"], finding["explanation"]))
        step("正在整理评估结果", 94)
        reference_flagged = len(candidates)
        if not semantic_available():
            semantic_status = "unavailable"
        elif not selected:
            semantic_status = "ok"
        elif failed and not reviewed:
            semantic_status = "failed"
        elif failed or len(selected) < len(reviewable):
            semantic_status = "partial"
        else:
            semantic_status = "ok"
        semantic_summary = {
            "status": semantic_status, "threshold": settings.semantic_page_threshold,
            "candidate_pages": len(reviewable), "reviewed_pages": reviewed,
            "failed_pages": failed, "skipped_pages": len(reviewable) - len(selected),
            "error": last_error,
        }

        candidates.sort(key=lambda issue: (issue["page"],
                                           issue["segment"] if issue["segment"] is not None else 10 ** 9))
        issues.extend(candidates[:MAX_REFERENCE_ISSUES])
        issues_truncated = max(0, reference_flagged - MAX_REFERENCE_ISSUES)
        flagged_by_page = Counter(issue["page"] for issue in candidates)
        for page_index, page in enumerate(pages_data):
            reference_index = mapped.get(page_index)
            reference_blocks = reference_pages[reference_index] if reference_index is not None else []
            segment_alignment = paragraph_alignment_by_page[page_index]
            local_pairs = paragraph_pairs_by_page[page_index]
            unaligned_machine = [pair["machine_index"] for pair in local_pairs
                                 if pair["machine_index"] is not None
                                 and pair["reference_index"] is None]
            pages.append({"page": page["page"],
                          "reference_page": reference_index + 1 if reference_index is not None else None,
                          "unaligned_machine_segments": unaligned_machine,
                          "machine_segments": len(page["blocks"]),
                          "reference_segments": len(reference_blocks),
                          "matched": segment_alignment["matched"],
                          "unmatched_machine": segment_alignment["unmatched_machine"],
                          "unmatched_reference": segment_alignment["unmatched_reference"],
                          "coverage": segment_alignment["coverage"],
                          "similarity": segment_alignment["similarity"],
                          "segment_lengths": [char_length(block.get("text", "")) for block in page["blocks"]],
                          "flagged": flagged_by_page.get(page["page"], 0)})
    if not reference:
        method = "规则检查（非语义质量评分）"
    elif semantic_summary["status"] == "unavailable":
        method = "页级内容对齐 + 规则检查（演示模式未执行参考语义复核）"
    elif semantic_summary["candidate_pages"] == 0:
        method = "页级内容对齐 + 页相似度预筛；页面内容一致，未触发语义复核"
    elif semantic_summary["reviewed_pages"]:
        method = (f"页级内容对齐 + 页相似度预筛（<{round(settings.semantic_page_threshold * 100)}%）"
                  " + 模型语义复核；忽略措辞、分段、长度与格式差异")
    else:
        method = "页级内容对齐 + 页相似度预筛；参考语义复核未完成"
    step("正在生成评估报告", 98)
    return {"id": uid(), "created_at": time.time(), "reference_id": reference.id if reference else None,
            "reference_name": reference.name if reference else None,
            "reference_version": reference.version if reference else None,
            "method": method, "score": None, "similarity": similarity,
            "alignment": alignment, "pages": pages, "page_alignment": page_alignment,
            "semantic_review": semantic_summary,
            "unaligned_segments": [[page["page"], segment] for page in pages
                                    for segment in page["unaligned_machine_segments"]],
            "reference_flagged": reference_flagged, "issues_truncated": issues_truncated,
            "review_unit_total": review_units(issues + candidates),
            "issues": issues, "reviews": {}}


@router.post("/tasks/{task_id}/evaluate", status_code=202)
def evaluate(task_id: str, body: EvaluateInput, user: User = Depends(editor), db: Session = Depends(get_db)):
    task = task_for(db, task_id, user, lock=True)
    if task.status != "succeeded":
        raise HTTPException(409, "请等待翻译完成后再评估")
    reference = scoped(db, ManualAsset, body.reference_id, user) if body.reference_id else db.scalar(select(ManualAsset).where(
        ManualAsset.organization_id == user.organization_id, ManualAsset.kind.in_(("reference", "comparison")),
        ManualAsset.original_id == task.payload["asset_id"], ManualAsset.language == task.payload["language"])
        .order_by(ManualAsset.created_at.desc()).limit(1))
    if reference and (reference.kind not in ("reference", "comparison") or reference.original_id != task.payload["asset_id"] or reference.language != task.payload["language"]):
        raise HTTPException(422, "参考文档与原文件或目标语言不匹配")
    existing = active_evaluation_job(db, task.id, reference.id if reference else None, user.organization_id)
    if existing:
        return evaluation_job_view(existing)
    payload = {"task_id": task.id, "reference_id": reference.id if reference else None}
    job = Job(id=uid(), organization_id=user.organization_id, kind=EVALUATION_KIND,
              status="queued", payload=payload, total=100, completed=0,
              idempotency_key=uid(),
              request_hash=hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest())
    db.add(job)
    db.commit()
    return evaluation_job_view(job)


@router.get("/tasks/{task_id}/evaluate/{job_id}")
def evaluation_status(task_id: str, job_id: str, user: User = Depends(editor), db: Session = Depends(get_db)):
    job = db.scalar(select(Job).where(Job.id == job_id, Job.organization_id == user.organization_id,
                                      Job.kind == EVALUATION_KIND))
    if job is None or job.payload.get("task_id") != task_id:
        raise HTTPException(404, "评估任务不存在")
    value = evaluation_job_view(job)
    if job.status == "succeeded":
        task = task_for(db, task_id, user)
        evaluation_id = (job.result or {}).get("evaluation_id")
        evaluation = next((item for item in task.result.get("evaluations", [])
                           if item.get("id") == evaluation_id), None)
        value["evaluation"] = evaluation_view(evaluation) if evaluation else None
    return value


class ReviewInput(BaseModel):
    evaluation_id: str
    issue_id: str
    decision: Literal["确认问题", "忽略", "待复核"]


@router.post("/tasks/{task_id}/review")
def review(task_id: str, body: ReviewInput, user: User = Depends(editor), db: Session = Depends(get_db)):
    task = task_for(db, task_id, user, lock=True)
    evaluations = json.loads(json.dumps(task.result.get("evaluations", [])))
    evaluation = next((e for e in evaluations if e["id"] == body.evaluation_id), None)
    if not evaluation or not any(issue["id"] == body.issue_id for issue in evaluation["issues"]):
        raise HTTPException(404, "评估或问题不存在")
    evaluation["reviews"][body.issue_id] = body.decision
    task.result = {**task.result, "evaluations": evaluations}
    db.commit()
    return evaluation_view(evaluation)


class LayoutInput(BaseModel):
    font: bool = True
    lineHeight: bool = True
    textBox: bool = True


@router.post("/tasks/{task_id}/layout")
def adjust_layout(task_id: str, body: LayoutInput, user: User = Depends(editor), db: Session = Depends(get_db)):
    if not any(body.model_dump().values()):
        raise HTTPException(422, "请至少选择一项版式调整")
    task = task_for(db, task_id, user, lock=True)
    if task.status != "succeeded":
        raise HTTPException(409, "译文尚未生成")
    asset = scoped(db, ManualAsset, task.payload["asset_id"], user)
    # Translation defects are review records too; re-rendering must not drop them.
    issues = (numeric_layout_issues(task.result["pages"]) + task.result.get("translation_issues", [])
              + manual_pdf.render_translation(asset_path(asset), output_path(task), task.result["pages"],
                                              body.model_dump()))
    task.result = {**task.result, "layout_issues": issues, "layout_options": body.model_dump(), "layout_updated_at": time.time()}
    db.commit()
    return task_dict(task, details=True)
