"""Durable database queue, with leased claims and page checkpoints."""
import hashlib
import json
import logging
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from threading import Event, Thread

from sqlalchemy import and_, case, or_, select, update

from .config import settings
from .db import SessionLocal
from .integrations.rag_storage import rag_storage
from .integrations.model_gateway import (ModelError, ModelOutputError, retry_translation,
                                         translate, translate_batch,
                                         translate_cross_page_candidate, valid_translation)
from .manuals import asset_path, build_evaluation, output_path
from .models import Job, KnowledgeDocument, ManualAsset, uid
from .modules import manual_pdf
from .modules.document_structure import (attach_context, build_cross_page_candidate, cache_key,
                                         page_audit, validate_cross_page_translation_mapping)
from .modules.quality import numeric_layout_issues
from .modules.rule_engine import check_block, check_page
from .modules.disposal import dispose_pages, enqueue_semantic_sampling
from .modules.semantic_review import semantic_available, semantic_issues
from .modules.retrieval import (exact_memory_candidates, glossary, search,
                                select_exact_memory)
from .modules.knowledge_dedup import (conflict_message, find_content_duplicate,
                                      language_conflict, language_problem)
from .modules.rag_indexing import index_structure_blocks
from .modules.rag_parsing import parse_knowledge_document
from .modules.rag_source_scan import list_supported_source_paths

logger = logging.getLogger(__name__)
LEASE_SECONDS = max(900, settings.model_timeout * 2)
MAX_RAG_EXPANSION_CHARS = 4000
# Stop a runaway model that keeps producing unusable output instead of burning the whole document.
MAX_CONSECUTIVE_DEFECTS = 5
WORK_KINDS = ("pdf_translation", "manual_evaluation", "rag_index_batch", "semantic_sampling")
LEASE_RENEW_INTERVAL = 30


class TaskPaused(Exception):
    """A cooperative pause acknowledged at a safe checkpoint."""


class TaskLeaseLost(RuntimeError):
    """The worker no longer owns the task lease."""


def parse_worker_kinds(value):
    kinds = tuple(dict.fromkeys(part.strip() for part in value.split(","))) if isinstance(value, str) else tuple(value)
    if not kinds or any(kind not in WORK_KINDS for kind in kinds):
        raise ValueError("WORKER_KINDS 必须显式指定有效任务类型：" + ",".join(WORK_KINDS))
    return kinds


def worker_event(event, **fields):
    logger.info("worker_event %s", json.dumps(
        {"event": event, "worker_pid": os.getpid(), **fields}, ensure_ascii=False, sort_keys=True))


def claim(kinds=None):
    # The unfiltered default is kept for in-process tools/tests. main() always
    # validates explicit configuration before entering the consumer loop.
    kinds = parse_worker_kinds(WORK_KINDS if kinds is None else kinds)
    now = time.time()
    available = or_(and_(Job.status == "queued", Job.available_at <= now),
                    and_(Job.status == "running", Job.lease_until < now))
    with SessionLocal() as db:
        # A worker that disappeared while pausing must not leave the task stuck.
        db.execute(update(Job).where(Job.kind.in_(tuple(kind for kind in kinds
                                                       if kind in ("pdf_translation", "rag_index_batch"))),
                                     Job.status == "pausing", Job.lease_until < now)
                   .values(status="paused", lease_until=0, lease_token=""))
        db.commit()
        # User-facing translation/evaluation work goes first; read-only semantic
        # sampling is background and must never delay it.
        background = case((Job.kind == "semantic_sampling", 1), else_=0)
        statement = (select(Job.id, Job.kind, Job.status, Job.available_at, Job.attempt)
                     .where(Job.kind.in_(kinds), available)
                     .order_by(background, Job.created_at, Job.id).limit(1))
        if db.get_bind().dialect.name == "postgresql":
            statement = statement.with_for_update(skip_locked=True)
        row = db.execute(statement).first()
        if not row:
            return None
        token = uid()
        changed = db.execute(update(Job).where(Job.id == row.id, available).values(
            status="running", lease_token=token, lease_until=now + LEASE_SECONDS, attempt=Job.attempt + 1))
        db.commit()
        if changed.rowcount:
            worker_event("job_claimed", job_id=row.id, kind=row.kind, pool=list(kinds),
                         attempt=row.attempt + 1, reclaimed=row.status == "running",
                         queue_wait_ms=round(max(0, now - row.available_at) * 1000)
                         if row.status == "queued" else None)
        return (row.id, token) if changed.rowcount else None


def acknowledge_pause(db, task_id, token, **values):
    saved = {key: value for key, value in values.items() if key != "status"}
    changed = db.execute(update(Job).where(Job.id == task_id, Job.lease_token == token, Job.status == "pausing")
                         .where(Job.lease_until > time.time())
                         .values(**saved, status="paused", lease_until=0, lease_token=""))
    db.commit()
    return bool(changed.rowcount)


def checkpoint(db, task_id, token, **values):
    changed = db.execute(update(Job).where(Job.id == task_id, Job.lease_token == token, Job.status == "running")
                         .where(Job.lease_until > time.time())
                         .values(lease_until=time.time() + LEASE_SECONDS, **values))
    db.commit()
    if not changed.rowcount:
        if acknowledge_pause(db, task_id, token, **values):
            raise TaskPaused()
        raise TaskLeaseLost("任务租约已失效")


def finish_review_job(job_id, token, task_id, result, *, evaluation=None, issues=None):
    """Fence ownership and merge into the latest parent JSON in one transaction."""
    with SessionLocal() as db:
        changed = db.execute(update(Job).where(
            Job.id == job_id, Job.lease_token == token, Job.status == "running",
            Job.kind.in_(("manual_evaluation", "semantic_sampling")),
            Job.lease_until > time.time()).values(
                status="succeeded", completed=100, lease_until=0, lease_token="", result=result))
        if not changed.rowcount:
            db.rollback()
            raise TaskLeaseLost("任务租约已失效")
        job = db.get(Job, job_id)
        if job.payload.get("task_id") != task_id:
            raise RuntimeError("评估任务与翻译任务不匹配")
        task = db.scalar(select(Job).where(
            Job.id == task_id, Job.kind == "pdf_translation",
            Job.organization_id == job.organization_id).with_for_update())
        if not task or task.status != "succeeded":
            raise RuntimeError("翻译任务不存在或尚未完成")
        latest = dict(task.result or {})
        if evaluation is not None:
            evaluations = list(latest.get("evaluations", []))
            if not any(item.get("id") == evaluation["id"] for item in evaluations):
                evaluations.append(evaluation)
            latest["evaluations"] = evaluations
        if issues is not None:
            merged = list(latest.get("quality_issues", []))
            seen = {item.get("id") for item in merged}
            added = 0
            for issue in issues:
                if issue["id"] not in seen:
                    merged.append(issue)
                    seen.add(issue["id"])
                    added += 1
            latest["quality_issues"] = merged
            job.result = {**result, "added": added}
        if evaluation is not None or issues is not None:
            task.result = latest
        db.commit()


