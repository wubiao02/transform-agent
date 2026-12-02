import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, current_thread

import pytest
from sqlalchemy import inspect, select, text

from app import worker
from app.db import Base, SessionLocal, engine
from app.models import Job, Organization, ensure_job_indexes, uid


def make_job(db, kind="pdf_translation", **values):
    if db.get(Organization, "worker-test-org") is None:
        db.add(Organization(id="worker-test-org", name="worker tests"))
        db.flush()
    job = Job(id=uid(), organization_id="worker-test-org", kind=kind,
              payload={}, result={}, idempotency_key=uid(), request_hash="test")
    for key, value in values.items():
        setattr(job, key, value)
    db.add(job)
    db.commit()
    return job.id


def review_jobs(db, kind="manual_evaluation"):
    task_id = make_job(db, status="succeeded", result={
        "pages": [{"page": 1, "blocks": []}], "evaluations": [{"id": "previous", "reviews": {"a": "忽略"}}],
        "quality_issues": [{"id": "existing", "status": "confirmed"}], "layout_options": {"font": True}})
    child_id = make_job(db, kind, payload={"task_id": task_id})
    return task_id, child_id


@pytest.fixture
def queue_db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        yield db


@pytest.mark.parametrize("value", ["", " ", ",", "pdf_translation,", "unknown", "pdf_translation,unknown"])
def test_worker_rejects_empty_or_unknown_kinds(value):
    with pytest.raises(ValueError, match="WORKER_KINDS"):
        worker.parse_worker_kinds(value)


def test_worker_startup_requires_explicit_kinds(monkeypatch):
    monkeypatch.setattr(worker.settings, "worker_kinds", "")
    with pytest.raises(ValueError, match="WORKER_KINDS"):
        worker.main()
    assert worker.parse_worker_kinds(" manual_evaluation,semantic_sampling,manual_evaluation ") == (
        "manual_evaluation", "semantic_sampling")


def test_pools_filter_claims_and_keep_sampling_last(queue_db):
    sampling = make_job(queue_db, "semantic_sampling", created_at=1)
    evaluation = make_job(queue_db, "manual_evaluation", created_at=2)
    translation = make_job(queue_db, created_at=3)
    indexing = make_job(queue_db, "rag_index_batch", created_at=4)
    future = make_job(queue_db, available_at=time.time() + 3600)
    assert worker.claim(("manual_evaluation", "semantic_sampling"))[0] == evaluation
    assert worker.claim(("manual_evaluation", "semantic_sampling"))[0] == sampling
    assert worker.claim(("pdf_translation",))[0] == translation
    assert worker.claim(("rag_index_batch",))[0] == indexing
    assert worker.claim() is None
    queue_db.expire_all()
    assert queue_db.get(Job, future).status == "queued"


def test_expiry_and_pause_housekeeping_only_touch_owned_kinds(queue_db):
    expired = make_job(queue_db, "rag_index_batch", status="running", lease_until=0, lease_token="old")
    pausing = make_job(queue_db, "rag_index_batch", status="pausing", lease_until=0, lease_token="old")
    assert worker.claim(("pdf_translation",)) is None
    queue_db.expire_all()
    assert queue_db.get(Job, pausing).status == "pausing"
    assert worker.claim(("rag_index_batch",))[0] == expired
    queue_db.expire_all()
    assert queue_db.get(Job, pausing).status == "paused"


def test_expired_lease_cannot_be_renewed_or_write_before_reclaim(queue_db):
    job_id = make_job(queue_db, status="running", lease_until=0, lease_token="expired")
    with pytest.raises(worker.TaskLeaseLost):
        worker.checkpoint(queue_db, job_id, "expired", completed=9)
    queue_db.expire_all()
    assert queue_db.get(Job, job_id).completed == 0


def test_review_completion_is_atomic_idempotent_and_preserves_latest_fields(queue_db):
    task_id, child_id = review_jobs(queue_db)
    claimed = worker.claim(("manual_evaluation",))
    assert claimed[0] == child_id
    task = queue_db.get(Job, task_id)
    task.result = {**task.result, "layout_updated_at": 123, "human_field": "keep"}
    queue_db.commit()
    evaluation = {"id": "new-evaluation", "reviews": {}}
    worker.finish_review_job(*claimed, task_id, {"evaluation_id": evaluation["id"]}, evaluation=evaluation)
    with pytest.raises(worker.TaskLeaseLost):
        worker.finish_review_job(*claimed, task_id, {}, evaluation=evaluation)
    queue_db.expire_all()
    saved = queue_db.get(Job, task_id).result
    assert saved["layout_updated_at"] == 123 and saved["human_field"] == "keep"
    assert saved["evaluations"] == [{"id": "previous", "reviews": {"a": "忽略"}}, evaluation]
    assert queue_db.get(Job, child_id).status == "succeeded"


