import json
import re
import secrets
from contextlib import asynccontextmanager
from typing import Any
from datetime import datetime, timedelta, timezone

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import settings
from .db import Base, engine, get_db
from .models import AuditEvent, Task, TaskLog


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    # Small additive migration for the existing single-node SQLite deployment.
    inspector = inspect(engine)
    columns = {c["name"] for c in inspector.get_columns("tasks")}
    with engine.begin() as conn:
        if "idempotency_key" not in columns:
            conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN idempotency_key VARCHAR(128)")
            conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_tasks_idempotency_key ON tasks (idempotency_key)")
        if "worker_id" not in columns:
            conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN worker_id VARCHAR(128)")
        if "claimed_at" not in columns:
            conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN claimed_at DATETIME")
        if "attempt_count" not in columns:
            conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0")
    yield


app = FastAPI(title=settings.app_name, version="0.4.0", lifespan=lifespan)


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    task_type: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    payload: dict[str, Any] = Field(default_factory=dict)


def require_admin(authorization: str | None = Header(default=None)) -> None:
    if not settings.admin_token:
        if settings.environment == "production":
            raise HTTPException(status_code=503, detail="管理令牌尚未配置")
        return
    expected = f"Bearer {settings.admin_token}"
    if authorization is None or not secrets.compare_digest(authorization, expected):
        raise HTTPException(status_code=401, detail="未授权")


def task_dict(t: Task):
    return {"id": t.id, "title": t.title, "task_type": t.task_type, "status": t.status,
            "payload": json.loads(t.payload_json), "result": json.loads(t.result_json) if t.result_json else None,
            "worker_id": t.worker_id, "claimed_at": t.claimed_at, "attempt_count": t.attempt_count,
            "created_at": t.created_at, "updated_at": t.updated_at}


def audit(db: Session, task_id: int | None, action: str, before: str | None, after: str | None, detail=None, actor: str = "admin"):
    db.add(AuditEvent(task_id=task_id, actor=actor, action=action, from_status=before,
                      to_status=after, detail_json=json.dumps(detail or {}, ensure_ascii=False)))


@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": "noon-ops-api", "version": "0.4.0"}


@app.get("/api/v1/tasks", dependencies=[Depends(require_admin)])
def list_tasks(limit: int = 50, db: Session = Depends(get_db)):
    limit = max(1, min(limit, 200))
    rows = db.scalars(select(Task).order_by(Task.id.desc()).limit(limit)).all()
    return [task_dict(t) for t in rows]


@app.post("/api/v1/tasks", status_code=201, dependencies=[Depends(require_admin)])
def create_task(body: TaskCreate, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"), db: Session = Depends(get_db)):
    if idempotency_key and (len(idempotency_key) > 128 or not idempotency_key.strip()):
        raise HTTPException(status_code=422, detail="Idempotency-Key 格式无效")
    if idempotency_key:
        existing = db.scalar(select(Task).where(Task.idempotency_key == idempotency_key))
        if existing:
            return task_dict(existing)
    task = Task(title=body.title.strip(), task_type=body.task_type,
                payload_json=json.dumps(body.payload, ensure_ascii=False), idempotency_key=idempotency_key)
    db.add(task)
    try:
        db.flush()
        audit(db, task.id, "task.created", None, "pending", {"task_type": task.task_type})
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            existing = db.scalar(select(Task).where(Task.idempotency_key == idempotency_key))
            if existing:
                return task_dict(existing)
        raise HTTPException(status_code=409, detail="任务创建冲突，请重试")
    db.refresh(task)
    return task_dict(task)


@app.get("/api/v1/tasks/{task_id}", dependencies=[Depends(require_admin)])
def get_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task_dict(task)


@app.post("/api/v1/tasks/{task_id}/approve", dependencies=[Depends(require_admin)])
def approve_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    result = db.execute(update(Task).where(Task.id == task_id, Task.status == "pending").values(status="approved"))
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"当前任务状态 {task.status} 不允许审批")
    audit(db, task_id, "task.approved", "pending", "approved")
    db.commit()
    db.refresh(task)
    return task_dict(task)


@app.post("/api/v1/tasks/{task_id}/cancel", dependencies=[Depends(require_admin)])
def cancel_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    result = db.execute(update(Task).where(Task.id == task_id, Task.status.in_(["pending", "approved"])).values(status="cancelled"))
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"当前任务状态 {task.status} 不允许取消")
    audit(db, task_id, "task.cancelled", task.status, "cancelled")
    db.commit()
    db.refresh(task)
    return task_dict(task)


@app.get("/api/v1/audit-events", dependencies=[Depends(require_admin)])
def list_audit_events(limit: int = 100, task_id: int | None = None, db: Session = Depends(get_db)):
    limit = max(1, min(limit, 500))
    query = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)
    if task_id is not None:
        query = query.where(AuditEvent.task_id == task_id)
    rows = db.scalars(query).all()
    return [{"id": e.id, "task_id": e.task_id, "actor": e.actor, "action": e.action,
             "from_status": e.from_status, "to_status": e.to_status,
             "detail": json.loads(e.detail_json), "created_at": e.created_at} for e in rows]