@contextmanager
def maintain_parse_lease(task_id, token):
    """Renew a long synchronous parse using an independent database session.

    The helper thread never processes jobs. Failures propagate before parsed
    content can be indexed; asset callbacks also check for lost ownership.
    """
    stop = Event()
    failures = []

    def renew():
        with SessionLocal() as db:
            checkpoint(db, task_id, token)

    def check():
        if failures:
            raise failures[0]

    def pulse():
        while not stop.wait(LEASE_RENEW_INTERVAL):
            try:
                renew()
            except Exception as exc:
                failures.append(exc)
                logger.warning("parse lease renewal stopped for %s: %s", task_id, type(exc).__name__)
                return

    renew()
    thread = Thread(target=pulse, name="parse-lease", daemon=True)
    thread.start()
    try:
        yield check
    finally:
        stop.set()
        thread.join(timeout=1)
        check()
        renew()


def _reference_citations(references):
    """Persist only source identifiers and locations, not full retrieved text."""
    return [{key: reference[key] for key in (
        "chunk_id", "document_id", "title", "position", "pages", "chapter_path", "scores")
        if key in reference} for reference in references]


def _memory_provenance(memory, citations):
    return {
        "provider": "approved_translation_memory",
        "revision_id": memory.revision_id,
        "precedence": "approved_memory_over_rag",
        "rag_reference_ids": [item["chunk_id"] for item in citations if item.get("chunk_id")],
        # This records competing evidence sources, not a claimed semantic contradiction.
        "rag_precedence_conflict": bool(citations),
    }


def _rag_query_with_audit(source, context=None):
    """Build a bounded-context RAG query and text-free context audit metadata."""
    context = context if isinstance(context, dict) else {}
    parts = []
    context_sources = []
    truncated_fields = []
    section = context.get("section")
    if isinstance(section, str) and section.strip():
        section = section.strip()
        parts.append(f"Section: {section[:80]}")
        context_sources.append("section")
        if len(section) > 80:
            truncated_fields.append("section")
    previous_key, previous = next(((key, context.get(key).strip()) for key in
                                   ("previous_source", "previous_page_source")
                                   if isinstance(context.get(key), str) and context.get(key).strip()),
                                  (None, None))
    if previous is not None:
        parts.append(f"Previous context: {previous[-80:]}")
        context_sources.append(previous_key)
        if len(previous) > 80:
            truncated_fields.append(previous_key)
    parts.append(f"Source: {source}")
    following_key, following = next(((key, context.get(key).strip()) for key in
                                     ("next_source", "next_page_source")
                                     if isinstance(context.get(key), str) and context.get(key).strip()),
                                    (None, None))
    if following is not None:
        parts.append(f"Next context: {following[:80]}")
        context_sources.append(following_key)
        if len(following) > 80:
            truncated_fields.append(following_key)
    row_cells = context.get("row_cells")
    if isinstance(row_cells, list):
        row_values = [cell["source"].strip() for cell in row_cells[:3]
                      if isinstance(cell, dict) and isinstance(cell.get("source"), str)
                      and cell["source"].strip()]
        if any(len(value) > 40 for value in row_values):
            truncated_fields.append("row_cells.source")
        if any(isinstance(cell, dict) and isinstance(cell.get("source"), str)
               and cell["source"].strip() for cell in row_cells[3:]):
            truncated_fields.append("row_cells.count")
        row_text = " | ".join(value[:40] for value in row_values)
        if row_text:
            parts.append(f"Table row context: {row_text}")
            context_sources.append("row_cells")
    return "\n".join(parts), {
        "context_sources": sorted(context_sources),
        "truncated_fields": sorted(truncated_fields),
    }


def _rag_query_text(source, context=None):
    """Add bounded structural context to retrieval without changing translation source."""
    return _rag_query_with_audit(source, context)[0]


def _make_rag_query_expander(source_language, target_language, terms, provider):
    """Create a lazy target-language query translator only for explicit language pairs."""
    if (provider == "demo" or not source_language or source_language == "auto"
            or source_language == target_language):
        return None

    def expand(query):
        if not isinstance(query, str) or not query.strip() or len(query) > MAX_RAG_EXPANSION_CHARS:
            logger.info("RAG query expansion skipped reason=empty_or_too_long query_chars=%s",
                        len(query) if isinstance(query, str) else None)
            return None
        try:
            result = translate(query, source_language, target_language, terms, [], "汽车说明书",
                               purpose="retrieval_query")
        except Exception as exc:
            logger.warning("RAG query expansion failed source_language=%s target_language=%s "
                           "error_type=%s retryable=%s", source_language, target_language,
                           type(exc).__name__, bool(getattr(exc, "retryable", False)))
            return None
        translated = result.get("text") if isinstance(result, dict) else None
        translated = translated.strip() if isinstance(translated, str) else ""
        if not translated or len(translated) > MAX_RAG_EXPANSION_CHARS or translated == query.strip():
            logger.warning("RAG query expansion rejected source_language=%s target_language=%s "
                           "input_chars=%s output_chars=%s", source_language, target_language,
                           len(query), len(translated))
            return None
        logger.info("RAG query expansion completed source_language=%s target_language=%s "
                    "input_chars=%s output_chars=%s duration_ms=%s", source_language, target_language,
                    len(query), len(translated), result.get("duration_ms"))
        return translated

    return expand