def test_stale_review_cannot_mutate_parent_after_reclaim(queue_db):
    task_id, child_id = review_jobs(queue_db)
    first = worker.claim(("manual_evaluation",))
    queue_db.get(Job, child_id).lease_until = 0
    queue_db.commit()
    second = worker.claim(("manual_evaluation",))
    assert second[1] != first[1]
    with pytest.raises(worker.TaskLeaseLost):
        worker.finish_review_job(*first, task_id, {}, evaluation={"id": "stale"})
    queue_db.expire_all()
    assert [item["id"] for item in queue_db.get(Job, task_id).result["evaluations"]] == ["previous"]
    worker.finish_review_job(*second, task_id, {}, evaluation={"id": "valid"})


def test_invalid_parent_rolls_back_child_completion(queue_db):
    task_id, child_id = review_jobs(queue_db)
    claimed = worker.claim(("manual_evaluation",))
    queue_db.get(Job, task_id).status = "failed"
    queue_db.commit()
    with pytest.raises(RuntimeError, match="尚未完成"):
        worker.finish_review_job(*claimed, task_id, {}, evaluation={"id": "invalid"})
    queue_db.expire_all()
    assert queue_db.get(Job, child_id).status == "running"


def test_sampling_merges_only_new_issues_without_overwriting_reviews(queue_db):
    task_id, child_id = review_jobs(queue_db, "semantic_sampling")
    claimed = worker.claim(("semantic_sampling",))
    worker.finish_review_job(*claimed, task_id, {"stage": "done"}, issues=[
        {"id": "existing", "status": "pending"}, {"id": "new", "status": "pending"},
        {"id": "new", "status": "pending"}])
    queue_db.expire_all()
    assert queue_db.get(Job, task_id).result["quality_issues"] == [
        {"id": "existing", "status": "confirmed"}, {"id": "new", "status": "pending"}]
    assert queue_db.get(Job, child_id).result["added"] == 1


def test_three_pools_dispatch_while_other_handlers_are_still_running(queue_db, monkeypatch):
    kinds = ("pdf_translation", "manual_evaluation", "rag_index_batch")
    ids = {kind: make_job(queue_db, kind) for kind in kinds}
    barrier = Barrier(3, timeout=5)

    def process(job_id, token):
        barrier.wait()
        with SessionLocal() as db:
            worker.checkpoint(db, job_id, token, status="succeeded")

    for name in ("process", "process_evaluation", "process_rag_index_batch"):
        monkeypatch.setattr(worker, name, process)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(worker.run_once, (kind,)) for kind in kinds]
        assert all(future.result(timeout=8) for future in futures)
    queue_db.expire_all()
    assert all(queue_db.get(Job, job_id).status == "succeeded" for job_id in ids.values())


def test_claim_logs_metadata_without_document_or_token(queue_db, caplog):
    make_job(queue_db, payload={"source": "PRIVATE-DOCUMENT-TEXT", "key": "PRIVATE-KEY"})
    with caplog.at_level(logging.INFO, logger=worker.__name__):
        claimed = worker.claim(("pdf_translation",))
    record = next(json.loads(item.message.split("worker_event ", 1)[1]) for item in caplog.records
                  if "worker_event " in item.message)
    assert record["pool"] == ["pdf_translation"] and record["queue_wait_ms"] >= 0
    assert "PRIVATE-DOCUMENT-TEXT" not in caplog.text and "PRIVATE-KEY" not in caplog.text
    assert claimed[1] not in caplog.text


def test_queue_index_migration_updates_existing_tables_idempotently(queue_db):
    queue_db.rollback()
    with engine.begin() as connection:
        connection.execute(text("DROP INDEX job_queue_schedule"))
        connection.execute(text("DROP INDEX job_lease_schedule"))
    ensure_job_indexes(engine)
    ensure_job_indexes(engine)
    assert {"job_schedule", "job_queue_schedule", "job_lease_schedule"} <= {
        index["name"] for index in inspect(engine).get_indexes("jobs")}


def test_long_parse_renews_independently_and_propagates_pause(queue_db, monkeypatch):
    job_id = make_job(queue_db, "rag_index_batch")
    claimed = worker.claim(("rag_index_batch",))
    pulsed = Event()
    original = worker.checkpoint

    def tracked(*args, **kwargs):
        original(*args, **kwargs)
        if current_thread().name == "parse-lease":
            pulsed.set()

    monkeypatch.setattr(worker, "LEASE_RENEW_INTERVAL", 0.01)
    monkeypatch.setattr(worker, "checkpoint", tracked)
    with worker.maintain_parse_lease(*claimed) as check:
        assert pulsed.wait(3)
        check()
    queue_db.get(Job, job_id).status = "pausing"
    queue_db.commit()
    with pytest.raises(worker.TaskPaused):
        with worker.maintain_parse_lease(*claimed):
            pytest.fail("paused jobs must not enter parsing")
