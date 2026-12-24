import json
import secrets
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import settings
from .db import Base, engine, get_db
from .models import AuditEvent, Task


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    # Small additive migration for the existing single-node SQLite deployment.
    inspector = inspect(engine)
    columns = {c["name"] for c in inspector.get_columns("tasks")}
    if "idempotency_key" not in columns:
        with engine.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN idempotency_key VARCHAR(128)")
            conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_tasks_idempotency_key ON tasks (idempotency_key)")
    yield


app = FastAPI(title=settings.app_name, version="0.2.0", lifespan=lifespan)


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
            "created_at": t.created_at, "updated_at": t.updated_at}


def audit(db: Session, task_id: int | None, action: str, before: str | None, after: str | None, detail=None):
    db.add(AuditEvent(task_id=task_id, actor="admin", action=action, from_status=before,
                      to_status=after, detail_json=json.dumps(detail or {}, ensure_ascii=False)))


@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": "noon-ops-api", "version": "0.2.0"}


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