def process(task_id, token):
    with SessionLocal() as db:
        task = db.get(Job, task_id)
        asset = db.get(ManualAsset, task.payload["asset_id"])
        if not asset or asset.organization_id != task.organization_id:
            raise RuntimeError("原文件不存在")
        pages = list(task.result.get("pages", []))
        quality_issues = list(task.result.get("quality_issues", []))
        translation_issues = list(task.result.get("translation_issues", []))
        issue_ids = {issue.get("id") for issue in translation_issues}
        consecutive_defects = 0
        target = task.payload["target_language"]
        source_language = task.payload.get("source_language", "auto")
        provider = task.payload.get("model_provider", "demo" if task.payload.get("demo") else settings.model_provider)
        model = settings.ollama_model if settings.model_provider == "ollama" else settings.model_name
        if provider != settings.model_provider or task.payload.get("model_name", model) != model:
            raise RuntimeError("模型配置已变更，请创建新的翻译任务，避免混用不同模型的译文")
        # Old checkpoints may predate output validation. Never seed the cache
        # with broken translations, or skip their pages when resuming a task.
        if provider != "demo":
            for index, page in enumerate(pages):
                if any(not valid_translation(b["source"], b.get("text"), target) for b in page["blocks"]):
                    pages = pages[:index]
                    quality_issues = [issue for issue in quality_issues if issue.get("page", 0) <= index]
                    translation_issues = [issue for issue in translation_issues if issue.get("page", 0) <= index]
                    issue_ids = {issue.get("id") for issue in translation_issues}
                    checkpoint(db, task_id, token, completed=len(pages),
                               result={"pages": pages, "quality_issues": quality_issues,
                                       "translation_issues": translation_issues,
                                       "layout_issues": numeric_layout_issues(pages) + translation_issues})
                    break
        terms = glossary(db, task.organization_id, "zh" if source_language == "auto" else source_language, target, "通用")
        rag_scope = dict(task.payload.get("rag_scope") or {})
        rag_scope["product"] = asset.product or rag_scope.get("product", "")
        rag_scope["version"] = asset.version or rag_scope.get("version", "")
        rag_scope.setdefault("model_year", "")
        rag_scope.setdefault("market", "")
        # RAG references must match the language being produced, not the source PDF.
        rag_scope["language"] = target
        rag_query_expander = _make_rag_query_expander(source_language, target, terms, provider)

        def rag_references(source_text, context=None, *, preformatted=False, query_units=None):
            if preformatted:
                query_text = source_text
                audit_details = [
                    _rag_query_with_audit(unit["source"], unit.get("context"))[1]
                    for unit in (query_units or [])
                ]
            else:
                query_text, details = _rag_query_with_audit(source_text, context)
                audit_details = [details]
            logger.info("RAG query audit=%s", {
                "task_id": task_id,
                "query_chars": len(query_text),
                "source_count": len(query_units) if query_units is not None else 1,
                "context_sources": sorted({source for details in audit_details
                                            for source in details["context_sources"]}),
                "truncated_fields": sorted({field for details in audit_details
                                             for field in details["truncated_fields"]}),
                "query_mode": "batch" if preformatted else "single",
            })
            return search(db, task.organization_id, query_text,
                          "汽车说明书", metadata=rag_scope, query_expander=rag_query_expander)

        memory_candidates = exact_memory_candidates(
            db, task.organization_id, "zh" if source_language == "auto" else source_language,
            target, "汽车说明书")

        def resolve_memory(block):
            memory = select_exact_memory(block["source"], memory_candidates, terms)
            if memory is None:
                return None
            refs = rag_references(block["source"], block.get("context"))
            citations = _reference_citations(refs)
            provenance = _memory_provenance(memory, citations)
            logger.info("translation evidence audit=%s", {
                "source": "approved_translation_memory",
                "memory_revision_id": memory.revision_id,
                "rag_citations": citations,
                "rag_precedence_conflict": provenance["rag_precedence_conflict"],
                "semantic_conflict_inferred": False,
            })
            return {"memory": memory, "provenance": provenance, "references": citations}

        failed_positions = {(issue.get('page'), issue.get('segment')) for issue in translation_issues}
        cache = {cache_key(b): b["text"] for page in pages for index, b in enumerate(page["blocks"])
                 if not b.get('structure_version') or (page['page'], index) not in failed_positions}
        margins = None
        next_blocks = None
        for page_index in range(len(pages), task.total):
            blocks = next_blocks if next_blocks is not None else manual_pdf.page_blocks(
                asset_path(asset), page_index, **({'margins': margins} if margins is not None else {}))
            next_blocks = None
            if not blocks:
                quality_issues.append({"id": f"empty-{page_index}", "page": page_index + 1, "type": "文字提取",
                                       "severity": "待复核", "title": "本页没有可提取的文字",
                                       "explanation": "可能是纯图片页，原页面已保留；扫描文字需 OCR。", "source": "", "machine": "", "human": ""})
            if any(b.get('structure_version') for b in blocks):
                if margins is None:
                    margins = manual_pdf.recurring_margins(asset_path(asset), heartbeat=lambda: checkpoint(db, task_id, token))
                    blocks = manual_pdf.page_blocks(asset_path(asset), page_index, margins=margins)
                if page_index + 1 < task.total:
                    checkpoint(db, task_id, token)
                    next_blocks = manual_pdf.page_blocks(asset_path(asset), page_index + 1, margins=margins)
                attach_context(blocks, pages[-1]['blocks'] if pages else (), next_blocks or ())
            memory_by_key = {}
            references_by_key = {}
            for block in blocks:
                key = cache_key(block)
                if key not in memory_by_key:
                    decision = resolve_memory(block)
                    memory_by_key[key] = decision
                    if decision:
                        references_by_key[key] = {"citations": decision["references"], "scope": "segment"}
                        cache[key] = decision["memory"].target
            cross_page_candidates = []
            if pages and any(b.get('structure_version') for b in blocks):
                candidate = build_cross_page_candidate(pages[-1].get('blocks', ()), blocks)
                if candidate:
                    cross_page_candidates.append(candidate)
            cross_page_translations = {}
            cross_page_previous = None
            if cross_page_candidates and provider != 'demo':
                candidate = cross_page_candidates[0]
                members = candidate['members']
                previous_blocks = pages[-1].get('blocks', ())
                previous_matches = [(index, block) for index, block in enumerate(previous_blocks)
                                    if block.get('unit_id') == members[0]['segment_id']]
                current_matches = [(index, block) for index, block in enumerate(blocks)
                                   if block.get('unit_id') == members[1]['segment_id']]
                mapping_valid = (
                    len(previous_matches) == len(current_matches) == 1
                    and previous_matches[0][1].get('source') == members[0]['source']
                    and current_matches[0][1].get('source') == members[1]['source']
                    and members[0]['page'] == pages[-1].get('page')
                    and members[1]['page'] == page_index + 1
                )
                if not mapping_valid:
                    candidate['status'] = 'source_mapping_failed'
                else:
                    previous_index, previous_block = previous_matches[0]
                    current_block = current_matches[0][1]
                    previous_memory = resolve_memory(previous_block)
                    current_memory = memory_by_key.get(cache_key(current_block))
                    if previous_memory:
                        previous_key = cache_key(previous_block)
                        previous_block = {**previous_block, "text": previous_memory["memory"].target,
                                          "references": previous_memory["references"],
                                          "reference_scope": "segment",
                                          "translation_provenance": previous_memory["provenance"]}
                        previous_block.pop("numeric_review", None)
                        pages[-1]["blocks"][previous_index] = previous_block
                        previous_page_number = pages[-1]["page"]
                        issue_id = f"output-{previous_page_number - 1}-{previous_index}"
                        translation_issues[:] = [issue for issue in translation_issues
                                                 if issue.get("id") != issue_id]
                        issue_ids.discard(issue_id)
                        quality_issues[:] = [issue for issue in quality_issues
                                             if not (issue.get("page") == previous_page_number
                                                     and issue.get("segment") == previous_index)]
                        quality_issues.extend(check_block(
                            previous_block["source"], previous_block["text"], terms=terms,
                            source_language=source_language, target_language=target,
                            page=previous_page_number, segment=previous_index))
                    if previous_memory or current_memory:
                        candidate['status'] = 'approved_memory_precedence'
                    else:
                        checkpoint(db, task_id, token)
                        references = rag_references(candidate['source'], current_block.get('context'))
                        citations = _reference_citations(references)
                        references_by_key[cache_key(previous_block)] = {
                            "citations": citations, "scope": "cross_page_candidate"}
                        references_by_key[cache_key(current_block)] = {
                            "citations": citations, "scope": "cross_page_candidate"}
                        try:
                            decision = translate_cross_page_candidate(
                                members, source_language, target, terms, references, '汽车说明书')
                        except ModelError:
                            candidate['status'] = 'model_decision_failed'
                        else:
                            candidate['model_decision_reason'] = decision['reason'][:300]
                            if decision['continues']:
                                try:
                                    validate_cross_page_translation_mapping(
                                        candidate, decision['translations'], previous_blocks, blocks)
                                except (KeyError, TypeError, ValueError):
                                    candidate['status'] = 'translation_mapping_failed'
                                else:
                                    candidate['status'] = 'model_classified_continuation'
                                    candidate['translation_mode'] = 'joint_by_segment_id'
                                    cross_page_translations = decision['translations']
                                    cross_page_previous = previous_matches[0][0]
                            else:
                                candidate['status'] = 'model_classified_separate_content'
                        checkpoint(db, task_id, token)
            structure = page_audit(blocks)
            translated_blocks = []
            defects_by_key = {}
            if settings.model_provider == "ollama":
                pending_by_key = {}
                for block in blocks:
                    key = cache_key(block)
                    if (key not in cache and block.get('unit_id') not in cross_page_translations
                            and block.get('disposition') != 'preserve'
                            and re.search(r"[^\W\d_]", block['source'])):
                        pending_by_key.setdefault(key, block)
                pending = list(pending_by_key.values())
                for start in range(0, len(pending), 12):
                    checkpoint(db, task_id, token)
                    batch_units = pending[start:start + 12]
                    batch = [b['source'] for b in batch_units]
                    retrieval_query = "\n---\n".join(
                        _rag_query_text(unit['source'], unit.get('context')) for unit in batch_units)
                    references = rag_references(retrieval_query, preformatted=True,
                                                query_units=batch_units)
                    citations = _reference_citations(references)
                    for unit in batch_units:
                        unit_key = cache_key(unit)
                        references_by_key[unit_key] = {"citations": citations, "scope": "translation_batch"}
                    def record_defect(defect):
                        # Index disambiguates identical sources with different contexts.
                        index = defect.get('index')
                        unit = batch_units[index] if index is not None else next(
                            b for b in batch_units if b['source'] == defect['source'])
                        defects_by_key.setdefault(cache_key(unit), defect)
                    context_args = {'contexts': [b.get('context', {}) for b in batch_units]} if structure else {}
                    try:
                        texts = translate_batch(batch, source_language, target, terms, references, "汽车说明书",
                                                heartbeat=lambda: checkpoint(db, task_id, token),
                                                on_defect=record_defect, **context_args)
                    except ModelOutputError as exc:
                        exc.page = page_index + 1
                        raise
                    if len(texts) != len(batch_units):
                        raise ModelOutputError('翻译单元返回数量不一致，未保存错位结果')
                    cache.update((cache_key(b), text) for b, text in zip(batch_units, texts))
            for index, block in enumerate(blocks):
                # Refresh the lease around every external call, including long pages.
                checkpoint(db, task_id, token)
                key = cache_key(block)
                context_args = {'context': block['context']} if block.get('structure_version') else {}
                memory_decision = memory_by_key.get(key)
                if memory_decision:
                    result, defect = {"text": memory_decision["memory"].target}, None
                elif block.get('unit_id') in cross_page_translations:
                    result, defect = {'text': cross_page_translations[block['unit_id']]}, None
                elif block.get('disposition') == 'preserve':
                    result, defect = {'text': block['source']}, None
                elif settings.model_provider == "ollama":
                    result = {"text": cache.get(key, block["source"])}
                    defect = defects_by_key.get(key) if structure else defects_by_key.pop(key, None)
                else:
                    references = rag_references(block["source"], block.get("context"))
                    references_by_key[key] = {"citations": _reference_citations(references), "scope": "segment"}
                    try:
                        result, defect = translate(block["source"], source_language, target, terms,
                                                   references, "汽车说明书", **context_args), None
                    except ModelOutputError as exc:
                        text, defect = retry_translation(
                            block["source"], source_language, target, terms, references, "汽车说明书",
                            heartbeat=lambda: checkpoint(db, task_id, token), last_error=exc, **context_args)
                        result = {"text": text}
                if defect:
                    consecutive_defects += 1
                    issue = {"id": f"output-{page_index}-{index}", "page": page_index + 1,
                             "segment": index, "type": "译文",
                             "severity": "待复核", "title": "译文为空或异常缩短，已保留原文",
                             "explanation": defect.get("reason") or "模型输出无效",
                             "source": block["source"], "machine": defect.get("machine", ""), "human": ""}
                    if issue["id"] not in issue_ids:
                        issue_ids.add(issue["id"])
                        translation_issues.append(issue)
                    if consecutive_defects >= MAX_CONSECUTIVE_DEFECTS:
                        checkpoint(db, task_id, token, result={
                            "pages": pages, "quality_issues": quality_issues,
                            "translation_issues": translation_issues,
                            "layout_issues": numeric_layout_issues(pages) + translation_issues})
                        raise ModelOutputError(
                            f"连续 {MAX_CONSECUTIVE_DEFECTS} 段译文为空或异常缩短，任务已停止；已完成页保留，可稍后重试",
                            page=page_index + 1, source=block["source"], machine=defect.get("machine", ""),
                            reason=(f"连续 {MAX_CONSECUTIVE_DEFECTS} 段译文为空或异常缩短"
                                    f"（最后一段：{defect.get('reason') or '模型输出无效'}）"))
                else:
                    consecutive_defects = 0
                if block.get('unit_id') in cross_page_translations:
                    cross_page_translations[block['unit_id']] = result['text']
                saved_block = {**block, "text": result["text"]}
                reference_record = references_by_key.get(key)
                if reference_record:
                    saved_block["references"] = reference_record["citations"]
                    saved_block["reference_scope"] = reference_record["scope"]
                if memory_decision:
                    saved_block["translation_provenance"] = memory_decision["provenance"]
                translated_blocks.append(saved_block)
                quality_issues.extend(check_block(
                    block["source"], result["text"], terms=terms, source_language=source_language,
                    target_language=target, page=page_index + 1, segment=index))
            # Failed contextual outputs must be retried on a later page, not reused as translations.
            if structure:
                for failed_key in defects_by_key:
                    cache.pop(failed_key, None)
            if cross_page_previous is not None:
                previous_page = pages[-1]
                previous_block = previous_page['blocks'][cross_page_previous]
                previous_key = cache_key(previous_block)
                previous_text = cross_page_translations[previous_block['unit_id']]
                updated_previous = {**previous_block, 'text': previous_text}
                reference_record = references_by_key.get(previous_key)
                if reference_record:
                    updated_previous['references'] = reference_record['citations']
                    updated_previous['reference_scope'] = reference_record['scope']
                updated_previous.pop('numeric_review', None)
                previous_page['blocks'][cross_page_previous] = updated_previous
                cache[previous_key] = previous_text
                previous_page_number = previous_page['page']
                old_defect_id = f"output-{previous_page_number - 1}-{cross_page_previous}"
                translation_issues[:] = [issue for issue in translation_issues if issue.get('id') != old_defect_id]
                issue_ids.discard(old_defect_id)
                quality_issues[:] = [issue for issue in quality_issues
                                     if not (issue.get('page') == previous_page_number
                                             and issue.get('segment') == cross_page_previous)]
                quality_issues.extend(check_block(
                    previous_block['source'], previous_text, terms=terms,
                    source_language=source_language, target_language=target,
                    page=previous_page_number, segment=cross_page_previous))
            quality_issues.extend(check_page({"page": page_index + 1, "blocks": translated_blocks}))
            pages.append({"page": page_index + 1, "blocks": translated_blocks,
                          **({'structure': structure} if structure else {}),
                          **({'cross_page_candidates': cross_page_candidates} if cross_page_candidates else {})})
            checkpoint(db, task_id, token, completed=len(pages),
                       result={"pages": pages, "quality_issues": quality_issues,
                               "translation_issues": translation_issues,
                               "layout_issues": numeric_layout_issues(pages) + translation_issues})
        if settings.model_provider != "demo":
            pages, quality_issues, _ = dispose_pages(
                pages, terms=terms, source_language=source_language, target_language=target,
                heartbeat=lambda: checkpoint(db, task_id, token))
            checkpoint(db, task_id, token, completed=len(pages),
                       result={"pages": pages, "quality_issues": quality_issues,
                               "translation_issues": translation_issues,
                               "layout_issues": numeric_layout_issues(pages) + translation_issues})
        layout_issues = manual_pdf.render_translation(asset_path(asset), output_path(task), pages,
                                                       heartbeat=lambda: checkpoint(db, task_id, token))
        checkpoint(db, task_id, token, status="succeeded", completed=task.total,
                   result={"pages": pages, "quality_issues": quality_issues,
                           "translation_issues": translation_issues,
                           "layout_issues": numeric_layout_issues(pages) + translation_issues + layout_issues,
                           "evaluations": []})
        # The finished PDF is already downloadable; semantic sampling is a separate
        # read-only job that only appends review records afterwards.
        enqueue_semantic_sampling(db, task_id, task.organization_id)