class WorkerClaim(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


class WorkerFinish(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    result: dict[str, Any] = Field(default_factory=dict)


class WorkerFailure(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    error_code: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    message: str = Field(min_length=1, max_length=500)


def require_worker(x_worker_token: str | None = Header(default=None, alias="X-Worker-Token")) -> None:
    if not settings.worker_token:
        raise HTTPException(status_code=503, detail="Worker 凭证尚未配置")
    if x_worker_token is None or not secrets.compare_digest(x_worker_token, settings.worker_token):
        raise HTTPException(status_code=401, detail="Worker 未授权")


@app.post("/api/v1/worker/claim", dependencies=[Depends(require_worker)])
def worker_claim(body: WorkerClaim, db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    lease_seconds = max(60, min(settings.worker_lease_seconds, 3600))
    stale_before = now - timedelta(seconds=lease_seconds)
    candidates = db.scalars(select(Task).where(
        (Task.status == "approved") |
        ((Task.status == "running") & (Task.claimed_at < stale_before))
    ).order_by(Task.id.asc()).limit(20)).all()
    for task in candidates:
        previous_status = task.status
        result = db.execute(update(Task).where(
            Task.id == task.id,
            ((Task.status == "approved") |
             ((Task.status == "running") & (Task.claimed_at < stale_before)))
        ).values(status="running", worker_id=body.worker_id, claimed_at=now,
                 attempt_count=Task.attempt_count + 1))
        if result.rowcount == 1:
            audit(db, task.id, "task.claimed", previous_status, "running",
                  {"worker_id": body.worker_id, "attempt": task.attempt_count + 1}, actor=f"worker:{body.worker_id}")
            db.commit()
            db.refresh(task)
            return {"task": task_dict(task)}
    db.rollback()
    return {"task": None}


@app.post("/api/v1/worker/tasks/{task_id}/complete", dependencies=[Depends(require_worker)])
def worker_complete(task_id: int, body: WorkerFinish, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status != "running" or task.worker_id != body.worker_id:
        raise HTTPException(status_code=409, detail="任务不属于该 Worker 或已不在运行状态")
    result = db.execute(update(Task).where(
        Task.id == task_id, Task.status == "running", Task.worker_id == body.worker_id
    ).values(status="succeeded", result_json=json.dumps(body.result, ensure_ascii=False)))
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="任务状态已变化")
    audit(db, task_id, "task.succeeded", "running", "succeeded", {"worker_id": body.worker_id}, actor=f"worker:{body.worker_id}")
    db.commit()
    db.refresh(task)
    return task_dict(task)


@app.post("/api/v1/worker/tasks/{task_id}/fail", dependencies=[Depends(require_worker)])
def worker_fail(task_id: int, body: WorkerFailure, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status != "running" or task.worker_id != body.worker_id:
        raise HTTPException(status_code=409, detail="任务不属于该 Worker 或已不在运行状态")
    result = db.execute(update(Task).where(
        Task.id == task_id, Task.status == "running", Task.worker_id == body.worker_id
    ).values(status="failed", result_json=json.dumps({
        "error_code": body.error_code, "message": body.message
    }, ensure_ascii=False)))
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="任务状态已变化")
    audit(db, task_id, "task.failed", "running", "failed",
          {"worker_id": body.worker_id, "error_code": body.error_code}, actor=f"worker:{body.worker_id}")
    db.commit()
    db.refresh(task)
    return task_dict(task)


class WorkerHeartbeat(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


@app.post("/api/v1/worker/tasks/{task_id}/heartbeat", dependencies=[Depends(require_worker)])
def worker_heartbeat(task_id: int, body: WorkerHeartbeat, db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    result = db.execute(update(Task).where(
        Task.id == task_id, Task.status == "running", Task.worker_id == body.worker_id
    ).values(claimed_at=now))
    if result.rowcount != 1:
        db.rollback()
        task = db.get(Task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        raise HTTPException(status_code=409, detail="任务租约已失效或不属于该 Worker")
    db.commit()
    task = db.get(Task, task_id)
    return {"task_id": task_id, "status": "running", "lease_renewed_at": task.claimed_at,
            "lease_seconds": max(60, min(settings.worker_lease_seconds, 3600))}


class WorkerLog(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    event_code: str = Field(min_length=1, max_length=64, pattern=r"^[A-Z0-9_.-]+$")
    message: str = Field(min_length=1, max_length=500)


def sanitize_log_message(message: str) -> str:
    clean = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer [REDACTED]", message)
    clean = re.sub(r"(?i)(token|password|secret|api[_-]?key)\s*[:=]\s*[^\s,;]+", r"\1=[REDACTED]", clean)
    clean = re.sub(r"[\r\n\t]+", " ", clean)
    return clean[:500]


@app.post("/api/v1/worker/tasks/{task_id}/logs", status_code=201, dependencies=[Depends(require_worker)])
def append_worker_log(task_id: int, body: WorkerLog, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status != "running" or task.worker_id != body.worker_id:
        raise HTTPException(status_code=409, detail="任务不属于该 Worker 或已不在运行状态")
    row = TaskLog(task_id=task_id, worker_id=body.worker_id, event_code=body.event_code,
                  message=sanitize_log_message(body.message))
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "task_id": row.task_id, "worker_id": row.worker_id,
            "event_code": row.event_code, "message": row.message, "created_at": row.created_at}


@app.get("/api/v1/tasks/{task_id}/logs", dependencies=[Depends(require_admin)])
def list_task_logs(task_id: int, limit: int = 100, before_id: int | None = None, db: Session = Depends(get_db)):
    if db.get(Task, task_id) is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    limit = max(1, min(limit, 500))
    query = select(TaskLog).where(TaskLog.task_id == task_id)
    if before_id is not None:
        query = query.where(TaskLog.id < before_id)
    rows = db.scalars(query.order_by(TaskLog.id.desc()).limit(limit + 1)).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = [{"id": row.id, "task_id": row.task_id, "worker_id": row.worker_id,
              "event_code": row.event_code, "message": row.message, "created_at": row.created_at}
             for row in rows]
    return {"items": items, "next_before_id": rows[-1].id if has_more and rows else None}
