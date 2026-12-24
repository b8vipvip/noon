import json
import secrets
from contextlib import asynccontextmanager
from typing import Any
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from .config import settings
from .db import Base, engine, get_db
from .models import Task

@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield

app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)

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

@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": "noon-ops-api", "version": "0.1.0"}

@app.get("/api/v1/tasks", dependencies=[Depends(require_admin)])
def list_tasks(limit: int = 50, db: Session = Depends(get_db)):
    limit = max(1, min(limit, 200))
    rows = db.scalars(select(Task).order_by(Task.id.desc()).limit(limit)).all()
    return [{"id": t.id, "title": t.title, "task_type": t.task_type, "status": t.status,
             "payload": json.loads(t.payload_json), "result": json.loads(t.result_json) if t.result_json else None,
             "created_at": t.created_at, "updated_at": t.updated_at} for t in rows]

@app.post("/api/v1/tasks", status_code=201, dependencies=[Depends(require_admin)])
def create_task(body: TaskCreate, db: Session = Depends(get_db)):
    task = Task(title=body.title, task_type=body.task_type, payload_json=json.dumps(body.payload, ensure_ascii=False))
    db.add(task)
    db.commit()
    db.refresh(task)
    return {"id": task.id, "title": task.title, "task_type": task.task_type, "status": task.status}

@app.get("/api/v1/tasks/{task_id}", dependencies=[Depends(require_admin)])
def get_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"id": task.id, "title": task.title, "task_type": task.task_type, "status": task.status,
            "payload": json.loads(task.payload_json), "result": json.loads(task.result_json) if task.result_json else None}