def _rag_batch_counts(files):
    states = ("pending", "indexing", "indexed", "duplicate", "scan_failed", "failed")
    return {state: sum(item.get("status") == state for item in files) for state in states}


def _save_rag_batch_checkpoint(db, task_id, token, files, stage):
    counts = _rag_batch_counts(files)
    completed = counts["indexed"] + counts["duplicate"] + counts["scan_failed"] + counts["failed"]
    checkpoint(db, task_id, token, completed=completed,
               result={"files": files, "counts": counts, "stage": stage})


def _activate_rag_source_document(db, task_id, token, document, organization_id, relative_path,
                                 index_id=None):
    changed = db.execute(update(Job).where(Job.id == task_id, Job.lease_token == token,
                                           Job.status == "running")
                         .where(Job.lease_until > time.time())
                         .values(lease_until=time.time() + LEASE_SECONDS))
    if not changed.rowcount:
        if acknowledge_pause(db, task_id, token):
            raise TaskPaused()
        raise TaskLeaseLost("任务租约已失效")
    previous = db.scalars(select(KnowledgeDocument).where(
        KnowledgeDocument.organization_id == organization_id,
        KnowledgeDocument.object_key == relative_path,
        KnowledgeDocument.status == "ready",
        KnowledgeDocument.id != document.id,
    ).with_for_update()).all()
    for old_document in previous:
        old_document.status = "superseded"
    document.active_index_id = index_id or document.active_index_id or document.id
    document.status = "ready"
    db.commit()


