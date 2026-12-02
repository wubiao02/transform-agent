"""Run against an isolated PostgreSQL instance, never the business database.

Set TRANSFORM_WORKER_TEST_POSTGRES_URL to opt in. Each test owns a random schema.
"""
import os
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.orm import sessionmaker

from app import worker
from app.db import Base
from app.models import Job, ensure_job_indexes, uid
from test_worker_queue import make_job, review_jobs


def run_pool_process(url, schema, kind, ready, release, results):
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    factory = sessionmaker(engine, expire_on_commit=False)
    worker.SessionLocal = factory

    def process(job_id, token):
        ready.put(kind)
        if not release.wait(10):
            raise RuntimeError("test did not release the handler")
        with factory() as db:
            worker.checkpoint(db, job_id, token, status="succeeded")

    worker.process = worker.process_evaluation = worker.process_rag_index_batch = process
    try:
        results.put((kind, worker.run_once((kind,))))
    finally:
        engine.dispose()


@pytest.fixture
def pg_queue(monkeypatch):
    url = os.environ.get("TRANSFORM_WORKER_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("requires isolated TRANSFORM_WORKER_TEST_POSTGRES_URL")
    admin = create_engine(url)
    schema = "worker_test_" + uid().replace("-", "")
    with admin.begin() as db:
        db.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)
    try:
        Base.metadata.create_all(engine)
        yield engine, factory
    finally:
        engine.dispose()
        with admin.begin() as db:
            db.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_postgres_skip_locked_claims_next_job_without_waiting(pg_queue):
    engine, factory = pg_queue
    with factory() as db:
        oldest = make_job(db, created_at=1)
        next_id = make_job(db, created_at=2)
    with factory() as locking:
        locking.execute(select(Job).where(Job.id == oldest).with_for_update())
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(worker.claim, ("pdf_translation",)).result(timeout=3)[0] == next_id
        locking.rollback()


def test_postgres_concurrent_claims_never_share_a_job(pg_queue):
    engine, factory = pg_queue
    with factory() as db:
        ids = {make_job(db) for _ in range(8)}
    barrier = Barrier(8, timeout=5)

    def claim():
        barrier.wait()
        return worker.claim(("pdf_translation",))

    with ThreadPoolExecutor(max_workers=8) as pool:
        claimed = list(pool.map(lambda _: claim(), range(8)))
    assert {item[0] for item in claimed} == ids
    assert len({item[1] for item in claimed}) == 8


def test_postgres_expired_job_is_reclaimed_once_and_old_owner_cannot_publish(pg_queue):
    engine, factory = pg_queue
    with factory() as db:
        task_id, child_id = review_jobs(db)
    first = worker.claim(("manual_evaluation",))
    with factory() as db:
        db.get(Job, child_id).lease_until = 0
        db.commit()
    with ThreadPoolExecutor(max_workers=4) as pool:
        claims = list(pool.map(lambda _: worker.claim(("manual_evaluation",)), range(4)))
    second, = [claim for claim in claims if claim]
    with pytest.raises(worker.TaskLeaseLost):
        worker.finish_review_job(*first, task_id, {}, evaluation={"id": "stale"})
    worker.finish_review_job(*second, task_id, {}, evaluation={"id": "valid"})
    with factory() as db:
        assert [item["id"] for item in db.get(Job, task_id).result["evaluations"]] == ["previous", "valid"]


def test_postgres_review_waits_for_parent_lock_and_merges_committed_changes(pg_queue):
    engine, factory = pg_queue
    with factory() as db:
        task_id, child_id = review_jobs(db)
    claimed = worker.claim(("manual_evaluation",))
    selecting = Event()

    def before_execute(connection, cursor, statement, parameters, context, executemany):
        if "FOR UPDATE" in statement:
            selecting.set()

    with factory() as editing:
        task = editing.scalar(select(Job).where(Job.id == task_id).with_for_update())
        event.listen(engine, "before_cursor_execute", before_execute)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(worker.finish_review_job, *claimed, task_id, {}, evaluation={"id": "new"})
                try:
                    assert selecting.wait(3)
                    assert not future.done()
                    task.result = {**task.result, "layout_updated_at": 456}
                    editing.commit()
                finally:
                    editing.rollback()
                future.result(timeout=3)
        finally:
            event.remove(engine, "before_cursor_execute", before_execute)
    with factory() as db:
        assert db.get(Job, task_id).result["layout_updated_at"] == 456
        assert len(db.get(Job, task_id).result["evaluations"]) == 2


def test_postgres_existing_queue_indexes_can_be_migrated_twice(pg_queue):
    engine, factory = pg_queue
    with engine.begin() as db:
        db.execute(text("DROP INDEX job_queue_schedule"))
        db.execute(text("DROP INDEX job_lease_schedule"))
    ensure_job_indexes(engine)
    ensure_job_indexes(engine)
    assert {"job_queue_schedule", "job_lease_schedule"} <= {
        index["name"] for index in inspect(engine).get_indexes("jobs")}
    with factory() as db:
        make_job(db)
        plan = db.execute(text("EXPLAIN SELECT id FROM jobs WHERE kind='pdf_translation' "
                               "AND ((status='queued' AND available_at<=0) OR "
                               "(status='running' AND lease_until<0)) ORDER BY created_at,id LIMIT 1")).all()
        assert plan


def test_postgres_three_processes_execute_different_pools_simultaneously(pg_queue):
    engine, factory = pg_queue
    kinds = ("pdf_translation", "manual_evaluation", "rag_index_batch")
    with factory() as db:
        ids = [make_job(db, kind) for kind in kinds]
        schema = db.scalar(text("SELECT current_schema()"))
    context = multiprocessing.get_context("spawn")
    ready, results = context.Queue(), context.Queue()
    release = context.Event()
    processes = [context.Process(target=run_pool_process, args=(
        os.environ["TRANSFORM_WORKER_TEST_POSTGRES_URL"], schema, kind, ready, release, results))
        for kind in kinds]
    try:
        for process in processes:
            process.start()
        assert {ready.get(timeout=8) for _ in kinds} == set(kinds)
        with factory() as db:
            assert all(db.get(Job, job_id).status == "running" for job_id in ids)
        release.set()
        assert {results.get(timeout=8) for _ in kinds} == {(kind, True) for kind in kinds}
    finally:
        release.set()
        for process in processes:
            if process.pid is not None:
                process.join(timeout=5)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=3)
        ready.close()
        results.close()
    assert all(process.exitcode == 0 for process in processes)
    with factory() as db:
        assert all(db.get(Job, job_id).status == "succeeded" for job_id in ids)