def process_rag_index_batch(task_id, token):
    """Index the batch one file at a time and persist each file's result."""
    with SessionLocal() as db:
        job = db.get(Job, task_id)
        if not job or job.kind != "rag_index_batch":
            raise RuntimeError("批量索引任务不存在")
        files = [dict(item) for item in (job.result or {}).get("files", [])]
        root = Path(settings.rag_source_dir).resolve()

        for item in files:
            if item.get("status") in ("indexed", "duplicate", "scan_failed"):
                continue
            document = None
            current_stage = "读取原文件"
            file_started = time.perf_counter()
            try:
                relative = PurePosixPath(str(item.get("path", "")).replace("\\", "/"))
                if relative.is_absolute() or any(part in ("", ".", "..") or part.startswith(".")
                                                 for part in relative.parts):
                    raise ValueError("资料相对路径无效")
                path = root.joinpath(*relative.parts)
                if path.is_symlink():
                    raise ValueError("不接受资料目录内的符号链接")
                resolved = path.resolve(strict=True)
                if resolved == root or root not in resolved.parents or not resolved.is_file():
                    raise ValueError("资料路径超出配置目录或文件不存在")
                before = resolved.stat()
                if before.st_size != item.get("size_bytes") or before.st_mtime_ns != item.get("modified_ns"):
                    raise ValueError("资料在扫描后发生变化，请重新扫描批次")
                content = resolved.read_bytes()
                after = resolved.stat()
                digest = hashlib.sha256(content).hexdigest()
                if (after.st_size != before.st_size or after.st_mtime_ns != before.st_mtime_ns
                        or digest != item.get("sha256")):
                    raise ValueError("资料在读取期间发生变化或 SHA-256 不匹配")

                metadata = dict(item.get("metadata") or {})
                document_id = item.get("document_id") or uid()
                item["document_id"] = document_id
                item["timing"] = {
                    "read_file_ms": round((time.perf_counter() - file_started) * 1000),
                    "status": "running",
                }
                item["status"], item["stage"], item["error"] = "indexing", "解析文档", ""
                _save_rag_batch_checkpoint(db, task_id, token, files, "解析文档")

                language = str(metadata.get("language", ""))
                problem = language_problem(language)
                if problem:
                    item["status"], item["stage"], item["error"] = "failed", "校验语言", problem
                    _save_rag_batch_checkpoint(db, task_id, token, files, "校验语言")
                    continue
                existing = find_content_duplicate(db, job.organization_id, digest,
                                                  exclude_id=document_id)
                if existing is not None:
                    if language_conflict(existing, language):
                        item["status"], item["stage"], item["error"] = (
                            "failed", "内容去重", conflict_message(existing))
                        _save_rag_batch_checkpoint(db, task_id, token, files, "内容去重")
                        continue
                    if existing.status in ("ready", "indexed"):
                        item["status"], item["stage"], item["error"] = "duplicate", "已存在相同内容", ""
                        item["duplicate_of"] = existing.id
                        item["document_id"] = document_id = existing.id
                        _save_rag_batch_checkpoint(db, task_id, token, files, "内容去重")
                        continue
                    # A previous attempt never became ready: reuse that document
                    # instead of creating a second row and a second vector set.
                    document_id = existing.id
                    item["document_id"] = document_id
                    item["duplicate_of"] = existing.id
                    item["stage"] = "复用已有文档重新索引"

                document = db.get(KnowledgeDocument, document_id)
                if document and document.status in ("indexed", "ready"):
                    document.title = item["name"][:200]
                    document.object_key = relative.as_posix()
                    document.language = metadata.get("language", "")[:10]
                    document.domain = "汽车说明书"
                    document.product = metadata.get("product", "")[:128]
                    document.model_year = metadata.get("model_year", "")[:64]
                    document.version = metadata.get("version", "")[:128]
                    document.document_date = metadata.get("document_date", "")[:16]
                    document.market = metadata.get("market", "")[:128]
                    active_index_id = document.active_index_id or document.id
                    _activate_rag_source_document(db, task_id, token, document,
                                                  job.organization_id, relative.as_posix(), active_index_id)
                    item["status"], item["stage"] = "indexed", "已存在相同索引"
                    _save_rag_batch_checkpoint(db, task_id, token, files, "写入进度")
                    continue
                if document is None:
                    document = KnowledgeDocument(
                        id=document_id,
                        organization_id=job.organization_id,
                        title=item["name"][:200],
                        object_key=relative.as_posix(),
                        content_sha256=digest,
                        language=metadata.get("language", "")[:10],
                        domain="汽车说明书",
                        product=metadata.get("product", "")[:128],
                        model_year=metadata.get("model_year", "")[:64],
                        version=metadata.get("version", "")[:128],
                        document_date=metadata.get("document_date", "")[:16],
                        market=metadata.get("market", "")[:128],
                        status="indexing",
                    )
                    db.add(document)
                else:
                    document.title = item["name"][:200]
                    document.object_key = relative.as_posix()
                    document.content_sha256 = digest
                    document.language = metadata.get("language", "")[:10]
                    document.domain = "汽车说明书"
                    document.product = metadata.get("product", "")[:128]
                    document.model_year = metadata.get("model_year", "")[:64]
                    document.version = metadata.get("version", "")[:128]
                    document.document_date = metadata.get("document_date", "")[:16]
                    document.market = metadata.get("market", "")[:128]
                    document.status = "indexing"
                db.commit()

                current_stage = "解析文档"
                parse_started = time.perf_counter()

                def store_asset(data: bytes, filename: str) -> str:
                    check_parse_lease()
                    key = rag_storage.object_key(job.organization_id, "assets", document_id,
                                                 Path(filename).name)
                    rag_storage.put(key, data)
                    return key

                with maintain_parse_lease(task_id, token) as check_parse_lease:
                    blocks = parse_knowledge_document(item["name"], content, document_key=document_id,
                                                      asset_writer=store_asset)
                item["timing"] = {
                    "read_file_ms": round((time.perf_counter() - file_started) * 1000),
                    "parse_ms": round((time.perf_counter() - parse_started) * 1000),
                    "source_blocks": len(blocks),
                }
                item["timing"] = {
                    "read_file_ms": round((time.perf_counter() - file_started) * 1000),
                    "parse_ms": round((time.perf_counter() - parse_started) * 1000),
                    "source_blocks": len(blocks),
                }
                item["stage"] = "切块、向量化并写入 Milvus"
                _save_rag_batch_checkpoint(db, task_id, token, files, item["stage"])
                current_stage = "切块、向量化并写入 Milvus"

                def heartbeat():
                    _save_rag_batch_checkpoint(db, task_id, token, files, item["stage"])

                def report_index_progress(stage, completed, total):
                    item["stage"] = stage
                    item["progress"] = {"stage": stage, "completed": completed, "total": total}
                    _save_rag_batch_checkpoint(db, task_id, token, files, stage)

                def report_index_metrics(metrics):
                    timing = dict(item.get("timing") or {})
                    timing.update({
                        "duration_ms": metrics.get("duration_ms", {}),
                        "call_count": metrics.get("call_count", {}),
                        "source_blocks": metrics.get("source_blocks", 0),
                        "embedded_source_blocks": metrics.get("embedded_source_blocks", 0),
                        "generated_chunks": metrics.get("generated_chunks", 0),
                        "indexable_chunks": metrics.get("indexable_chunks", 0),
                        "embedded_chunks": metrics.get("embedded_chunks", 0),
                        "inserted": metrics.get("inserted", 0),
                        "resources": metrics.get("end_resources", metrics.get("resources", {})),
                    })
                    item["timing"] = timing
                    _save_rag_batch_checkpoint(db, task_id, token, files, item.get("stage", "索引统计"))

                inserted = index_structure_blocks(
                    job.organization_id, document_id, item["name"], blocks,
                    metadata={"language": metadata.get("language", ""), "domain": "汽车说明书",
                              "product": metadata.get("product", ""),
                              "model_year": metadata.get("model_year", ""),
                              "version": metadata.get("version", ""),
                              "market": metadata.get("market", ""), "system": ""},
                    heartbeat=heartbeat,
                    on_progress=report_index_progress,
                    on_metrics=report_index_metrics,
                )
                final_timing = dict(item.get("timing") or {})
                final_timing["total_ms"] = round((time.perf_counter() - file_started) * 1000)
                final_timing["status"] = "succeeded"
                item["timing"] = final_timing
                _activate_rag_source_document(db, task_id, token, document,
                                              job.organization_id, relative.as_posix())
                item["status"], item["stage"], item["chunk_count"] = "indexed", "完成", inserted
                _save_rag_batch_checkpoint(db, task_id, token, files, "处理文件")
            except (TaskPaused, TaskLeaseLost):
                raise
            except Exception as exc:
                db.rollback()
                if document is not None:
                    try:
                        document = db.get(KnowledgeDocument, document.id)
                        if document is not None:
                            document.status = "failed"
                            db.commit()
                    except Exception:
                        db.rollback()
                item["status"], item["stage"] = "failed", current_stage
                timing = dict(item.get("timing") or {})
                timing.update({
                    "total_ms": round((time.perf_counter() - file_started) * 1000),
                    "failed_at": current_stage,
                    "status": "failed",
                })
                item["timing"] = timing
                item["error"] = (str(exc)[:240] if isinstance(exc, (ValueError, OSError))
                                 else f"{current_stage}失败（{type(exc).__name__}）")
                logger.warning("RAG batch %s file %s failed at %s: %s",
                               task_id, item.get("path", ""), current_stage, type(exc).__name__)
                _save_rag_batch_checkpoint(db, task_id, token, files, "处理文件")

        counts = _rag_batch_counts(files)
        completed = counts["indexed"] + counts["duplicate"] + counts["scan_failed"] + counts["failed"]
        final_status = "failed" if counts["failed"] or counts["scan_failed"] or counts["pending"] else "succeeded"
        error = f"{counts['failed'] + counts['scan_failed']} 份文件未能索引" if final_status == "failed" else ""
        result = {"files": files, "counts": counts, "stage": "完成" if not error else "完成（含失败文件）"}
        changed = db.execute(update(Job).where(Job.id == task_id, Job.lease_token == token,
                                               Job.status == "running")
                             .where(Job.lease_until > time.time())
                             .values(status=final_status, completed=completed, error=error,
                                     lease_until=0, lease_token="", result=result))
        manifest_paths = {item.get("path") for item in files}
        source_paths = set(list_supported_source_paths(root))
        if (changed.rowcount and final_status == "succeeded"
                and job.payload.get("source") == "configured_rag_directory"
                and job.payload.get("manifest_complete") is True
                and source_paths == manifest_paths):
            # Duplicate files count as present in the manifest too; otherwise the
            # document they point at would be superseded just because its own
            # object_key is not one of the manifest paths.
            active_ids = {item.get("document_id") for item in files
                          if item.get("status") in ("indexed", "duplicate")
                          and item.get("document_id")}
            ready_documents = db.scalars(select(KnowledgeDocument).where(
                KnowledgeDocument.organization_id == job.organization_id,
                KnowledgeDocument.status == "ready",
            ).with_for_update()).all()
            for old_document in ready_documents:
                object_key = old_document.object_key or ""
                if object_key.startswith(f"{job.organization_id}/"):
                    continue
                if old_document.id not in active_ids:
                    old_document.status = "superseded"
        db.commit()
        if not changed.rowcount:
            raise TaskLeaseLost("任务租约已失效")


def process_semantic_sampling(job_id, token):
    """Read-only semantic sample over blocks the rule engine did not flag.

    Runs as its own queued job after the task has succeeded, so the finished
    PDF and its download are never delayed by it. It only appends review
    records; it never rewrites translations or re-renders the PDF.
    """
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        task = db.get(Job, job.payload.get("task_id"))
        if not task or task.kind != "pdf_translation" or task.organization_id != job.organization_id:
            raise RuntimeError("翻译任务不存在")
        if task.status != "succeeded":
            raise RuntimeError("请等待翻译完成后再做语义抽检")

        if not semantic_available():
            db.rollback()
            finish_review_job(job_id, token, task.id,
                              {"stage": "跳过", "reason": "当前模型不支持语义复核"})
            return

        issues = list((task.result or {}).get("quality_issues", []))
        flagged = {(issue.get("page"), issue.get("segment")) for issue in issues
                   if issue.get("segment") is not None}
        sampled = []
        for page in (task.result or {}).get("pages", []):
            blocks = page.get("blocks") or []
            reviewable = [index for index, block in enumerate(blocks)
                          if (page.get("page"), index) not in flagged
                          and (block.get("source") or "").strip() and (block.get("text") or "").strip()]
            if reviewable:
                sampled.append((page, blocks, reviewable))
            if len(sampled) >= settings.semantic_sample_pages:
                break

        new_issues, failed, consecutive = [], 0, 0
        for position, (page, blocks, reviewable) in enumerate(sampled):
            checkpoint(db, job_id, token, completed=round(100 * position / max(1, len(sampled))))
            try:
                findings = semantic_issues(
                    blocks, source_language=task.payload.get("source_language", "auto"),
                    target_language=task.payload.get("language", ""),
                    domain=task.payload.get("domain", "technical manual"),
                    heartbeat=lambda: checkpoint(db, job_id, token))
            except ModelError:
                failed += 1
                consecutive += 1
                if consecutive >= 3:
                    break
                continue
            consecutive = 0
            allowed = set(reviewable)
            for finding in findings:
                index = finding.get("index")
                if index not in allowed:
                    continue
                issue_id = f"semantic-{page.get('page')}-{index}"
                if any(item.get("id") == issue_id for item in issues):
                    continue
                block = blocks[index]
                new_issues.append({"id": issue_id, "page": page.get("page"), "segment": index,
                               "tier": "语义", "type": finding["type"], "severity": "待复核",
                               "title": "语义抽检：" + finding["type"],
                               "explanation": finding.get("explanation", ""),
                               "source": block.get("source", ""), "machine": block.get("text", ""),
                               "human": "", "status": "pending", "origin": "语义抽检"})
        task_id = task.id
        db.rollback()
        finish_review_job(job_id, token, task_id,
                          {"stage": "语义抽检完成", "sampled_pages": len(sampled),
                           "failed_pages": failed}, issues=new_issues)


def process_evaluation(job_id, token):
    """Run a queued meaning review and append its result to the translation task."""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        task = db.get(Job, job.payload.get("task_id"))
        if not task or task.kind != "pdf_translation" or task.organization_id != job.organization_id:
            raise RuntimeError("翻译任务不存在")
        if task.status != "succeeded":
            raise RuntimeError("请等待翻译完成后再评估")
        reference_id = job.payload.get("reference_id")
        reference = db.get(ManualAsset, reference_id) if reference_id else None
        if reference and (reference.organization_id != job.organization_id
                          or reference.kind not in ("reference", "comparison")
                          or reference.original_id != task.payload.get("asset_id")
                          or reference.language != task.payload.get("language")):
            raise RuntimeError("参考文档与原文件或目标语言不匹配")

        def progress(stage, percent):
            checkpoint(db, job_id, token, completed=max(0, min(99, percent)), result={"stage": stage})

        evaluation = build_evaluation(task, reference, db, progress)
        task_id = task.id
        db.rollback()
        finish_review_job(job_id, token, task_id,
                          {"stage": "评估完成", "evaluation_id": evaluation["id"]}, evaluation=evaluation)


def run_once(kinds=None):
    kinds = parse_worker_kinds(WORK_KINDS if kinds is None else kinds)
    claimed = claim(kinds)
    if not claimed:
        return False
    task_id, token = claimed
    started = time.monotonic()
    kind = "pdf_translation"
    try:
        with SessionLocal() as db:
            job = db.get(Job, task_id)
            if job is None:
                raise RuntimeError("任务不存在")
            kind = job.kind
        if kind == "manual_evaluation":
            process_evaluation(task_id, token)
        elif kind == "semantic_sampling":
            process_semantic_sampling(task_id, token)
        elif kind == "rag_index_batch":
            process_rag_index_batch(task_id, token)
        else:
            process(task_id, token)
    except TaskPaused:
        logger.info("%s task %s paused", kind, task_id)
    except TaskLeaseLost:
        worker_event("lease_lost", job_id=task_id, kind=kind, pool=list(kinds))
    except Exception as exc:
        with SessionLocal() as db:
            if acknowledge_pause(db, task_id, token):
                logger.info("%s task %s paused after its current operation ended", kind, task_id)
                return True
            # Avoid logging request bodies, document text, or model credentials.
            logger.error("%s task %s failed: %s", kind, task_id, type(exc).__name__)
            detail = getattr(exc, "detail", None)
            message = detail if isinstance(detail, str) else str(exc)
            values = {"status": "failed", "error": message[:300], "lease_until": 0}
            if isinstance(exc, ModelOutputError):
                task = db.get(Job, task_id)
                result = dict(task.result or {})
                page = exc.page or task.completed + 1
                failure = {"id": f"output-{page}", "page": page, "type": "模型输出", "severity": "待复核",
                           "title": "模型输出重试后仍无效", "explanation": exc.reason,
                           "source": exc.source, "machine": exc.machine, "human": ""}
                result["failure"] = failure
                result["layout_issues"] = [i for i in result.get("layout_issues", []) if i.get("type") != "模型输出"] + [failure]
                values["result"] = result
                values["error"] = (f"第 {page} 页翻译失败：{exc.reason}。"
                                   f"原文：{exc.source[:70]} → 译文：{exc.machine[:70] or '（空）'}")[:300]
            db.execute(update(Job).where(Job.id == task_id, Job.lease_token == token, Job.status == "running")
                       .where(Job.lease_until > time.time())
                       .values(**values))
            db.commit()
    with SessionLocal() as db:
        job = db.get(Job, task_id)
        worker_event("job_finished", job_id=task_id, kind=kind, pool=list(kinds),
                     status=job.status if job else "missing",
                     duration_ms=round((time.monotonic() - started) * 1000))
    return True


def main():
    logging.basicConfig(level=logging.INFO)
    kinds = parse_worker_kinds(settings.worker_kinds)
    worker_event("worker_started", pool=list(kinds))
    while True:
        try:
            if not run_once(kinds):
                time.sleep(2)
        except Exception as exc:
            # A database restart must not crash-loop the worker and abandon the
            # in-flight task; the lease lets another attempt resume it.
            logger.error("worker loop error: %s", type(exc).__name__)
            time.sleep(5)


if __name__ == "__main__":
    main()
