import sys
sys.path.insert(0, "/var/lib/noon-ops/python-packages")
import csv
import hashlib
import ipaddress
import io
import json
import os
import re
import secrets
import uuid
from contextlib import asynccontextmanager
from typing import Any
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, ROUND_CEILING
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, File, Header, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, inspect, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import settings
from .db import Base, engine, get_db
from .models import (AuditEvent, FbnWarehouseSnapshot, FbnWarehouseSnapshotLine, FbnWarehouseSnapshotExceptionEvent, FbnSellerLabAsnEvidence, FbnDispatchBatch, FbnDispatchHandover, FbnDispatchExceptionEvent, FbnInboundPlanProcurementSource, FbnGrnUnidentifiedResolution, FbnGrnBatch, FbnGrnSubmission, FbnRejectedReturnSubmission, PurchaseOrderLandedCostAllocation, PurchaseOrderLandedCostLine, SupplierQuote, SupplierRFQ, SupplierQuoteTier, FbnGrnReconciliationLine, FbnInboundPlan, FbnInboundPlanLine, InventoryAdjustment, InventoryMovement, NoonExportJob, FbnInventoryReportStage, Product, ProfitScenario, PurchaseOrder, PurchaseOrderLine, Supplier, Task, TaskLog, NoonContentSubmissionClaim, ProductLocalizedContent, ProductImageAsset)
from .noon_client import (DATA_DIR, NoonApiError, batch_get_pricing, credential_status, get_product_offers, list_warehouses, save_credentials, test_connection, list_content_categories, list_content_category_attributes, upsert_content_product, get_content_product, list_export_categories, create_export, get_export_status)
from .fbn_inventory_report import (FbnInventoryReportError, MAX_REPORT_BYTES, parse_fbn_inventory_detail_csv)
from .fbn_ksa_fees import KsaFbnFeeInput, calculate_ksa_fbn_fees


def ensure_task_claim_token_index(connection) -> None:
    """Add the task claim-token lookup index to existing SQLite/PostgreSQL databases."""
    indexes = {index["name"] for index in inspect(connection).get_indexes("tasks")}
    if "ix_tasks_claim_token" not in indexes:
        connection.exec_driver_sql(
            "CREATE INDEX ix_tasks_claim_token ON tasks (claim_token)"
        )


def ensure_task_claimed_at_column(connection) -> None:
    """Add the lease timestamp using a type supported by the active database."""
    columns = {column["name"] for column in inspect(connection).get_columns("tasks")}
    if "claimed_at" in columns:
        return
    dialect = connection.dialect.name
    if dialect == "postgresql":
        column_type = "TIMESTAMP WITH TIME ZONE"
    elif dialect == "sqlite":
        column_type = "DATETIME"
    else:
        raise RuntimeError(f"Unsupported database dialect for claimed_at migration: {dialect}")
    connection.exec_driver_sql(
        f"ALTER TABLE tasks ADD COLUMN claimed_at {column_type}"
    )


def ensure_dispatch_batch_ref_column(connection) -> None:
    """Add the optional dispatch batch reference to existing exception ledgers."""
    columns = {column["name"] for column in inspect(connection).get_columns(
        "fbn_dispatch_exception_events")}
    if "dispatch_batch_ref" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE fbn_dispatch_exception_events ADD COLUMN dispatch_batch_ref VARCHAR(96)"
        )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_fbn_dispatch_exception_events_dispatch_batch_ref "
        "ON fbn_dispatch_exception_events (dispatch_batch_ref)"
    )


def ensure_grn_dispatch_batch_ref_column(connection) -> None:
    """Add the optional dispatch batch link to existing GRN batch ledgers."""
    columns = {column["name"] for column in inspect(connection).get_columns("fbn_grn_batches")}
    if "dispatch_batch_ref" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE fbn_grn_batches ADD COLUMN dispatch_batch_ref VARCHAR(96)"
        )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_fbn_grn_batches_dispatch_batch_ref "
        "ON fbn_grn_batches (dispatch_batch_ref)"
    )


def ensure_supplier_rfq_quote_columns(connection) -> None:
    """Add RFQ evidence/follow-up and textile quote specification fields idempotently."""
    inspector = inspect(connection)
    rfq_columns = {column["name"] for column in inspector.get_columns("supplier_rfqs")}
    quote_columns = {column["name"] for column in inspector.get_columns("supplier_quotes")}
    rfq_additions = {
        "attachment_refs_json": "TEXT NOT NULL DEFAULT '[]'",
    }
    for name, sql_type in rfq_additions.items():
        if name not in rfq_columns:
            connection.exec_driver_sql(f"ALTER TABLE supplier_rfqs ADD COLUMN {name} {sql_type}")
    if "last_followup_at" not in rfq_columns:
        column_type = "TIMESTAMP WITH TIME ZONE" if connection.dialect.name == "postgresql" else "DATETIME"
        connection.exec_driver_sql(f"ALTER TABLE supplier_rfqs ADD COLUMN last_followup_at {column_type}")
    quote_additions = {
        "fiber_composition": "VARCHAR(180)",
        "gsm": "NUMERIC(10, 2)",
        "yarn_count": "VARCHAR(80)",
        "weave_finish": "VARCHAR(180)",
        "dimensions": "VARCHAR(180)",
        "packed_length_cm": "NUMERIC(10, 2)",
        "packed_width_cm": "NUMERIC(10, 2)",
        "packed_height_cm": "NUMERIC(10, 2)",
        "packed_weight_kg": "NUMERIC(10, 3)",
        "country_of_origin": "VARCHAR(2)",
        "test_report_refs_json": "TEXT NOT NULL DEFAULT '[]'",
        "rfq_id": "INTEGER REFERENCES supplier_rfqs(id)",
    }
    for name, sql_type in quote_additions.items():
        if name not in quote_columns:
            connection.exec_driver_sql(f"ALTER TABLE supplier_quotes ADD COLUMN {name} {sql_type}")
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_supplier_quotes_rfq_id ON supplier_quotes (rfq_id)"
    )


def ensure_supplier_qualification_columns(connection) -> None:
    """Add supplier qualification state/evidence without rewriting existing supplier records."""
    columns = {column["name"] for column in inspect(connection).get_columns("suppliers")}
    if "qualification_status" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE suppliers ADD COLUMN qualification_status VARCHAR(24) NOT NULL DEFAULT 'lead_only'"
        )
    if "qualification_evidence_json" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE suppliers ADD COLUMN qualification_evidence_json TEXT NOT NULL DEFAULT '{}'"
        )
    if "qualified_at" not in columns:
        if connection.dialect.name == "postgresql":
            column_type = "TIMESTAMP WITH TIME ZONE"
        elif connection.dialect.name == "sqlite":
            column_type = "DATETIME"
        else:
            raise RuntimeError(f"Unsupported database dialect for qualified_at migration: {connection.dialect.name}")
        connection.exec_driver_sql(f"ALTER TABLE suppliers ADD COLUMN qualified_at {column_type}")


def ensure_rejected_return_grn_batch_ref_column(connection) -> None:
    """Add the optional GRN batch link to existing rejected-return ledgers."""
    columns = {column["name"] for column in inspect(connection).get_columns(
        "fbn_rejected_return_submissions")}
    if "grn_batch_ref" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE fbn_rejected_return_submissions ADD COLUMN grn_batch_ref VARCHAR(96)"
        )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_fbn_rejected_return_submissions_grn_batch_ref "
        "ON fbn_rejected_return_submissions (grn_batch_ref)"
    )


@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.environment == "test":
        yield
        return
    Base.metadata.create_all(bind=engine)
    # Small additive migration for the existing single-node SQLite deployment.
    inspector = inspect(engine)
    columns = {c["name"] for c in inspector.get_columns("tasks")}
    product_columns = {c["name"] for c in inspector.get_columns("products")}
    purchase_order_line_columns = {c["name"] for c in inspector.get_columns("purchase_order_lines")}
    with engine.begin() as conn:
        if "landed_costed_quantity" not in purchase_order_line_columns:
            conn.exec_driver_sql("ALTER TABLE purchase_order_lines ADD COLUMN landed_costed_quantity INTEGER NOT NULL DEFAULT 0")
        if "idempotency_key" not in columns:
            conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN idempotency_key VARCHAR(128)")
            conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_tasks_idempotency_key ON tasks (idempotency_key)")
        if "worker_id" not in columns:
            conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN worker_id VARCHAR(128)")
        if "claimed_at" not in columns:
            ensure_task_claimed_at_column(conn)
        if "claim_token" not in columns:
            conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN claim_token VARCHAR(32)")
        ensure_task_claim_token_index(conn)
        ensure_dispatch_batch_ref_column(conn)
        ensure_grn_dispatch_batch_ref_column(conn)
        ensure_rejected_return_grn_batch_ref_column(conn)
        ensure_supplier_qualification_columns(conn)
        ensure_supplier_rfq_quote_columns(conn)
        if "attempt_count" not in columns:
            conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0")
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_tasks_status_claimed_at ON tasks (status, claimed_at)")
        product_additions = {
            "pbarcode": "VARCHAR(64)",
            "length_cm": "NUMERIC(10, 2)",
            "width_cm": "NUMERIC(10, 2)",
            "height_cm": "NUMERIC(10, 2)",
            "weight_kg": "NUMERIC(10, 3)",
        }
        for column_name, column_type in product_additions.items():
            if column_name not in product_columns:
                conn.exec_driver_sql(f"ALTER TABLE products ADD COLUMN {column_name} {column_type}")
        conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_products_pbarcode ON products (pbarcode)")
    yield


app = FastAPI(title=settings.app_name, version="0.5.0", lifespan=lifespan)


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
    return {"status": "ok", "service": "noon-ops-api", "version": "0.5.0"}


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
    claim_token: str = Field(min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$")
    result: dict[str, Any] = Field(default_factory=dict)


class WorkerFailure(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    claim_token: str = Field(min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$")
    error_code: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    message: str = Field(min_length=1, max_length=500)


def require_worker(x_worker_token: str | None = Header(default=None, alias="X-Worker-Token")) -> None:
    if not settings.worker_token:
        raise HTTPException(status_code=503, detail="Worker 凭证尚未配置")
    if x_worker_token is None or not secrets.compare_digest(x_worker_token, settings.worker_token):
        raise HTTPException(status_code=401, detail="Worker 未授权")


def worker_claim_candidates_query(stale_before: datetime):
    """Build a queue query that skips tasks locked by other PostgreSQL workers."""
    return select(Task).where(
        (Task.status == "approved") |
        ((Task.status == "running") & (Task.claimed_at < stale_before))
    ).order_by(Task.id.asc()).limit(1).with_for_update(skip_locked=True)


@app.post("/api/v1/worker/claim", dependencies=[Depends(require_worker)])
def worker_claim(body: WorkerClaim, db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    lease_seconds = max(60, min(settings.worker_lease_seconds, 3600))
    stale_before = now - timedelta(seconds=lease_seconds)
    candidates = db.scalars(worker_claim_candidates_query(stale_before)).all()
    for task in candidates:
        previous_status = task.status
        result = db.execute(update(Task).where(
            Task.id == task.id,
            ((Task.status == "approved") |
             ((Task.status == "running") & (Task.claimed_at < stale_before)))
        ).values(status="running", worker_id=body.worker_id, claimed_at=now,
                 claim_token=secrets.token_hex(16), attempt_count=Task.attempt_count + 1),
            execution_options={"synchronize_session": False})
        if result.rowcount == 1:
            audit(db, task.id, "task.claimed", previous_status, "running",
                  {"worker_id": body.worker_id, "attempt": task.attempt_count + 1}, actor=f"worker:{body.worker_id}")
            db.commit()
            db.refresh(task)
            return {"task": {**task_dict(task), "claim_token": task.claim_token}}
    db.rollback()
    return {"task": None}


@app.post("/api/v1/worker/tasks/{task_id}/complete", dependencies=[Depends(require_worker)])
def worker_complete(task_id: int, body: WorkerFinish, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status != "running" or task.worker_id != body.worker_id or not secrets.compare_digest(task.claim_token or "", body.claim_token):
        raise HTTPException(status_code=409, detail="任务不属于该 Worker 或已不在运行状态")
    result = db.execute(update(Task).where(
        Task.id == task_id, Task.status == "running", Task.worker_id == body.worker_id,
        Task.claim_token == body.claim_token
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
    if task.status != "running" or task.worker_id != body.worker_id or not secrets.compare_digest(task.claim_token or "", body.claim_token):
        raise HTTPException(status_code=409, detail="任务不属于该 Worker 或已不在运行状态")
    result = db.execute(update(Task).where(
        Task.id == task_id, Task.status == "running", Task.worker_id == body.worker_id,
        Task.claim_token == body.claim_token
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
    claim_token: str = Field(min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$")


@app.post("/api/v1/worker/tasks/{task_id}/heartbeat", dependencies=[Depends(require_worker)])
def worker_heartbeat(task_id: int, body: WorkerHeartbeat, db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    result = db.execute(update(Task).where(
        Task.id == task_id, Task.status == "running", Task.worker_id == body.worker_id,
        Task.claim_token == body.claim_token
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
    claim_token: str = Field(min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$")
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
    if task.status != "running" or task.worker_id != body.worker_id or not secrets.compare_digest(task.claim_token or "", body.claim_token):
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


# Procurement and stock ledger: no external Noon write operations are performed here.
class SupplierCreate(BaseModel):
    name: str = Field(min_length=2, max_length=180)
    country: str = Field(min_length=2, max_length=80)
    website: str | None = Field(default=None, max_length=300)
    notes: str | None = Field(default=None, max_length=1000)


class SupplierQualificationUpdate(BaseModel):
    qualification_status: str = Field(pattern=r"^(lead_only|under_review|approved|rejected)$")
    evidence: dict[str, str] = Field(default_factory=dict)
    notes: str | None = Field(default=None, max_length=1000)


class SupplierLeadUpdate(BaseModel):
    country: str | None = Field(default=None, min_length=2, max_length=80)
    website: str | None = Field(default=None, max_length=300)
    notes: str | None = Field(default=None, max_length=1000)


class SupplierEvidenceRef(BaseModel):
    name: str = Field(min_length=1, max_length=180)
    url: str = Field(min_length=8, max_length=1000)
    sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    mime_type: str | None = Field(default=None, max_length=120)

    @field_validator("url")
    @classmethod
    def evidence_url_must_be_https(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("证据链接必须使用 HTTPS")
        return value


class SupplierRFQCreate(BaseModel):
    rfq_no: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    supplier_id: int = Field(gt=0)
    product_id: int | None = Field(default=None, gt=0)
    channel: str = Field(default="email", pattern=r"^(email|alibaba|made_in_china|whatsapp|phone|other)$")
    contact_name: str | None = Field(default=None, max_length=180)
    recipient: str | None = Field(default=None, max_length=300)
    subject: str | None = Field(default=None, max_length=240)
    status: str = Field(default="draft", pattern=r"^draft$")
    sent_at: datetime | None = None
    external_message_id: str | None = Field(default=None, max_length=180)
    source_url: str | None = Field(default=None, max_length=500)
    attachment_refs: list[SupplierEvidenceRef] = Field(default_factory=list, max_length=20)
    notes: str | None = Field(default=None, max_length=4000)


class SupplierRFQStatusUpdate(BaseModel):
    status: str = Field(pattern=r"^(draft|sent|delivery_failed|replied|awaiting_documents|sample_requested|sample_received|sample_approved|closed)$")
    sent_at: datetime | None = None
    external_message_id: str | None = Field(default=None, max_length=180)
    last_followup_at: datetime | None = None
    notes: str | None = Field(default=None, max_length=4000)


class SupplierQuoteTierCreate(BaseModel):
    min_quantity: int = Field(gt=0, le=1000000)
    unit_cost: Decimal = Field(ge=0, max_digits=14, decimal_places=4)
    currency: str = Field(pattern=r"^(CNY|SAR|AED|USD)$")
    incoterm: str | None = Field(default=None, pattern=r"^(EXW|FCA|FAS|FOB|CFR|CIF|CPT|CIP|DAP|DPU|DDP)$")
    named_place: str | None = Field(default=None, max_length=180)
    sample_cost: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=4)
    shipping_cost: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=4)
    packaging_cost: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=4)
    lead_time_days: int | None = Field(default=None, ge=0, le=3650)
    valid_until: date | None = None
    payment_terms: str | None = Field(default=None, max_length=240)
    notes: str | None = Field(default=None, max_length=1000)


class SupplierQuoteCreate(BaseModel):
    quote_no: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    supplier_id: int = Field(gt=0)
    product_id: int = Field(gt=0)
    rfq_id: int | None = Field(default=None, gt=0)
    currency: str = Field(default="CNY", pattern=r"^(CNY|SAR|AED|USD)$")
    unit_cost: Decimal = Field(ge=0, max_digits=14, decimal_places=4)
    moq: int = Field(default=1, gt=0, le=1000000)
    lead_time_days: int = Field(default=0, ge=0, le=3650)
    valid_until: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    fiber_composition: str | None = Field(default=None, max_length=180)
    gsm: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    yarn_count: str | None = Field(default=None, max_length=80)
    weave_finish: str | None = Field(default=None, max_length=180)
    dimensions: str | None = Field(default=None, max_length=180)
    packed_length_cm: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    packed_width_cm: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    packed_height_cm: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    packed_weight_kg: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=3)
    country_of_origin: str | None = Field(default=None, pattern=r"^(CN|HK|SA|AE|GB|IN|PK|TR)$")
    test_report_refs: list["SupplierEvidenceRef"] = Field(default_factory=list, max_length=20)


class SupplierQuotePurchaseDraftInput(BaseModel):
    order_no: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    quantity: int = Field(gt=0, le=100000)
    notes: str | None = Field(default=None, max_length=1000)



class SupplierQuoteProfitPreviewInput(BaseModel):
    country: str = Field(default="sa", pattern=r"^(sa|ae)$")
    selling_price: Decimal = Field(gt=0, max_digits=14, decimal_places=4)
    exchange_rate_to_market: Decimal = Field(gt=0, max_digits=14, decimal_places=8)
    fx_note: str = Field(min_length=3, max_length=200)
    inbound_shipping_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    customs_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    referral_fee_rate: Decimal = Field(default=Decimal("0.27"), ge=0, le=1, max_digits=8, decimal_places=6, description="Noon KSA/UAE Fashion > Apparel default from 2026-09-10; verify brand/PST exceptions in Seller Lab.")
    fulfilment_fee: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    storage_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    advertising_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    return_reserve: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    other_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    vat_rate: Decimal | None = Field(default=None, ge=0, le=1, max_digits=8, decimal_places=6)

class PurchaseOrderLandedProfitPreviewInput(BaseModel):
    country: str = Field(default="sa", pattern=r"^(sa|ae)$")
    selling_price: Decimal = Field(gt=0, max_digits=14, decimal_places=4)
    exchange_rate_to_market: Decimal = Field(gt=0, max_digits=14, decimal_places=8)
    fx_note: str = Field(min_length=3, max_length=200)
    referral_fee_rate: Decimal = Field(default=Decimal("0.27"), ge=0, le=1, max_digits=8, decimal_places=6, description="Noon KSA/UAE Fashion > Apparel default from 2026-09-10; verify brand/PST exceptions in Seller Lab.")
    fulfilment_fee: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    storage_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    advertising_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    return_reserve: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    other_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    vat_rate: Decimal | None = Field(default=None, ge=0, le=1, max_digits=8, decimal_places=6)


class ProductCreate(BaseModel):
    sku: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=2, max_length=180)
    category: str = Field(default="Shemagh", min_length=2, max_length=80)
    material: str | None = Field(default=None, max_length=120)
    size: str | None = Field(default=None, max_length=80)
    color_or_pattern: str | None = Field(default=None, max_length=100)
    pbarcode: str | None = Field(default=None, min_length=4, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    length_cm: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    width_cm: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    height_cm: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    weight_kg: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=3)


class ProductLocalizedContentUpsert(BaseModel):
    country: str = Field(pattern=r"^(sa|ae)$")
    language: str = Field(pattern=r"^(en|ar)$")
    title: str = Field(min_length=2, max_length=180)
    description: str = Field(min_length=10, max_length=5000)
    bullet_points: list[str] = Field(default_factory=list, max_length=5)

    @field_validator("title", "description")
    @classmethod
    def trim_localized_text(cls, value: str):
        value = value.strip()
        if not value:
            raise ValueError("内容不能为空")
        return value

    @field_validator("bullet_points")
    @classmethod
    def validate_bullets(cls, values: list[str]):
        cleaned = [value.strip() for value in values]
        if any(not value or len(value) > 300 for value in cleaned):
            raise ValueError("每条卖点必须为 1-300 个字符")
        if len({value.casefold() for value in cleaned}) != len(cleaned):
            raise ValueError("卖点不能重复")
        return cleaned


class ProductImageAssetUpsert(BaseModel):
    asset_ref: str = Field(min_length=3, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    image_url: str = Field(min_length=12, max_length=2048)
    alt_text: str = Field(min_length=3, max_length=300)
    country: str = Field(default="all", pattern=r"^(all|sa|ae)$")
    role: str = Field(default="gallery", pattern=r"^(primary|gallery)$")
    sort_order: int = Field(default=0, ge=0, le=1000)

    @field_validator("image_url")
    @classmethod
    def validate_public_https_image_url(cls, value: str):
        value = value.strip()
        try:
            parsed = urlsplit(value)
            host = parsed.hostname
            if parsed.scheme != "https" or not host or parsed.username or parsed.password:
                raise ValueError("图片地址必须是无用户凭据的 HTTPS 公网 URL")
            if host.lower() in {"localhost"} or host.lower().endswith(".local") or "." not in host:
                raise ValueError("图片地址主机名必须是公网域名")
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                address = None
            if address is not None and not address.is_global:
                raise ValueError("不允许使用非公网 IP 地址")
            if parsed.fragment:
                raise ValueError("图片地址不能包含 URL fragment")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("图片地址格式无效") from exc
        return value


class PurchaseOrderLineCreate(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=100000)
    unit_cost: Decimal = Field(ge=0, max_digits=14, decimal_places=4)


class PurchaseOrderCreate(BaseModel):
    order_no: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    supplier_id: int = Field(gt=0)
    currency: str = Field(default="CNY", pattern=r"^(CNY|SAR|USD)$")
    lines: list[PurchaseOrderLineCreate] = Field(min_length=1, max_length=100)
    notes: str | None = Field(default=None, max_length=1000)


class ReceiptLine(BaseModel):
    purchase_order_line_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=100000)


class PurchaseReceipt(BaseModel):
    lines: list[ReceiptLine] = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=500)


class InventoryAdjustmentCreate(BaseModel):
    adjustment_no: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    product_id: int = Field(gt=0)
    quantity_delta: int = Field(ge=-100000, le=100000)

    @field_validator("quantity_delta")
    @classmethod
    def quantity_delta_must_be_nonzero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("quantity_delta must not be zero")
        return value
    reason: str = Field(min_length=3, max_length=500)


def supplier_dict(item: Supplier):
    try:
        qualification_evidence = json.loads(item.qualification_evidence_json or "{}")
    except (TypeError, ValueError):
        qualification_evidence = {}
    return {"id": item.id, "name": item.name, "country": item.country,
            "website": item.website, "notes": item.notes, "status": item.status,
            "qualification_status": item.qualification_status,
            "qualification_evidence": qualification_evidence,
            "qualified_at": item.qualified_at,
            "created_at": item.created_at}


def product_dict(item: Product):
    return {"id": item.id, "sku": item.sku, "name": item.name, "category": item.category,
            "material": item.material, "size": item.size, "color_or_pattern": item.color_or_pattern,
            "pbarcode": item.pbarcode,
            "length_cm": str(item.length_cm) if item.length_cm is not None else None,
            "width_cm": str(item.width_cm) if item.width_cm is not None else None,
            "height_cm": str(item.height_cm) if item.height_cm is not None else None,
            "weight_kg": str(item.weight_kg) if item.weight_kg is not None else None,
            "status": item.status, "created_at": item.created_at}


def purchase_order_dict(db: Session, order: PurchaseOrder):
    lines = db.scalars(select(PurchaseOrderLine).where(
        PurchaseOrderLine.purchase_order_id == order.id
    ).order_by(PurchaseOrderLine.id)).all()
    return {
        "id": order.id, "order_no": order.order_no, "supplier_id": order.supplier_id,
        "currency": order.currency, "status": order.status, "total_amount": str(order.total_amount),
        "notes": order.notes, "created_at": order.created_at,
        "lines": [{"id": line.id, "product_id": line.product_id, "quantity": line.quantity,
                   "received_quantity": line.received_quantity,
                   "unit_cost": str(line.unit_cost),
                   "line_total": str(line.unit_cost * line.quantity)} for line in lines]
    }




def supplier_rfq_dict(db: Session, row: SupplierRFQ):
    supplier = db.get(Supplier, row.supplier_id)
    product = db.get(Product, row.product_id) if row.product_id else None
    return {
        "id": row.id, "rfq_no": row.rfq_no, "supplier_id": row.supplier_id,
        "supplier_name": supplier.name if supplier else None,
        "product_id": row.product_id, "sku": product.sku if product else None,
        "channel": row.channel, "contact_name": row.contact_name, "recipient": row.recipient,
        "subject": row.subject, "status": row.status, "sent_at": row.sent_at,
        "external_message_id": row.external_message_id, "source_url": row.source_url,
        "attachment_refs": json.loads(row.attachment_refs_json or "[]"),
        "last_followup_at": row.last_followup_at, "notes": row.notes, "created_at": row.created_at, "updated_at": row.updated_at
    }


def supplier_quote_tier_dict(row: SupplierQuoteTier):
    return {
        "id": row.id, "quote_id": row.quote_id, "min_quantity": row.min_quantity,
        "unit_cost": str(row.unit_cost), "currency": row.currency,
        "incoterm": row.incoterm, "named_place": row.named_place,
        "sample_cost": str(row.sample_cost) if row.sample_cost is not None else None,
        "shipping_cost": str(row.shipping_cost) if row.shipping_cost is not None else None,
        "packaging_cost": str(row.packaging_cost) if row.packaging_cost is not None else None,
        "lead_time_days": row.lead_time_days, "valid_until": row.valid_until,
        "payment_terms": row.payment_terms, "notes": row.notes, "created_at": row.created_at
    }


@app.post("/api/v1/supplier-rfqs", status_code=201, dependencies=[Depends(require_admin)])
def create_supplier_rfq(body: SupplierRFQCreate, db: Session = Depends(get_db)):
    rfq_no = body.rfq_no.strip()
    if db.scalar(select(SupplierRFQ.id).where(SupplierRFQ.rfq_no == rfq_no)):
        raise HTTPException(status_code=409, detail="RFQ 编号已存在")
    supplier = db.get(Supplier, body.supplier_id)
    if supplier is None:
        raise HTTPException(status_code=404, detail="供应商不存在")
    if body.product_id is not None and db.get(Product, body.product_id) is None:
        raise HTTPException(status_code=404, detail="商品 SKU 不存在")
    payload = body.model_dump(exclude={"rfq_no", "attachment_refs"})
    payload["attachment_refs_json"] = json.dumps([item.model_dump() for item in body.attachment_refs])
    row = SupplierRFQ(**payload, rfq_no=rfq_no)
    db.add(row)
    db.flush()
    audit(db, None, "supplier_rfq.created", None, "draft", {
        "rfq_id": row.id, "rfq_no": row.rfq_no, "supplier_id": row.supplier_id,
        "product_id": row.product_id, "channel": row.channel
    })
    db.commit()
    db.refresh(row)
    return supplier_rfq_dict(db, row)


@app.get("/api/v1/supplier-rfqs", dependencies=[Depends(require_admin)])
def list_supplier_rfqs(supplier_id: int | None = None, status: str | None = None,
                       limit: int = 200, db: Session = Depends(get_db)):
    allowed = {"draft", "sent", "delivery_failed", "replied", "awaiting_documents",
               "sample_requested", "sample_received", "sample_approved", "closed"}
    if status is not None and status not in allowed:
        raise HTTPException(status_code=422, detail="RFQ 状态无效")
    query = select(SupplierRFQ)
    if supplier_id is not None:
        query = query.where(SupplierRFQ.supplier_id == supplier_id)
    if status is not None:
        query = query.where(SupplierRFQ.status == status)
    rows = db.scalars(query.order_by(SupplierRFQ.created_at.desc(), SupplierRFQ.id.desc())
                      .limit(max(1, min(limit, 500)))).all()
    return [supplier_rfq_dict(db, row) for row in rows]


@app.patch("/api/v1/supplier-rfqs/{rfq_id}/status", dependencies=[Depends(require_admin)])
def update_supplier_rfq_status(rfq_id: int, body: SupplierRFQStatusUpdate, db: Session = Depends(get_db)):
    row = db.get(SupplierRFQ, rfq_id)
    if row is None:
        raise HTTPException(status_code=404, detail="RFQ 记录不存在")
    if row.status == "closed" and body.status != "closed":
        raise HTTPException(status_code=409, detail="已关闭 RFQ 不允许重新打开；请创建新的 RFQ 记录")
    before = row.status
    row.status = body.status
    if body.sent_at is not None:
        row.sent_at = body.sent_at
    elif body.status == "sent" and row.sent_at is None:
        row.sent_at = datetime.now(timezone.utc)
    if body.external_message_id is not None:
        row.external_message_id = body.external_message_id
    if body.last_followup_at is not None:
        row.last_followup_at = body.last_followup_at
    elif body.status in {"sent", "delivery_failed", "replied", "awaiting_documents", "sample_requested", "sample_received", "sample_approved"}:
        row.last_followup_at = datetime.now(timezone.utc)
    if body.notes is not None:
        row.notes = body.notes
    audit(db, None, "supplier_rfq.status_changed", before, row.status, {
        "rfq_id": row.id, "rfq_no": row.rfq_no, "external_message_id": row.external_message_id
    })
    db.commit()
    db.refresh(row)
    return supplier_rfq_dict(db, row)


@app.post("/api/v1/supplier-quotes/{quote_id}/tiers", status_code=201,
          dependencies=[Depends(require_admin)])
def create_supplier_quote_tier(quote_id: int, body: SupplierQuoteTierCreate, db: Session = Depends(get_db)):
    quote = db.get(SupplierQuote, quote_id)
    if quote is None:
        raise HTTPException(status_code=404, detail="供应商报价不存在")
    if quote.currency != body.currency:
        raise HTTPException(status_code=422, detail="阶梯报价币种必须与所属正式报价一致")
    if db.scalar(select(SupplierQuoteTier.id).where(
        SupplierQuoteTier.quote_id == quote_id,
        SupplierQuoteTier.min_quantity == body.min_quantity
    )):
        raise HTTPException(status_code=409, detail="该数量档位已存在")
    row = SupplierQuoteTier(quote_id=quote_id, **body.model_dump())
    db.add(row)
    db.flush()
    audit(db, None, "supplier_quote_tier.created", None, str(row.unit_cost), {
        "quote_id": quote_id, "tier_id": row.id, "min_quantity": row.min_quantity,
        "currency": row.currency
    })
    db.commit()
    db.refresh(row)
    return supplier_quote_tier_dict(row)


@app.get("/api/v1/supplier-quotes/{quote_id}/tiers", dependencies=[Depends(require_admin)])
def list_supplier_quote_tiers(quote_id: int, db: Session = Depends(get_db)):
    if db.get(SupplierQuote, quote_id) is None:
        raise HTTPException(status_code=404, detail="供应商报价不存在")
    rows = db.scalars(select(SupplierQuoteTier).where(
        SupplierQuoteTier.quote_id == quote_id
    ).order_by(SupplierQuoteTier.min_quantity, SupplierQuoteTier.id)).all()
    return [supplier_quote_tier_dict(row) for row in rows]


@app.post("/api/v1/suppliers", status_code=201, dependencies=[Depends(require_admin)])
def create_supplier(body: SupplierCreate, db: Session = Depends(get_db)):
    existing = db.scalar(select(Supplier).where(func.lower(Supplier.name) == body.name.strip().lower()))
    if existing:
        raise HTTPException(status_code=409, detail="供应商名称已存在")
    item = Supplier(name=body.name.strip(), country=body.country.strip(),
                    website=body.website, notes=body.notes)
    db.add(item)
    db.flush()
    audit(db, None, "supplier.created", None, None, {"supplier_id": item.id})
    db.commit()
    db.refresh(item)
    return supplier_dict(item)


@app.get("/api/v1/suppliers", dependencies=[Depends(require_admin)])
def list_suppliers(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.scalars(select(Supplier).order_by(Supplier.id.desc()).limit(max(1, min(limit, 500)))).all()
    return [supplier_dict(row) for row in rows]


@app.patch("/api/v1/suppliers/{supplier_id}", dependencies=[Depends(require_admin)])
def update_supplier_lead(supplier_id: int, body: SupplierLeadUpdate, db: Session = Depends(get_db)):
    supplier = db.get(Supplier, supplier_id)
    if supplier is None:
        raise HTTPException(status_code=404, detail="供应商不存在")
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=422, detail="至少提供一个需要更新的供应商线索字段")
    before = {}
    after = {}
    for key, value in changes.items():
        normalized = value.strip() if isinstance(value, str) else value
        if key in {"website", "notes"} and normalized == "":
            normalized = None
        before[key] = getattr(supplier, key)
        setattr(supplier, key, normalized)
        after[key] = normalized
    audit(db, None, "supplier.lead.updated", json.dumps(before, ensure_ascii=False),
          json.dumps(after, ensure_ascii=False), {"supplier_id": supplier.id, "changed_fields": sorted(changes)})
    db.commit()
    db.refresh(supplier)
    return supplier_dict(supplier)


@app.post("/api/v1/suppliers/{supplier_id}/qualification", dependencies=[Depends(require_admin)])
def update_supplier_qualification(supplier_id: int, body: SupplierQualificationUpdate,
                                  db: Session = Depends(get_db)):
    supplier = db.get(Supplier, supplier_id)
    if supplier is None:
        raise HTTPException(status_code=404, detail="供应商不存在")
    evidence = {str(key).strip(): str(value).strip() for key, value in body.evidence.items()
                if str(key).strip() and str(value).strip()}
    if body.qualification_status == "approved":
        required = {
            "business_registration_ref": "营业主体登记证明",
            "vat_or_tax_registration_ref": "税务登记/VAT 证明",
            "formal_quote_ref": "正式报价文件",
            "sample_approval_ref": "样品验收记录",
            "product_spec_ref": "商品规格书",
            "origin_evidence_ref": "原产地/来源证明",
        }
        missing = []
        invalid = []
        placeholder_values = {
            "pending", "tbd", "n/a", "na", "none", "unknown",
            "not received", "not available", "placeholder", "to be provided",
            "待补充", "待提供", "暂无", "无", "未提供",
        }
        reference_pattern = re.compile(r"^(?:LIBRARY|DOC|FILE|AUDIT):[A-Za-z0-9][A-Za-z0-9._:/-]{2,127}$", re.IGNORECASE)
        for key, label in required.items():
            value = evidence.get(key, "")
            normalized = value.strip()
            lowered = normalized.casefold()
            if not normalized or lowered in placeholder_values:
                missing.append(label)
                continue
            if reference_pattern.fullmatch(normalized):
                continue
            if normalized.startswith("https://"):
                parsed = urlsplit(normalized)
                if parsed.hostname and not parsed.username and not parsed.password:
                    continue
            invalid.append(label)
        if missing or invalid:
            raise HTTPException(status_code=422, detail={
                "message": "供应商资料未满足采购准入要求",
                "missing_evidence": missing,
                "invalid_evidence": invalid,
                "accepted_reference_formats": ["LIBRARY:<id>", "DOC:<id>", "FILE:<id>", "AUDIT:<id>", "https://<controlled-document-url>"],
            })
        supplier.qualified_at = datetime.now(timezone.utc)
    else:
        supplier.qualified_at = None
    previous = supplier.qualification_status
    supplier.qualification_status = body.qualification_status
    supplier.qualification_evidence_json = json.dumps(evidence, ensure_ascii=False, sort_keys=True)
    audit(db, None, "supplier.qualification.updated", previous, body.qualification_status, {
        "supplier_id": supplier.id, "evidence_keys": sorted(evidence.keys()),
        "notes": body.notes,
    })
    db.commit()
    db.refresh(supplier)
    return supplier_dict(supplier)


def supplier_quote_dict(db: Session, row: SupplierQuote):
    supplier = db.get(Supplier, row.supplier_id)
    product = db.get(Product, row.product_id)
    return {
        "id": row.id, "quote_no": row.quote_no, "supplier_id": row.supplier_id,
        "supplier_name": supplier.name if supplier else None,
        "product_id": row.product_id, "sku": product.sku if product else None,
        "product_name": product.name if product else None, "rfq_id": row.rfq_id,
        "rfq_no": db.get(SupplierRFQ, row.rfq_id).rfq_no if row.rfq_id and db.get(SupplierRFQ, row.rfq_id) else None,
        "currency": row.currency,
        "unit_cost": str(row.unit_cost), "moq": row.moq,
        "lead_time_days": row.lead_time_days, "valid_until": row.valid_until,
        "status": row.status, "notes": row.notes,
        "fiber_composition": row.fiber_composition, "gsm": str(row.gsm) if row.gsm is not None else None,
        "yarn_count": row.yarn_count, "weave_finish": row.weave_finish, "dimensions": row.dimensions,
        "packed_length_cm": str(row.packed_length_cm) if row.packed_length_cm is not None else None,
        "packed_width_cm": str(row.packed_width_cm) if row.packed_width_cm is not None else None,
        "packed_height_cm": str(row.packed_height_cm) if row.packed_height_cm is not None else None,
        "packed_weight_kg": str(row.packed_weight_kg) if row.packed_weight_kg is not None else None,
        "country_of_origin": row.country_of_origin,
        "test_report_refs": json.loads(row.test_report_refs_json or "[]"),
        "created_at": row.created_at
    }


@app.post("/api/v1/supplier-quotes", status_code=201, dependencies=[Depends(require_admin)])
def create_supplier_quote(body: SupplierQuoteCreate, db: Session = Depends(get_db)):
    quote_no = body.quote_no.strip()
    if db.scalar(select(SupplierQuote.id).where(SupplierQuote.quote_no == quote_no)):
        raise HTTPException(status_code=409, detail="供应商报价编号已存在")
    supplier = db.get(Supplier, body.supplier_id)
    if supplier is None or supplier.status != "active":
        raise HTTPException(status_code=404, detail="供应商不存在或已停用")
    product = db.get(Product, body.product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="商品不存在")
    if body.valid_until is not None and body.valid_until < date.today():
        raise HTTPException(status_code=422, detail="报价有效期不能早于今天")
    rfq = db.get(SupplierRFQ, body.rfq_id) if body.rfq_id is not None else None
    if body.rfq_id is not None and rfq is None:
        raise HTTPException(status_code=404, detail="关联 RFQ 不存在")
    if rfq is not None and rfq.supplier_id != body.supplier_id:
        raise HTTPException(status_code=422, detail="报价供应商必须与关联 RFQ 的供应商一致")
    if rfq is not None and rfq.product_id is not None and rfq.product_id != body.product_id:
        raise HTTPException(status_code=422, detail="报价 SKU 必须与关联 RFQ 的 SKU 一致")
    row = SupplierQuote(
        quote_no=quote_no, supplier_id=body.supplier_id, product_id=body.product_id, rfq_id=body.rfq_id,
        currency=body.currency, unit_cost=body.unit_cost, moq=body.moq,
        lead_time_days=body.lead_time_days, valid_until=body.valid_until, notes=body.notes,
        fiber_composition=body.fiber_composition, gsm=body.gsm, yarn_count=body.yarn_count,
        weave_finish=body.weave_finish, dimensions=body.dimensions,
        packed_length_cm=body.packed_length_cm, packed_width_cm=body.packed_width_cm,
        packed_height_cm=body.packed_height_cm, packed_weight_kg=body.packed_weight_kg,
        country_of_origin=body.country_of_origin,
        test_report_refs_json=json.dumps([item.model_dump() for item in body.test_report_refs])
    )
    db.add(row)
    db.flush()
    audit(db, None, "supplier_quote.created", None, "active", {
        "quote_id": row.id, "quote_no": row.quote_no, "supplier_id": row.supplier_id,
        "product_id": row.product_id, "currency": row.currency
    })
    db.commit()
    db.refresh(row)
    return supplier_quote_dict(db, row)


@app.get("/api/v1/supplier-quotes", dependencies=[Depends(require_admin)])
def list_supplier_quotes(product_id: int | None = None, supplier_id: int | None = None,
                         currency: str | None = None, limit: int = 200,
                         db: Session = Depends(get_db)):
    if currency is not None and currency not in ("CNY", "SAR", "AED", "USD"):
        raise HTTPException(status_code=422, detail="不支持的报价币种")
    query = select(SupplierQuote)
    if product_id is not None:
        query = query.where(SupplierQuote.product_id == product_id)
    if supplier_id is not None:
        query = query.where(SupplierQuote.supplier_id == supplier_id)
    if currency is not None:
        query = query.where(SupplierQuote.currency == currency)
    rows = db.scalars(query.order_by(SupplierQuote.created_at.desc(), SupplierQuote.id.desc())
                      .limit(max(1, min(limit, 500)))).all()
    return [supplier_quote_dict(db, row) for row in rows]


@app.get("/api/v1/supplier-quotes/compare", dependencies=[Depends(require_admin)])
def compare_supplier_quotes(product_id: int, db: Session = Depends(get_db)):
    if product_id <= 0:
        raise HTTPException(status_code=422, detail="product_id 必须大于零")
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="商品不存在")
    today = date.today()
    rows = db.scalars(select(SupplierQuote).where(
        SupplierQuote.product_id == product_id,
        SupplierQuote.status == "active",
        (SupplierQuote.valid_until.is_(None)) | (SupplierQuote.valid_until >= today)
    )).all()
    supplier_ids = sorted({row.supplier_id for row in rows})
    suppliers = {item.id: item.name for item in db.scalars(
        select(Supplier).where(Supplier.id.in_(supplier_ids))).all()} if supplier_ids else {}
    grouped: dict[str, list[SupplierQuote]] = {}
    for row in rows:
        grouped.setdefault(row.currency, []).append(row)
    comparisons = {}
    for currency, quotes in grouped.items():
        quotes.sort(key=lambda row: (row.unit_cost, row.moq, row.lead_time_days, row.id))
        comparisons[currency] = [{
            "rank": index + 1, "quote_id": row.id, "quote_no": row.quote_no,
            "rfq_id": row.rfq_id,
            "rfq_no": db.get(SupplierRFQ, row.rfq_id).rfq_no if row.rfq_id and db.get(SupplierRFQ, row.rfq_id) else None,
            "supplier_id": row.supplier_id, "supplier_name": suppliers.get(row.supplier_id),
            "unit_cost": str(row.unit_cost), "moq": row.moq,
            "lead_time_days": row.lead_time_days, "valid_until": row.valid_until,
            "fiber_composition": row.fiber_composition, "gsm": str(row.gsm) if row.gsm is not None else None,
            "yarn_count": row.yarn_count, "weave_finish": row.weave_finish, "dimensions": row.dimensions,
            "packed_length_cm": str(row.packed_length_cm) if row.packed_length_cm is not None else None,
            "packed_width_cm": str(row.packed_width_cm) if row.packed_width_cm is not None else None,
            "packed_height_cm": str(row.packed_height_cm) if row.packed_height_cm is not None else None,
            "packed_weight_kg": str(row.packed_weight_kg) if row.packed_weight_kg is not None else None,
            "country_of_origin": row.country_of_origin,
            "test_report_refs": json.loads(row.test_report_refs_json or "[]"),
            "notes": row.notes
        } for index, row in enumerate(quotes)]
    return {
        "product_id": product.id, "sku": product.sku, "product_name": product.name,
        "comparison_date": today, "quotes_by_currency": comparisons,
        "ranking_basis": "unit_cost, then MOQ, then lead_time_days; only comparable within the same currency",
        "excluded": {"expired_or_withdrawn": "not included"},
        "assumptions": [
            "Different currencies are deliberately not converted or ranked against each other.",
            "Unit prices exclude freight, duties, VAT, samples and other landed costs unless included by the supplier in its quoted unit price.",
            "This comparison is informational and does not approve a supplier or create a purchase order."
        ]
    }


@app.post("/api/v1/supplier-quotes/{quote_id}/profit-preview", dependencies=[Depends(require_admin)])
def preview_supplier_quote_profit(quote_id: int, body: SupplierQuoteProfitPreviewInput,
                                  db: Session = Depends(get_db)):
    quote = db.get(SupplierQuote, quote_id)
    if quote is None:
        raise HTTPException(status_code=404, detail="供应商报价不存在")
    if quote.status != "active":
        raise HTTPException(status_code=409, detail="已撤回报价不能用于利润测算")
    if quote.valid_until is not None and quote.valid_until < date.today():
        raise HTTPException(status_code=409, detail="报价已过期，不能用于利润测算")
    product = db.get(Product, quote.product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="报价关联商品不存在")
    market_currency = "SAR" if body.country == "sa" else "AED"
    purchase_cost = (quote.unit_cost * body.exchange_rate_to_market).quantize(Decimal("0.0001"))
    scenario = ProfitScenarioInput(
        name=f"Quote {quote.quote_no} preview", sku=product.sku, country=body.country,
        selling_price=body.selling_price, purchase_cost=purchase_cost,
        inbound_shipping_cost=body.inbound_shipping_cost, customs_cost=body.customs_cost,
        referral_fee_rate=body.referral_fee_rate, fulfilment_fee=body.fulfilment_fee,
        storage_cost=body.storage_cost, advertising_cost=body.advertising_cost,
        return_reserve=body.return_reserve, other_cost=body.other_cost, vat_rate=body.vat_rate
    )
    result = _profit_result(scenario)
    result["purchase_cost_from_quote"] = {
        "quote_no": quote.quote_no, "quote_currency": quote.currency,
        "quote_unit_cost": str(quote.unit_cost), "exchange_rate_to_market": str(body.exchange_rate_to_market),
        "market_currency": market_currency, "converted_unit_cost": str(purchase_cost),
        "fx_note": body.fx_note
    }
    result["assumptions"].append(
        "The supplied exchange rate and note are user-entered assumptions, not a live FX quote; refresh them before a purchase decision."
    )
    return {
        "quote_id": quote.id, "quote_no": quote.quote_no,
        "supplier_id": quote.supplier_id, "product_id": product.id, "sku": product.sku,
        "profit_preview": result,
        "workflow_boundary": "CALCULATION_ONLY; does not approve quote, create purchase order or place order"
    }


@app.post("/api/v1/purchase-order-lines/{line_id}/landed-profit-preview", dependencies=[Depends(require_admin)])
def preview_purchase_order_landed_profit(line_id: int, body: PurchaseOrderLandedProfitPreviewInput,
                                          db: Session = Depends(get_db)):
    line = db.get(PurchaseOrderLine, line_id)
    if line is None:
        raise HTTPException(status_code=404, detail="采购单明细不存在")
    order = db.get(PurchaseOrder, line.purchase_order_id)
    product = db.get(Product, line.product_id)
    if order is None or product is None:
        raise HTTPException(status_code=404, detail="采购单或关联商品不存在")
    if line.landed_costed_quantity <= 0:
        raise HTTPException(status_code=409, detail="该采购明细尚无已确认的到岸成本分摊，不能进行到岸利润测算")
    allocations = db.scalars(
        select(PurchaseOrderLandedCostLine).where(
            PurchaseOrderLandedCostLine.purchase_order_line_id == line_id
        ).order_by(PurchaseOrderLandedCostLine.id)
    ).all()
    allocated_quantity = sum(item.quantity for item in allocations)
    if allocated_quantity != line.landed_costed_quantity:
        raise HTTPException(status_code=409, detail={
            "code": "LANDED_COST_LEDGER_QUANTITY_MISMATCH",
            "message": "到岸成本分摊明细与采购单已计价数量不一致，需先完成对账"
        })
    landed_total = sum((item.landed_total for item in allocations), Decimal("0"))
    landed_unit_cost = (landed_total / Decimal(allocated_quantity)).quantize(Decimal("0.0001"))
    market_currency = "SAR" if body.country == "sa" else "AED"
    converted_cost = (landed_unit_cost * body.exchange_rate_to_market).quantize(Decimal("0.0001"))
    scenario = ProfitScenarioInput(
        name=f"PO {order.order_no} landed-cost preview", sku=product.sku,
        country=body.country, selling_price=body.selling_price,
        purchase_cost=converted_cost, inbound_shipping_cost=Decimal("0"),
        customs_cost=Decimal("0"), referral_fee_rate=body.referral_fee_rate,
        fulfilment_fee=body.fulfilment_fee, storage_cost=body.storage_cost,
        advertising_cost=body.advertising_cost, return_reserve=body.return_reserve,
        other_cost=body.other_cost, vat_rate=body.vat_rate
    )
    result = _profit_result(scenario)
    result["purchase_cost_from_landed_cost"] = {
        "purchase_order_id": order.id, "order_no": order.order_no,
        "purchase_order_line_id": line.id, "costed_quantity": allocated_quantity,
        "order_currency": order.currency, "landed_total": _money(landed_total),
        "landed_unit_cost": str(landed_unit_cost),
        "exchange_rate_to_market": str(body.exchange_rate_to_market),
        "market_currency": market_currency, "converted_unit_cost": str(converted_cost),
        "fx_note": body.fx_note,
        "allocation_ids": sorted({item.allocation_id for item in allocations})
    }
    result["assumptions"].append(
        "Landed unit cost comes from recorded immutable purchase-order allocations; uncosted received units are excluded."
    )
    result["assumptions"].append(
        "The supplied exchange rate and note are user-entered assumptions, not a live FX quote; refresh them before a purchase decision."
    )
    return {
        "purchase_order_id": order.id, "purchase_order_line_id": line.id,
        "sku": product.sku, "profit_preview": result,
        "workflow_boundary": "CALCULATION_ONLY; does not save a profit scenario, approve procurement, or place an order"
    }


@app.post("/api/v1/supplier-quotes/{quote_id}/purchase-order-draft", status_code=201, dependencies=[Depends(require_admin)])
def create_purchase_draft_from_supplier_quote(quote_id: int, body: SupplierQuotePurchaseDraftInput,
                                              db: Session = Depends(get_db)):
    quote = db.get(SupplierQuote, quote_id)
    if quote is None:
        raise HTTPException(status_code=404, detail="供应商报价不存在")
    if quote.status != "active":
        raise HTTPException(status_code=409, detail="已撤回报价不能生成采购草稿")
    if quote.valid_until is not None and quote.valid_until < date.today():
        raise HTTPException(status_code=409, detail="报价已过期，不能生成采购草稿")
    if body.quantity < quote.moq:
        raise HTTPException(status_code=422, detail=f"采购数量低于报价 MOQ {quote.moq}")
    order_no = body.order_no.strip()
    if db.scalar(select(PurchaseOrder.id).where(PurchaseOrder.order_no == order_no)):
        raise HTTPException(status_code=409, detail="采购单号已存在")
    supplier = db.get(Supplier, quote.supplier_id)
    product = db.get(Product, quote.product_id)
    if supplier is None or supplier.status != "active" or product is None:
        raise HTTPException(status_code=409, detail="报价关联的供应商或商品已不可用")
    total = quote.unit_cost * body.quantity
    order = PurchaseOrder(
        order_no=order_no, supplier_id=quote.supplier_id, currency=quote.currency,
        status="draft", total_amount=total,
        notes=(body.notes or f"Draft created from supplier quote {quote.quote_no}")[:1000]
    )
    db.add(order)
    db.flush()
    db.add(PurchaseOrderLine(
        purchase_order_id=order.id, product_id=quote.product_id,
        quantity=body.quantity, unit_cost=quote.unit_cost
    ))
    audit(db, None, "purchase_order.draft_from_supplier_quote", None, "draft", {
        "purchase_order_id": order.id, "order_no": order.order_no,
        "quote_id": quote.id, "quote_no": quote.quote_no,
        "supplier_id": quote.supplier_id, "product_id": quote.product_id,
        "quantity": body.quantity, "currency": quote.currency
    })
    db.commit()
    db.refresh(order)
    return purchase_order_dict(db, order)


@app.post("/api/v1/supplier-quotes/{quote_id}/withdraw", dependencies=[Depends(require_admin)])
def withdraw_supplier_quote(quote_id: int, db: Session = Depends(get_db)):
    row = db.get(SupplierQuote, quote_id)
    if row is None:
        raise HTTPException(status_code=404, detail="供应商报价不存在")
    changed = db.execute(update(SupplierQuote).where(
        SupplierQuote.id == quote_id, SupplierQuote.status == "active"
    ).values(status="withdrawn"))
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="报价已撤回，不能重复操作")
    audit(db, None, "supplier_quote.withdrawn", "active", "withdrawn", {
        "quote_id": row.id, "quote_no": row.quote_no
    })
    db.commit()
    return {"id": quote_id, "status": "withdrawn"}


@app.post("/api/v1/products", status_code=201, dependencies=[Depends(require_admin)])
def create_product(body: ProductCreate, db: Session = Depends(get_db)):
    if db.scalar(select(Product).where(Product.sku == body.sku.strip())):
        raise HTTPException(status_code=409, detail="SKU 已存在")
    if body.pbarcode and db.scalar(select(Product).where(Product.pbarcode == body.pbarcode.strip())):
        raise HTTPException(status_code=409, detail="PBarcode 已被其他 SKU 使用")
    item = Product(sku=body.sku.strip(), name=body.name.strip(), category=body.category.strip(),
                   material=body.material, size=body.size, color_or_pattern=body.color_or_pattern,
                   pbarcode=body.pbarcode.strip() if body.pbarcode else None,
                   length_cm=body.length_cm, width_cm=body.width_cm, height_cm=body.height_cm,
                   weight_kg=body.weight_kg)
    db.add(item)
    db.flush()
    audit(db, None, "product.created", None, None, {"product_id": item.id, "sku": item.sku})
    db.commit()
    db.refresh(item)
    return product_dict(item)


@app.get("/api/v1/products", dependencies=[Depends(require_admin)])
def list_products(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.scalars(select(Product).order_by(Product.id.desc()).limit(max(1, min(limit, 500)))).all()
    return [product_dict(row) for row in rows]


def product_image_asset_dict(item: ProductImageAsset):
    return {
        "id": item.id, "product_id": item.product_id, "asset_ref": item.asset_ref,
        "image_url": item.image_url, "alt_text": item.alt_text,
        "country": item.country, "role": item.role, "sort_order": item.sort_order,
        "status": item.status, "revision": item.revision,
        "created_at": item.created_at, "updated_at": item.updated_at,
        "remote_image_verified": False,
    }


@app.get("/api/v1/products/{product_id}/image-assets", dependencies=[Depends(require_admin)])
def list_product_image_assets(product_id: int, country: str | None = None,
                              db: Session = Depends(get_db)):
    if product_id < 1:
        raise HTTPException(status_code=422, detail="product_id 必须为正整数")
    if country is not None and country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    if db.get(Product, product_id) is None:
        raise HTTPException(status_code=404, detail="商品不存在")
    query = select(ProductImageAsset).where(
        ProductImageAsset.product_id == product_id,
        ProductImageAsset.status == "active",
    )
    if country:
        query = query.where(ProductImageAsset.country.in_(("all", country)))
    rows = db.scalars(query.order_by(ProductImageAsset.sort_order, ProductImageAsset.id)).all()
    return [product_image_asset_dict(row) for row in rows]


@app.put("/api/v1/products/{product_id}/image-assets", dependencies=[Depends(require_admin)])
def upsert_product_image_asset(product_id: int, body: ProductImageAssetUpsert,
                               db: Session = Depends(get_db)):
    product = db.scalar(select(Product).where(Product.id == product_id).with_for_update())
    if product is None:
        raise HTTPException(status_code=404, detail="商品不存在")
    item = db.scalar(select(ProductImageAsset).where(
        ProductImageAsset.product_id == product_id,
        ProductImageAsset.asset_ref == body.asset_ref,
    ))
    if body.role == "primary":
        # "all" assets are visible in both markets. Prevent a global primary
        # from coexisting with a market-specific primary (and vice versa).
        overlapping_countries = (
            ("all", "sa", "ae") if body.country == "all"
            else ("all", body.country)
        )
        other_primary = db.scalar(select(ProductImageAsset).where(
            ProductImageAsset.product_id == product_id,
            ProductImageAsset.country.in_(overlapping_countries),
            ProductImageAsset.role == "primary",
            ProductImageAsset.status == "active",
            ProductImageAsset.asset_ref != body.asset_ref,
        ))
        if other_primary:
            raise HTTPException(
                status_code=409,
                detail="该商品在目标市场已存在生效的主图（包含通用主图），请先更新或停用现有主图",
            )
    before = item.status if item else None
    if item is None:
        item = ProductImageAsset(
            product_id=product_id, asset_ref=body.asset_ref,
            image_url=body.image_url, alt_text=body.alt_text,
            country=body.country, role=body.role, sort_order=body.sort_order,
            status="active", revision=1,
        )
        db.add(item)
        action = "product.image_asset.created"
    else:
        item.image_url = body.image_url
        item.alt_text = body.alt_text
        item.country = body.country
        item.role = body.role
        item.sort_order = body.sort_order
        item.status = "active"
        item.revision += 1
        action = "product.image_asset.updated"
    audit(db, None, action, before, item.status, {
        "product_id": product_id, "asset_ref": body.asset_ref,
        "country": body.country, "role": body.role, "revision": item.revision,
    })
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="图片资产发生并发冲突，请重新读取后重试")
    db.refresh(item)
    return product_image_asset_dict(item)


def localized_content_dict(item: ProductLocalizedContent):
    return {
        "id": item.id, "product_id": item.product_id, "country": item.country,
        "language": item.language, "title": item.title, "description": item.description,
        "bullet_points": json.loads(item.bullet_points_json),
        "status": item.status, "revision": item.revision,
        "created_at": item.created_at, "updated_at": item.updated_at,
        "platform_submission_status": "not_submitted",
    }


@app.get("/api/v1/products/{product_id}/localized-content", dependencies=[Depends(require_admin)])
def list_product_localized_content(product_id: int, db: Session = Depends(get_db)):
    if product_id < 1:
        raise HTTPException(status_code=422, detail="product_id 必须为正整数")
    if db.get(Product, product_id) is None:
        raise HTTPException(status_code=404, detail="商品不存在")
    rows = db.scalars(select(ProductLocalizedContent).where(
        ProductLocalizedContent.product_id == product_id
    ).order_by(ProductLocalizedContent.country, ProductLocalizedContent.language)).all()
    return [localized_content_dict(row) for row in rows]


@app.put("/api/v1/products/{product_id}/localized-content", dependencies=[Depends(require_admin)])
def upsert_product_localized_content(
    product_id: int, body: ProductLocalizedContentUpsert, db: Session = Depends(get_db)
):
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="商品不存在")
    item = db.scalar(select(ProductLocalizedContent).where(
        ProductLocalizedContent.product_id == product_id,
        ProductLocalizedContent.country == body.country,
        ProductLocalizedContent.language == body.language,
    ))
    before = item.status if item else None
    if item is None:
        item = ProductLocalizedContent(
            product_id=product_id, country=body.country, language=body.language,
            title=body.title, description=body.description,
            bullet_points_json=json.dumps(body.bullet_points, ensure_ascii=False),
            status="draft", revision=1,
        )
        db.add(item)
        action = "product.localized_content.created"
    else:
        item.title = body.title
        item.description = body.description
        item.bullet_points_json = json.dumps(body.bullet_points, ensure_ascii=False)
        item.status = "draft"
        item.revision += 1
        action = "product.localized_content.updated"
    audit(db, None, action, before, item.status, {
        "product_id": product_id, "country": body.country,
        "language": body.language, "revision": item.revision,
    })
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="本地化草稿发生并发冲突，请重新读取后重试")
    db.refresh(item)
    return localized_content_dict(item)


@app.post(
    "/api/v1/products/{product_id}/localized-content/{content_id}/review",
    dependencies=[Depends(require_admin)],
)
def review_product_localized_content(
    product_id: int, content_id: int, db: Session = Depends(get_db)
):
    """Record explicit human review of one locale draft; never submits to Noon."""
    if product_id < 1 or content_id < 1:
        raise HTTPException(status_code=422, detail="商品和本地化内容 ID 必须为正整数")
    item = db.scalar(select(ProductLocalizedContent).where(
        ProductLocalizedContent.id == content_id,
        ProductLocalizedContent.product_id == product_id,
    ))
    if item is None:
        raise HTTPException(status_code=404, detail="商品本地化内容不存在")
    bullets = json.loads(item.bullet_points_json)
    if not item.title.strip() or not item.description.strip():
        raise HTTPException(status_code=422, detail="标题和描述必须完整后才能标记人工审核")
    if any(not isinstance(value, str) or not value.strip() for value in bullets):
        raise HTTPException(status_code=422, detail="商品卖点存在空内容，不能标记人工审核")
    if item.status != "reviewed":
        before = item.status
        item.status = "reviewed"
        audit(db, None, "product.localized_content.reviewed", before, item.status, {
            "product_id": product_id, "content_id": content_id,
            "country": item.country, "language": item.language,
            "revision": item.revision,
            "review_scope": "internal_human_review_only",
        })
        db.commit()
        db.refresh(item)
    return localized_content_dict(item)


@app.get("/api/v1/products/listing-readiness", dependencies=[Depends(require_admin)])
def list_product_listing_readiness(
    product_id: int | None = None, country: str = "sa",
    limit: int = 100, db: Session = Depends(get_db)
):
    """Read-only local-data completeness audit; not Noon category or listing approval."""
    if country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    if product_id is not None and product_id < 1:
        raise HTTPException(status_code=422, detail="product_id 必须为正整数")
    query = select(Product)
    if product_id is not None:
        query = query.where(Product.id == product_id)
    products = db.scalars(query.order_by(Product.id.desc()).limit(max(1, min(limit, 500)))).all()
    required_fields = (
        ("category", "类目"),
        ("material", "材质"),
        ("size", "尺寸/规格"),
        ("color_or_pattern", "颜色/花纹"),
        ("pbarcode", "商品条码"),
        ("length_cm", "长度(cm)"),
        ("width_cm", "宽度(cm)"),
        ("height_cm", "高度(cm)"),
        ("weight_kg", "重量(kg)"),
    )
    localized_rows = db.scalars(select(ProductLocalizedContent).where(
        ProductLocalizedContent.product_id.in_([product.id for product in products])
    )).all() if products else []
    image_rows = db.scalars(select(ProductImageAsset).where(
        ProductImageAsset.product_id.in_([product.id for product in products]),
        ProductImageAsset.status == "active",
    )).all() if products else []
    image_index = {}
    for asset in image_rows:
        image_index.setdefault(asset.product_id, []).append(asset)
    localized_index = {}
    for localized in localized_rows:
        localized_index.setdefault(localized.product_id, []).append({
            "country": localized.country, "language": localized.language,
            "status": localized.status, "revision": localized.revision,
        })
    items = []
    for product in products:
        missing = [
            {"field": field, "label": label}
            for field, label in required_fields
            if getattr(product, field) is None
            or (isinstance(getattr(product, field), str) and not getattr(product, field).strip())
        ]
        items.append({
            "product_id": product.id, "sku": product.sku, "name": product.name,
            "country": country, "missing_fields": missing,
            "missing_field_count": len(missing),
            "local_data_status": "incomplete" if missing else "complete",
            "next_action": "complete_product_master_data" if missing else "manual_category_and_listing_review",
            "image_assets_status": (
                "registered" if any(
                    asset.country in ("all", country)
                    for asset in image_index.get(product.id, [])
                ) else "no_registered_assets"
            ),
            "image_asset_count": sum(
                1 for asset in image_index.get(product.id, [])
                if asset.country in ("all", country)
            ),
            "image_assets_verified": False,
            "official_category_mapping_status": "manual_confirmation_required",
            "platform_compliance_status": "not_verified",
            "localized_content": localized_index.get(product.id, []),
            "localized_content_coverage": {
                "required_pairs": [
                    {"country": country, "language": "en"},
                    {"country": country, "language": "ar"},
                ],
                "present_pairs": [
                    {"country": row["country"], "language": row["language"]}
                    for row in localized_index.get(product.id, [])
                    if row["country"] == country
                ],
                "missing_languages": [
                    language for language in ("en", "ar")
                    if not any(row["country"] == country and row["language"] == language
                               for row in localized_index.get(product.id, []))
                ],
                "reviewed_languages": [
                    row["language"] for row in localized_index.get(product.id, [])
                    if row["country"] == country and row["language"] in ("en", "ar")
                    and row["status"] == "reviewed"
                ],
                "review_required_languages": [
                    language for language in ("en", "ar")
                    if any(row["country"] == country and row["language"] == language
                           for row in localized_index.get(product.id, []))
                    and not any(row["country"] == country and row["language"] == language
                                and row["status"] == "reviewed"
                                for row in localized_index.get(product.id, []))
                ],
                "internal_review_complete": (
                    all(any(row["country"] == country and row["language"] == language
                            and row["status"] == "reviewed"
                            for row in localized_index.get(product.id, []))
                        for language in ("en", "ar"))
                ),
                "platform_approval_status": "not_verified",
            },
        })
    complete = sum(1 for item in items if item["local_data_status"] == "complete")
    return {
        "country": country, "items": items,
        "summary": {
            "product_count": len(items), "complete_local_data_count": complete,
            "incomplete_local_data_count": len(items) - complete,
            "localized_content_complete_count": sum(
                1 for item in items
                if not item["localized_content_coverage"]["missing_languages"]
            ),
            "localized_content_internal_review_complete_count": sum(
                1 for item in items
                if item["localized_content_coverage"]["internal_review_complete"]
            ),
            "localized_content_pending_review_count": sum(
                1 for item in items
                if item["localized_content_coverage"]["review_required_languages"]
            ),
        },
        "scope": "local_product_master_completeness_only",
        "limitations": [
            "该结果不是 Noon 官方类目、属性或商品合规审核结论。",
            "图片资产登记只保存 HTTPS URL 和人工填写的替代文本；系统不下载图片、不检查实际图片内容、尺寸、清晰度或 Noon 图片政策。",
            "官方类目映射、市场禁限售规则、图片质量及平台必填属性仍需人工或官方接口确认。",
        ],
        "source_is_read_only": True,
    }


@app.get("/api/v1/inventory", dependencies=[Depends(require_admin)])
def list_inventory(db: Session = Depends(get_db)):
    products = db.scalars(select(Product).order_by(Product.id)).all()
    result = []
    for product in products:
        quantity = db.scalar(select(func.coalesce(func.sum(InventoryMovement.quantity_delta), 0))
                              .where(InventoryMovement.product_id == product.id))
        result.append({"product_id": product.id, "sku": product.sku, "name": product.name,
                       "on_hand": int(quantity or 0)})
    return result


@app.post("/api/v1/inventory/adjustments", status_code=201, dependencies=[Depends(require_admin)])
def create_inventory_adjustment(body: InventoryAdjustmentCreate, db: Session = Depends(get_db)):
    if db.scalar(select(InventoryAdjustment).where(InventoryAdjustment.adjustment_no == body.adjustment_no.strip())):
        raise HTTPException(status_code=409, detail="库存调整单号已存在")
    product = db.get(Product, body.product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="商品不存在")
    item = InventoryAdjustment(adjustment_no=body.adjustment_no.strip(), product_id=body.product_id,
                               quantity_delta=body.quantity_delta, reason=body.reason.strip())
    db.add(item)
    db.flush()
    audit(db, None, "inventory_adjustment.created", None, "draft", {
        "adjustment_id": item.id, "adjustment_no": item.adjustment_no, "product_id": item.product_id,
        "quantity_delta": item.quantity_delta, "reason": item.reason
    })
    db.commit()
    db.refresh(item)
    return {"id": item.id, "adjustment_no": item.adjustment_no, "product_id": item.product_id,
            "sku": product.sku, "quantity_delta": item.quantity_delta, "reason": item.reason,
            "status": item.status, "created_at": item.created_at, "approved_at": item.approved_at}


@app.get("/api/v1/inventory/adjustments", dependencies=[Depends(require_admin)])
def list_inventory_adjustments(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.scalars(select(InventoryAdjustment).order_by(InventoryAdjustment.id.desc())
                      .limit(max(1, min(limit, 500)))).all()
    return [{"id": row.id, "adjustment_no": row.adjustment_no, "product_id": row.product_id,
             "quantity_delta": row.quantity_delta, "reason": row.reason, "status": row.status,
             "created_at": row.created_at, "approved_at": row.approved_at} for row in rows]


@app.get("/api/v1/inventory/movements", dependencies=[Depends(require_admin)])
def list_inventory_movements(limit: int = 100, product_id: int | None = None,
                            before_id: int | None = None, db: Session = Depends(get_db)):
    limit = max(1, min(limit, 500))
    query = select(InventoryMovement)
    if product_id is not None:
        if product_id < 1:
            raise HTTPException(status_code=422, detail="product_id 必须为正整数")
        query = query.where(InventoryMovement.product_id == product_id)
    if before_id is not None:
        if before_id < 1:
            raise HTTPException(status_code=422, detail="before_id 必须为正整数")
        query = query.where(InventoryMovement.id < before_id)
    rows = db.scalars(query.order_by(InventoryMovement.id.desc()).limit(limit + 1)).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = [{"id": row.id, "product_id": row.product_id, "quantity_delta": row.quantity_delta,
              "movement_type": row.movement_type, "reference_type": row.reference_type,
              "reference_id": row.reference_id, "note": row.note, "created_at": row.created_at}
             for row in rows]
    return {"items": items, "next_before_id": rows[-1].id if has_more and rows else None}


@app.post("/api/v1/inventory/adjustments/{adjustment_id}/cancel", dependencies=[Depends(require_admin)])
def cancel_inventory_adjustment(adjustment_id: int, db: Session = Depends(get_db)):
    item = db.get(InventoryAdjustment, adjustment_id)
    if item is None:
        raise HTTPException(status_code=404, detail="库存调整单不存在")
    changed = db.execute(update(InventoryAdjustment).where(
        InventoryAdjustment.id == adjustment_id, InventoryAdjustment.status == "draft"
    ).values(status="cancelled"))
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="仅草稿状态的库存调整单可以撤销")
    audit(db, None, "inventory_adjustment.cancelled", "draft", "cancelled", {
        "adjustment_id": item.id, "adjustment_no": item.adjustment_no
    })
    db.commit()
    db.refresh(item)
    return {"id": item.id, "adjustment_no": item.adjustment_no, "status": item.status}


@app.post("/api/v1/inventory/adjustments/{adjustment_id}/approve", dependencies=[Depends(require_admin)])
def approve_inventory_adjustment(adjustment_id: int, db: Session = Depends(get_db)):
    item = db.get(InventoryAdjustment, adjustment_id)
    if item is None:
        raise HTTPException(status_code=404, detail="库存调整单不存在")
    if item.status != "draft":
        raise HTTPException(status_code=409, detail="库存调整单已处理，不能重复审批")
    # Share the product-row lock with FBN handover so a manual stock decrease
    # cannot race an outbound FBN movement and drive local stock below zero.
    product = db.scalar(select(Product).where(Product.id == item.product_id).with_for_update())
    if product is None:
        raise HTTPException(status_code=404, detail="库存调整对应商品不存在")
    on_hand = int(db.scalar(select(func.coalesce(func.sum(InventoryMovement.quantity_delta), 0))
                            .where(InventoryMovement.product_id == item.product_id)) or 0)
    if on_hand + item.quantity_delta < 0:
        raise HTTPException(status_code=409, detail="调整后库存不能为负数")
    changed = db.execute(update(InventoryAdjustment).where(
        InventoryAdjustment.id == adjustment_id, InventoryAdjustment.status == "draft"
    ).values(status="approved", approved_at=datetime.now(timezone.utc)))
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="库存调整单状态已变化，请刷新后重试")
    db.add(InventoryMovement(product_id=item.product_id, quantity_delta=item.quantity_delta,
                             movement_type="manual_adjustment", reference_type="inventory_adjustment",
                             reference_id=item.id, idempotency_key=f"inventory-adjustment:{item.id}",
                             note=item.reason))
    audit(db, None, "inventory_adjustment.approved", "draft", "approved", {
        "adjustment_id": item.id, "product_id": item.product_id, "quantity_delta": item.quantity_delta
    })
    db.commit()
    db.refresh(item)
    return {"id": item.id, "adjustment_no": item.adjustment_no, "product_id": item.product_id,
            "quantity_delta": item.quantity_delta, "reason": item.reason, "status": item.status,
            "approved_at": item.approved_at}


@app.post("/api/v1/purchase-orders", status_code=201, dependencies=[Depends(require_admin)])
def create_purchase_order(body: PurchaseOrderCreate, db: Session = Depends(get_db)):
    if db.scalar(select(PurchaseOrder).where(PurchaseOrder.order_no == body.order_no.strip())):
        raise HTTPException(status_code=409, detail="采购单号已存在")
    if db.get(Supplier, body.supplier_id) is None:
        raise HTTPException(status_code=404, detail="供应商不存在")
    product_ids = [line.product_id for line in body.lines]
    if len(set(product_ids)) != len(product_ids):
        raise HTTPException(status_code=422, detail="同一采购单不能重复出现同一 SKU，请先合并数量")
    existing_ids = set(db.scalars(select(Product.id).where(Product.id.in_(set(product_ids)))).all())
    if existing_ids != set(product_ids):
        raise HTTPException(status_code=422, detail="采购单包含不存在的商品")
    total = sum((line.unit_cost * line.quantity for line in body.lines), Decimal("0"))
    order = PurchaseOrder(order_no=body.order_no.strip(), supplier_id=body.supplier_id,
                          currency=body.currency, total_amount=total, notes=body.notes)
    db.add(order)
    db.flush()
    for line in body.lines:
        db.add(PurchaseOrderLine(purchase_order_id=order.id, product_id=line.product_id,
                                 quantity=line.quantity, unit_cost=line.unit_cost))
    audit(db, None, "purchase_order.created", None, "draft",
          {"purchase_order_id": order.id, "order_no": order.order_no, "line_count": len(body.lines)})
    db.commit()
    db.refresh(order)
    return purchase_order_dict(db, order)


@app.get("/api/v1/purchase-orders", dependencies=[Depends(require_admin)])
def list_purchase_orders(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.scalars(select(PurchaseOrder).order_by(PurchaseOrder.id.desc())
                      .limit(max(1, min(limit, 500)))).all()
    return [purchase_order_dict(db, row) for row in rows]


@app.post("/api/v1/purchase-orders/{order_id}/cancel", dependencies=[Depends(require_admin)])
def cancel_purchase_order(order_id: int, db: Session = Depends(get_db)):
    order = db.get(PurchaseOrder, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="采购单不存在")
    changed = db.execute(update(PurchaseOrder).where(
        PurchaseOrder.id == order_id, PurchaseOrder.status == "draft"
    ).values(status="cancelled"))
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="只有草稿采购单可以撤销；已审批或已收货采购单不可撤销")
    audit(db, None, "purchase_order.cancelled", "draft", "cancelled",
          {"purchase_order_id": order_id, "order_no": order.order_no})
    db.commit()
    db.refresh(order)
    return purchase_order_dict(db, order)


@app.post("/api/v1/purchase-orders/{order_id}/approve", dependencies=[Depends(require_admin)])
def approve_purchase_order(order_id: int, db: Session = Depends(get_db)):
    order = db.get(PurchaseOrder, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="采购单不存在")
    supplier = db.get(Supplier, order.supplier_id)
    if supplier is None or supplier.qualification_status != "approved":
        raise HTTPException(status_code=409, detail="供应商尚未完成资质、正式报价、样品和商品规格审核，不能审批采购单")
    changed = db.execute(update(PurchaseOrder).where(
        PurchaseOrder.id == order_id, PurchaseOrder.status == "draft"
    ).values(status="approved"))
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="采购单当前状态不允许审批")
    audit(db, None, "purchase_order.approved", "draft", "approved",
          {"purchase_order_id": order_id})
    db.commit()
    db.refresh(order)
    return purchase_order_dict(db, order)


@app.post("/api/v1/purchase-orders/{order_id}/receive", dependencies=[Depends(require_admin)])
def receive_purchase_order(order_id: int, body: PurchaseReceipt,
                           idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
                           db: Session = Depends(get_db)):
    if not idempotency_key or len(idempotency_key) > 128 or not idempotency_key.strip():
        raise HTTPException(status_code=422, detail="收货必须提供有效 Idempotency-Key")
    duplicate = db.scalar(select(InventoryMovement).where(
        InventoryMovement.idempotency_key == idempotency_key))
    if duplicate:
        order = db.get(PurchaseOrder, order_id)
        if order is None or duplicate.reference_id != order_id:
            raise HTTPException(status_code=409, detail="幂等键已用于其他收货")
        return purchase_order_dict(db, order)
    order = db.get(PurchaseOrder, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="采购单不存在")
    if order.status not in ("approved", "partially_received"):
        raise HTTPException(status_code=409, detail="采购单必须先审批才能收货")
    previous_status = order.status
    lines = {line.id: line for line in db.scalars(select(PurchaseOrderLine).where(
        PurchaseOrderLine.purchase_order_id == order_id)).all()}
    requested = {}
    for receipt in body.lines:
        if receipt.purchase_order_line_id not in lines:
            raise HTTPException(status_code=422, detail="收货明细不属于当前采购单")
        if receipt.purchase_order_line_id in requested:
            raise HTTPException(status_code=422, detail="同一收货单不能重复提交同一采购明细")
        requested[receipt.purchase_order_line_id] = receipt.quantity
    for index, (line_id, quantity) in enumerate(requested.items()):
        line = lines[line_id]
        changed = db.execute(update(PurchaseOrderLine).where(
            PurchaseOrderLine.id == line_id,
            PurchaseOrderLine.purchase_order_id == order_id,
            PurchaseOrderLine.received_quantity + quantity <= PurchaseOrderLine.quantity
        ).values(received_quantity=PurchaseOrderLine.received_quantity + quantity))
        if changed.rowcount != 1:
            db.rollback()
            raise HTTPException(status_code=409, detail="收货数量超过采购数量或采购明细已被并发更新")
        db.add(InventoryMovement(
            product_id=line.product_id, quantity_delta=quantity, movement_type="purchase_receipt",
            reference_type="purchase_order", reference_id=order_id,
            idempotency_key=idempotency_key if index == 0 else f"{idempotency_key}:{line_id}",
            note=body.note
        ))
    db.flush()
    refreshed_lines = db.scalars(select(PurchaseOrderLine).where(
        PurchaseOrderLine.purchase_order_id == order_id)).all()
    complete = all(line.received_quantity == line.quantity for line in refreshed_lines)
    order.status = "received" if complete else "partially_received"
    audit(db, None, "purchase_order.received", previous_status, order.status,
          {"purchase_order_id": order_id, "received_lines": len(requested)})
    db.commit()
    db.refresh(order)
    return purchase_order_dict(db, order)


# Noon service-account credentials are encrypted at rest and never returned by API.
class NoonWarehouseQuery(BaseModel):
    fulfillment_system_code: str | None = Field(default=None, max_length=128)
    next_token: str | None = Field(default=None, max_length=4096)


@app.get("/api/v1/noon/credentials", dependencies=[Depends(require_admin)])
def noon_credentials_status():
    return credential_status()


@app.put("/api/v1/noon/credentials", dependencies=[Depends(require_admin)])
def put_noon_credentials(body: dict[str, Any], db: Session = Depends(get_db)):
    try:
        saved = save_credentials(body)
        audit(db, None, "noon.credentials.updated", None, None, {
            "key_id_hint": saved.get("key_id_hint"), "project_code": saved.get("project_code")
        })
        db.commit()
        return saved
    except NoonApiError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail={"code": exc.code, "message": exc.message}) from None


@app.post("/api/v1/noon/test-connection", dependencies=[Depends(require_admin)])
def noon_test_connection():
    try:
        return test_connection()
    except NoonApiError as exc:
        status = 503 if exc.code in ("NOT_CONFIGURED", "UPSTREAM_UNAVAILABLE") else 502
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message}) from None


@app.post("/api/v1/noon/warehouses/list", dependencies=[Depends(require_admin)])
def noon_list_warehouses(body: NoonWarehouseQuery):
    try:
        return list_warehouses(body.fulfillment_system_code, body.next_token)
    except NoonApiError as exc:
        status = 503 if exc.code in ("NOT_CONFIGURED", "UPSTREAM_UNAVAILABLE") else 502
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message}) from None



class NoonPricingItem(BaseModel):
    partner_sku: str = Field(min_length=1, max_length=128)
    country_code: str = Field(pattern=r"^(ae|sa|eg)$")


class NoonPricingQuery(BaseModel):
    items: list[NoonPricingItem] = Field(min_length=1, max_length=100)


@app.post("/api/v1/noon/pricing/get", dependencies=[Depends(require_admin)])
def noon_get_pricing(body: NoonPricingQuery):
    try:
        return batch_get_pricing([item.model_dump() for item in body.items])
    except NoonApiError as exc:
        status = 503 if exc.code in ("NOT_CONFIGURED", "UPSTREAM_UNAVAILABLE") else 502
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message}) from None


class NoonOfferQuery(BaseModel):
    partner_sku: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")


@app.post("/api/v1/noon/offers/get", dependencies=[Depends(require_admin)])
def noon_get_product_offers(body: NoonOfferQuery):
    try:
        return get_product_offers(body.partner_sku)
    except NoonApiError as exc:
        status = 503 if exc.code in ("NOT_CONFIGURED", "UPSTREAM_UNAVAILABLE") else 502
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message}) from None


class ProductDimensionsUpdate(BaseModel):
    pbarcode: str | None = Field(default=None, min_length=4, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    length_cm: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    width_cm: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    height_cm: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    weight_kg: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=3)


@app.put("/api/v1/products/{product_id}/dimensions", dependencies=[Depends(require_admin)])
def update_product_dimensions(product_id: int, body: ProductDimensionsUpdate, db: Session = Depends(get_db)):
    item = db.get(Product, product_id)
    if item is None:
        raise HTTPException(status_code=404, detail="商品 SKU 不存在")
    values = body.model_dump(exclude_unset=True)
    if not values:
        raise HTTPException(status_code=422, detail="至少提供一个尺寸、重量或 PBarcode 字段")
    if "pbarcode" in values and values["pbarcode"]:
        values["pbarcode"] = values["pbarcode"].strip()
        duplicate = db.scalar(select(Product).where(Product.pbarcode == values["pbarcode"], Product.id != product_id))
        if duplicate:
            raise HTTPException(status_code=409, detail="PBarcode 已被其他 SKU 使用")
    for field_name, value in values.items():
        setattr(item, field_name, value)
    audit(db, None, "product.fbn_dimensions_updated", None, None, {
        "product_id": item.id, "sku": item.sku, "updated_fields": sorted(values.keys())
    })
    db.commit()
    db.refresh(item)
    return product_dict(item)


class FbnAsnReadinessItem(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=100000)


class FbnAsnReadinessRequest(BaseModel):
    items: list[FbnAsnReadinessItem] = Field(min_length=1, max_length=100)


@app.post("/api/v1/fbn/asn-readiness", dependencies=[Depends(require_admin)])
def check_fbn_asn_readiness(body: FbnAsnReadinessRequest, db: Session = Depends(get_db)):
    results = []
    for requested in body.items:
        product = db.get(Product, requested.product_id)
        if product is None:
            results.append({
                "product_id": requested.product_id, "quantity": requested.quantity,
                "ready": False, "errors": ["商品 SKU 不存在"], "warnings": []
            })
            continue
        on_hand = int(db.scalar(select(func.coalesce(func.sum(InventoryMovement.quantity_delta), 0))
                                .where(InventoryMovement.product_id == product.id)) or 0)
        reserved = int(db.scalar(select(func.coalesce(func.sum(FbnInboundPlanLine.quantity), 0))
            .join(FbnInboundPlan, FbnInboundPlan.id == FbnInboundPlanLine.plan_id)
            .where(FbnInboundPlanLine.product_id == product.id,
                   FbnInboundPlan.status.in_(("ready_for_seller_lab", "seller_lab_created")))) or 0)
        available = on_hand - reserved
        errors, warnings = [], []
        if not product.pbarcode:
            errors.append("缺少 PBarcode")
        if any(value is None or value <= 0 for value in (
            product.length_cm, product.width_cm, product.height_cm, product.weight_kg
        )):
            errors.append("缺少有效的长宽高或重量")
        if available < requested.quantity:
            warnings.append(
                f"新计划可用库存 {available}（账面库存 {on_hand}，已被其他 FBN 计划预留 {reserved}），"
                f"低于计划入仓数量 {requested.quantity}"
            )
        results.append({
            "product_id": product.id, "partner_sku": product.sku, "name": product.name,
            "quantity": requested.quantity, "local_on_hand": on_hand,
            "reserved_by_active_plans": reserved, "available_for_new_plan": available,
            "pbarcode": product.pbarcode,
            "dimensions_cm": {
                "length": str(product.length_cm) if product.length_cm is not None else None,
                "width": str(product.width_cm) if product.width_cm is not None else None,
                "height": str(product.height_cm) if product.height_cm is not None else None,
            },
            "weight_kg": str(product.weight_kg) if product.weight_kg is not None else None,
            "ready": not errors and not warnings, "errors": errors, "warnings": warnings
        })
    return {
        "workflow": "FBN_ASN_PREPARATION_ONLY",
        "creates_or_submits_asn": False,
        "items": results,
        "ready": all(item["ready"] for item in results)
    }


# Noon Content API: create new catalog products and monitor their review lifecycle.
class NoonCategoryAttributesQuery(BaseModel):
    category_code: str = Field(min_length=3, max_length=180, pattern=r"^[a-z0-9_-]+-[a-z0-9_-]+-[a-z0-9_-]+$")


class NoonContentStatusQuery(BaseModel):
    sku_parent: str = Field(min_length=1, max_length=128)


NOON_PRODUCT_IMAGE_DIR = Path("/var/lib/noon-ops/product-images")
NOON_PRODUCT_IMAGE_PUBLIC_BASE = "https://noon.numbot.cn/product-images/"
NOON_PRODUCT_IMAGE_MAX_BYTES = 8 * 1024 * 1024


@app.post("/api/v1/noon/product-images", status_code=201, dependencies=[Depends(require_admin)])
async def upload_noon_product_image(file: UploadFile = File(...), db: Session = Depends(get_db)):
    content = await file.read(NOON_PRODUCT_IMAGE_MAX_BYTES + 1)
    await file.close()
    if not content or len(content) > NOON_PRODUCT_IMAGE_MAX_BYTES:
        raise HTTPException(status_code=413, detail="图片不能为空，且不能超过 8 MB")
    if content.startswith(b"\xff\xd8\xff"):
        extension, mime = ".jpg", "image/jpeg"
    elif content.startswith(b"\x89PNG\r\n\x1a\n"):
        extension, mime = ".png", "image/png"
    elif len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        extension, mime = ".webp", "image/webp"
    else:
        raise HTTPException(status_code=415, detail="只接受真实 JPEG、PNG 或 WebP 图片，不接受 SVG 或伪装文件")
    NOON_PRODUCT_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(NOON_PRODUCT_IMAGE_DIR, 0o755)
    filename = uuid.uuid4().hex + extension
    destination = NOON_PRODUCT_IMAGE_DIR / filename
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        try:
            destination.unlink()
        except FileNotFoundError:
            pass
        raise
    public_url = NOON_PRODUCT_IMAGE_PUBLIC_BASE + filename
    audit(db, None, "noon.product_image.uploaded", None, None, {
        "filename": filename, "bytes": len(content), "mime": mime
    })
    db.commit()
    return {"url": public_url, "filename": filename, "bytes": len(content), "mime": mime}


@app.post("/api/v1/noon/content/categories/list", dependencies=[Depends(require_admin)])
def noon_content_categories():
    try:
        return list_content_categories()
    except NoonApiError as exc:
        status = 503 if exc.code in ("NOT_CONFIGURED", "UPSTREAM_UNAVAILABLE") else 502
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message}) from None


@app.post("/api/v1/noon/content/category-attributes", dependencies=[Depends(require_admin)])
def noon_content_category_attributes(body: NoonCategoryAttributesQuery):
    try:
        return list_content_category_attributes(body.category_code)
    except NoonApiError as exc:
        status = 503 if exc.code in ("NOT_CONFIGURED", "UPSTREAM_UNAVAILABLE") else 502
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message}) from None


@app.post("/api/v1/noon/content/products/upsert", dependencies=[Depends(require_admin)])
def noon_content_product_upsert(body: dict[str, Any], db: Session = Depends(get_db)):
    sku_values = sorted({
        str(item.get("partner_sku")).strip()
        for item in body.get("skus", []) if isinstance(item, dict) and item.get("partner_sku")
    } if isinstance(body, dict) else set())
    if not sku_values:
        raise HTTPException(status_code=422, detail={
            "code": "INVALID_PRODUCT", "message": "商品必须包含有效 Partner SKU"
        })

    # Keep the legacy audit guard for products submitted before durable claims existed.
    previous_submissions = db.scalars(select(AuditEvent).where(
        AuditEvent.action == "noon.content_product.submitted"
    )).all()
    for previous in previous_submissions:
        previous_skus = set(json.loads(previous.detail_json).get("partner_skus", []))
        if set(sku_values) & previous_skus:
            raise HTTPException(status_code=409, detail={
                "code": "PARTNER_SKU_ALREADY_SUBMITTED",
                "message": "该 Partner SKU 已提交过；为避免重复创建，已阻止再次提交。"
            })

    payload_sha256 = hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    claims = [NoonContentSubmissionClaim(
        partner_sku=sku, payload_sha256=payload_sha256, status="pending"
    ) for sku in sku_values]
    try:
        db.add_all(claims)
        # Persist the reservation BEFORE calling Noon. If the process or network
        # fails after Noon accepted the request, a retry must not create it again.
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail={
            "code": "PARTNER_SKU_SUBMISSION_IN_PROGRESS_OR_UNKNOWN",
            "message": "该 Partner SKU 已有提交预占或历史提交记录。请先查询 Noon 商品状态并完成对账，不要直接重试创建。"
        }) from None

    try:
        result = upsert_content_product(body)
        status_info = result.get("status") or {}
        for claim in claims:
            claim.status = "submitted"
            claim.sku_parent = result.get("sku_parent")
            claim.last_error = None
        audit(db, None, "noon.content_product.submitted", None, None, {
            "sku_parent": result.get("sku_parent"),
            "partner_skus": sku_values,
            "category": body.get("category"),
            "status_id": status_info.get("status_id"),
            "status_code": status_info.get("status_code"),
            "payload_sha256": payload_sha256,
        })
        db.commit()
        return {
            "sku_parent": result.get("sku_parent"),
            "variants": result.get("variants", []),
            "status": status_info,
            "accepted": status_info.get("status_id") == 0,
            "stored_with_content_issues": status_info.get("status_id") == 3,
        }
    except NoonApiError as exc:
        # Local validation/configuration failures are known not to have created
        # a Noon product, so release only those claims for a corrected retry.
        # Transport/upstream failures remain pending: their outcome is unknown.
        if (exc.code.startswith("INVALID_") or exc.code in (
            "NOT_CONFIGURED", "CONTENT_SUBMISSION_REJECTED", "PRE_SUBMISSION_CHECK_FAILED"
        )):
            # These failures are definitive: local preflight/configuration failed,
            # or Noon explicitly rejected the create. The SKU can be corrected.
            for claim in claims:
                db.delete(claim)
        else:
            # Any transport/upstream failure may have happened after Noon created
            # the product. Keep the unique claim and require reconciliation.
            for claim in claims:
                claim.status = "unknown"
                claim.last_error = exc.message[:500]
        db.commit()
        status = 422 if exc.code.startswith("INVALID_") else (503 if exc.code in ("NOT_CONFIGURED", "UPSTREAM_UNAVAILABLE", "PRE_SUBMISSION_CHECK_FAILED") else 502)
        raise HTTPException(status_code=status, detail={
            "code": exc.code,
            "message": exc.message,
            "submission_state": "rejected" if exc.code.startswith("INVALID_") or exc.code in ("NOT_CONFIGURED", "CONTENT_SUBMISSION_REJECTED", "PRE_SUBMISSION_CHECK_FAILED") else "unknown",
            "retry_safe": exc.code.startswith("INVALID_") or exc.code in ("NOT_CONFIGURED", "CONTENT_SUBMISSION_REJECTED", "PRE_SUBMISSION_CHECK_FAILED"),
        }) from None


@app.get("/api/v1/noon/content/products/submission-claims", dependencies=[Depends(require_admin)])
def noon_content_submission_claims(db: Session = Depends(get_db)):
    claims = db.scalars(select(NoonContentSubmissionClaim).order_by(
        NoonContentSubmissionClaim.updated_at.desc()
    )).all()
    return {"claims": [{
        "partner_sku": item.partner_sku,
        "status": item.status,
        "sku_parent": item.sku_parent,
        "payload_sha256": item.payload_sha256,
        "last_error": item.last_error,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    } for item in claims]}


@app.post("/api/v1/noon/content/products/status", dependencies=[Depends(require_admin)])
def noon_content_product_status(body: NoonContentStatusQuery):
    try:
        return get_content_product(body.sku_parent)
    except NoonApiError as exc:
        status = 422 if exc.code.startswith("INVALID_") else (503 if exc.code in ("NOT_CONFIGURED", "UPSTREAM_UNAVAILABLE") else 502)
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message}) from None


# Profitability workbench: estimates are scenario models, not tax filings or Noon fee quotes.
class PurchaseOrderLandedCostLineInput(BaseModel):
    purchase_order_line_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=1000000)
    unit_weight_kg: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=4)

class PurchaseOrderLandedCostCreate(BaseModel):
    allocation_ref: str = Field(min_length=3, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    allocation_basis: str = Field(default="value", pattern=r"^(value|quantity|weight)$")
    shipping_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=2)
    customs_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=2)
    handling_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=2)
    lines: list[PurchaseOrderLandedCostLineInput] = Field(min_length=1, max_length=100)

class LandedCostLineInput(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    quantity: int = Field(gt=0, le=1000000)
    purchase_unit_cost: Decimal = Field(ge=0, max_digits=14, decimal_places=4)
    unit_weight_kg: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=4)


class LandedCostAllocationInput(BaseModel):
    currency: str = Field(default="SAR", pattern=r"^(SAR|AED|CNY)$")
    allocation_basis: str = Field(default="value", pattern=r"^(value|quantity|weight)$")
    shipping_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=2)
    customs_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=2)
    handling_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=2)
    lines: list[LandedCostLineInput] = Field(min_length=1, max_length=100)


def _allocate_cost_cents(total: Decimal, weights: list[Decimal], skus: list[str]) -> list[int]:
    """Allocate an amount in cents by largest remainder; allocated cents always sum exactly."""
    cents = int(total * 100)
    denominator = sum(weights, Decimal("0"))
    if denominator <= 0:
        raise HTTPException(status_code=422, detail="所选分摊依据的合计必须大于零")
    exact = [Decimal(cents) * weight / denominator for weight in weights]
    allocated = [int(value) for value in exact]
    remainder = cents - sum(allocated)
    order = sorted(range(len(weights)), key=lambda index: (-(exact[index] - allocated[index]), skus[index]))
    for index in order[:remainder]:
        allocated[index] += 1
    return allocated


@app.post("/api/v1/procurement/landed-cost/allocate", dependencies=[Depends(require_admin)])
def allocate_landed_cost(body: LandedCostAllocationInput):
    skus = [line.sku for line in body.lines]
    if len({sku.casefold() for sku in skus}) != len(skus):
        raise HTTPException(status_code=422, detail="SKU 不允许重复")
    if body.allocation_basis == "value":
        weights = [line.purchase_unit_cost * line.quantity for line in body.lines]
    elif body.allocation_basis == "quantity":
        weights = [Decimal(line.quantity) for line in body.lines]
    else:
        if any(line.unit_weight_kg is None for line in body.lines):
            raise HTTPException(status_code=422, detail="按重量分摊时每个 SKU 都必须提供 unit_weight_kg")
        weights = [line.unit_weight_kg * line.quantity for line in body.lines]
    if sum(weights, Decimal("0")) <= 0:
        raise HTTPException(status_code=422, detail="所选分摊依据的合计必须大于零")
    components = {
        "shipping": body.shipping_cost,
        "customs": body.customs_cost,
        "handling": body.handling_cost
    }
    allocated = {
        name: _allocate_cost_cents(amount, weights, skus) if amount > 0 else [0] * len(body.lines)
        for name, amount in components.items()
    }
    results = []
    for index, line in enumerate(body.lines):
        shipping = allocated["shipping"][index]
        customs = allocated["customs"][index]
        handling = allocated["handling"][index]
        shared = shipping + customs + handling
        purchase_total = line.purchase_unit_cost * line.quantity
        landed_total = purchase_total + Decimal(shared) / 100
        results.append({
            "sku": line.sku, "quantity": line.quantity,
            "purchase_unit_cost": str(line.purchase_unit_cost),
            "purchase_total": _money(purchase_total),
            "allocated_shipping": _money(Decimal(shipping) / 100),
            "allocated_customs": _money(Decimal(customs) / 100),
            "allocated_handling": _money(Decimal(handling) / 100),
            "allocated_shared_cost": _money(Decimal(shared) / 100),
            "landed_total": _money(landed_total),
            "landed_unit_cost": str((landed_total / line.quantity).quantize(Decimal("0.0001")))
        })
    return {
        "currency": body.currency, "allocation_basis": body.allocation_basis,
        "totals": {
            "purchase": _money(sum((line.purchase_unit_cost * line.quantity for line in body.lines), Decimal("0"))),
            "shipping": _money(body.shipping_cost), "customs": _money(body.customs_cost),
            "handling": _money(body.handling_cost),
            "shared_cost": _money(sum(components.values(), Decimal("0"))),
            "landed": _money(sum((line.purchase_unit_cost * line.quantity for line in body.lines), Decimal("0")) + sum(components.values(), Decimal("0")))
        },
        "lines": results,
        "assumptions": [
            "Shared costs are allocated independently by the selected basis using largest-remainder cent rounding.",
            "Import VAT, recoverable tax, insurance and other costs must be entered in the appropriate cost field or modeled separately.",
            "This calculation does not post inventory, create a purchase receipt or write to Noon."
        ]
    }


def _purchase_order_landed_cost_dict(db: Session, allocation: PurchaseOrderLandedCostAllocation) -> dict[str, Any]:
    rows = db.scalars(select(PurchaseOrderLandedCostLine).where(PurchaseOrderLandedCostLine.allocation_id == allocation.id).order_by(PurchaseOrderLandedCostLine.purchase_order_line_id)).all()
    lines = []
    for row in rows:
        product = db.get(Product, row.product_id)
        lines.append({"purchase_order_line_id": row.purchase_order_line_id, "product_id": row.product_id,
            "sku": product.sku if product else None, "quantity": row.quantity,
            "purchase_unit_cost": str(row.purchase_unit_cost),
            "allocated_shipping": _money(row.allocated_shipping),
            "allocated_customs": _money(row.allocated_customs),
            "allocated_handling": _money(row.allocated_handling),
            "landed_total": _money(row.landed_total), "landed_unit_cost": str(row.landed_unit_cost)})
    return {"id": allocation.id, "purchase_order_id": allocation.purchase_order_id,
        "allocation_ref": allocation.allocation_ref, "currency": allocation.currency,
        "allocation_basis": allocation.allocation_basis,
        "shipping_cost": _money(allocation.shipping_cost), "customs_cost": _money(allocation.customs_cost),
        "handling_cost": _money(allocation.handling_cost),
        "shared_cost": _money(allocation.shipping_cost + allocation.customs_cost + allocation.handling_cost),
        "created_at": allocation.created_at, "lines": lines}


@app.post("/api/v1/purchase-orders/{order_id}/landed-cost-allocations", status_code=201, dependencies=[Depends(require_admin)])
def create_purchase_order_landed_cost_allocation(order_id: int, body: PurchaseOrderLandedCostCreate,
                                                 response: Response, db: Session = Depends(get_db)):
    order = db.get(PurchaseOrder, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="采购单不存在")
    canonical_payload = json.dumps({"allocation_basis": body.allocation_basis,
        "shipping_cost": str(body.shipping_cost), "customs_cost": str(body.customs_cost),
        "handling_cost": str(body.handling_cost), "lines": sorted([{
            "purchase_order_line_id": line.purchase_order_line_id, "quantity": line.quantity,
            "unit_weight_kg": str(line.unit_weight_kg) if line.unit_weight_kg is not None else None
        } for line in body.lines], key=lambda item: item["purchase_order_line_id"])},
        sort_keys=True, separators=(",", ":"))
    existing = db.scalar(select(PurchaseOrderLandedCostAllocation).where(
        PurchaseOrderLandedCostAllocation.purchase_order_id == order_id,
        PurchaseOrderLandedCostAllocation.allocation_ref == body.allocation_ref))
    if existing is not None:
        if existing.payload_json != canonical_payload:
            raise HTTPException(status_code=409, detail={"code": "PO_LANDED_COST_ALLOCATION_CONFLICT",
                "message": "分摊编号已用于不同费用或收货明细；原始分摊不可覆盖"})
        response.status_code = 200
        result = _purchase_order_landed_cost_dict(db, existing)
        result["already_recorded"] = True
        return result
    if order.status not in ("partially_received", "received"):
        raise HTTPException(status_code=409, detail="采购单必须存在已收货数量后才能分摊到岸费用")
    submitted_ids = [line.purchase_order_line_id for line in body.lines]
    if len(set(submitted_ids)) != len(submitted_ids):
        raise HTTPException(status_code=422, detail="同一费用分摊中采购明细不允许重复")
    po_lines = {line.id: line for line in db.scalars(select(PurchaseOrderLine).where(
        PurchaseOrderLine.purchase_order_id == order_id).order_by(PurchaseOrderLine.id)).all()}
    if any(line_id not in po_lines for line_id in submitted_ids):
        raise HTTPException(status_code=422, detail="费用分摊明细必须属于当前采购单")
    weights = []
    for item in body.lines:
        po_line = po_lines[item.purchase_order_line_id]
        already_allocated = po_line.landed_costed_quantity
        remaining_received = po_line.received_quantity - int(already_allocated)
        if item.quantity > remaining_received:
            raise HTTPException(status_code=409, detail={"code": "PO_LANDED_COST_QUANTITY_EXCEEDS_UNALLOCATED_RECEIPT",
                "purchase_order_line_id": po_line.id, "received_quantity": po_line.received_quantity,
                "already_costed_quantity": int(already_allocated), "requested_quantity": item.quantity})
        if body.allocation_basis == "weight":
            if item.unit_weight_kg is None:
                raise HTTPException(status_code=422, detail="按重量分摊时每个采购明细都必须提供 unit_weight_kg")
            weights.append(item.unit_weight_kg * item.quantity)
        elif body.allocation_basis == "quantity":
            weights.append(Decimal(item.quantity))
        else:
            weights.append(po_line.unit_cost * item.quantity)
    if sum(weights, Decimal("0")) <= 0:
        raise HTTPException(status_code=422, detail="所选分摊依据的合计必须大于零")
    skus = [db.get(Product, po_lines[item.purchase_order_line_id].product_id).sku for item in body.lines]
    allocated = {"shipping": _allocate_cost_cents(body.shipping_cost, weights, skus) if body.shipping_cost > 0 else [0] * len(body.lines),
        "customs": _allocate_cost_cents(body.customs_cost, weights, skus) if body.customs_cost > 0 else [0] * len(body.lines),
        "handling": _allocate_cost_cents(body.handling_cost, weights, skus) if body.handling_cost > 0 else [0] * len(body.lines)}
    # Reserve received quantities atomically so concurrent allocation references cannot cost the same units twice.
    for item in body.lines:
        po_line = po_lines[item.purchase_order_line_id]
        changed = db.execute(update(PurchaseOrderLine).where(
            PurchaseOrderLine.id == po_line.id,
            PurchaseOrderLine.purchase_order_id == order_id,
            PurchaseOrderLine.landed_costed_quantity + item.quantity <= PurchaseOrderLine.received_quantity
        ).values(landed_costed_quantity=PurchaseOrderLine.landed_costed_quantity + item.quantity))
        if changed.rowcount != 1:
            db.rollback()
            raise HTTPException(status_code=409, detail={
                "code": "PO_LANDED_COST_QUANTITY_EXCEEDS_UNALLOCATED_RECEIPT",
                "purchase_order_line_id": po_line.id,
                "message": "采购收货数量已被其他分摊批次占用，请刷新后重试"
            })
    allocation = PurchaseOrderLandedCostAllocation(purchase_order_id=order_id, allocation_ref=body.allocation_ref,
        currency=order.currency, allocation_basis=body.allocation_basis, shipping_cost=body.shipping_cost,
        customs_cost=body.customs_cost, handling_cost=body.handling_cost, payload_json=canonical_payload)
    db.add(allocation)
    db.flush()
    for index, item in enumerate(body.lines):
        po_line = po_lines[item.purchase_order_line_id]
        shipping, customs, handling = (allocated[name][index] for name in ("shipping", "customs", "handling"))
        shared = Decimal(shipping + customs + handling) / 100
        landed_total = po_line.unit_cost * item.quantity + shared
        db.add(PurchaseOrderLandedCostLine(allocation_id=allocation.id, purchase_order_line_id=po_line.id,
            product_id=po_line.product_id, quantity=item.quantity, purchase_unit_cost=po_line.unit_cost,
            allocated_shipping=Decimal(shipping) / 100, allocated_customs=Decimal(customs) / 100,
            allocated_handling=Decimal(handling) / 100, landed_total=landed_total,
            landed_unit_cost=(landed_total / item.quantity).quantize(Decimal("0.0001"))))
    audit(db, None, "purchase_order.landed_cost_allocated", order.status, order.status, {
        "purchase_order_id": order_id, "order_no": order.order_no, "allocation_ref": body.allocation_ref,
        "currency": order.currency, "line_count": len(body.lines),
        "shared_cost": _money(body.shipping_cost + body.customs_cost + body.handling_cost)})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = db.scalar(select(PurchaseOrderLandedCostAllocation).where(
            PurchaseOrderLandedCostAllocation.purchase_order_id == order_id,
            PurchaseOrderLandedCostAllocation.allocation_ref == body.allocation_ref))
        if winner is not None and winner.payload_json == canonical_payload:
            response.status_code = 200
            result = _purchase_order_landed_cost_dict(db, winner)
            result["already_recorded"] = True
            return result
        raise HTTPException(status_code=409, detail={"code": "PO_LANDED_COST_ALLOCATION_CONFLICT",
            "message": "费用分摊与已有记录冲突；未重复入账"})
    result = _purchase_order_landed_cost_dict(db, allocation)
    result["already_recorded"] = False
    return result


@app.get("/api/v1/purchase-orders/{order_id}/landed-cost-readiness", dependencies=[Depends(require_admin)])
def get_purchase_order_landed_cost_readiness(order_id: int, db: Session = Depends(get_db)):
    order = db.get(PurchaseOrder, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="采购单不存在")
    po_lines = db.scalars(select(PurchaseOrderLine).where(
        PurchaseOrderLine.purchase_order_id == order_id
    ).order_by(PurchaseOrderLine.id)).all()
    result_lines = []
    totals = {"ordered": 0, "received": 0, "costed": 0, "uncosted_received": 0}
    for line in po_lines:
        product = db.get(Product, line.product_id)
        allocations = db.execute(
            select(PurchaseOrderLandedCostAllocation, PurchaseOrderLandedCostLine)
            .join(PurchaseOrderLandedCostLine,
                  PurchaseOrderLandedCostLine.allocation_id == PurchaseOrderLandedCostAllocation.id)
            .where(PurchaseOrderLandedCostAllocation.purchase_order_id == order_id,
                   PurchaseOrderLandedCostLine.purchase_order_line_id == line.id)
            .order_by(PurchaseOrderLandedCostAllocation.created_at,
                      PurchaseOrderLandedCostAllocation.id)
        ).all()
        allocated_total = sum((entry.landed_total for _, entry in allocations), Decimal("0"))
        allocated_purchase_total = sum((entry.purchase_unit_cost * entry.quantity for _, entry in allocations), Decimal("0"))
        totals["ordered"] += line.quantity
        totals["received"] += line.received_quantity
        totals["costed"] += line.landed_costed_quantity
        uncosted = line.received_quantity - line.landed_costed_quantity
        totals["uncosted_received"] += uncosted
        result_lines.append({
            "purchase_order_line_id": line.id, "product_id": line.product_id,
            "sku": product.sku if product else None, "product_name": product.name if product else None,
            "ordered_quantity": line.quantity, "received_quantity": line.received_quantity,
            "landed_costed_quantity": line.landed_costed_quantity,
            "uncosted_received_quantity": uncosted,
            "unreceived_quantity": line.quantity - line.received_quantity,
            "purchase_unit_cost": str(line.unit_cost), "currency": order.currency,
            "allocated_purchase_total": _money(allocated_purchase_total),
            "allocated_landed_total": _money(allocated_total),
            "landed_unit_cost_weighted": str((allocated_total / line.landed_costed_quantity).quantize(Decimal("0.0001")))
                if line.landed_costed_quantity else None,
            "allocation_refs": [allocation.allocation_ref for allocation, _ in allocations],
            "status": ("not_received" if line.received_quantity == 0 else
                       "fully_costed" if uncosted == 0 else
                       "partially_costed" if line.landed_costed_quantity else "awaiting_landed_cost")
        })
    totals["unreceived"] = totals["ordered"] - totals["received"]
    totals["landed_cost_coverage_percent"] = str(
        (Decimal(totals["costed"]) / Decimal(totals["received"]) * Decimal("100")).quantize(Decimal("0.01"))
    ) if totals["received"] else "0.00"
    return {
        "purchase_order_id": order.id, "order_no": order.order_no,
        "order_status": order.status, "currency": order.currency,
        "totals": totals, "lines": result_lines,
        "data_boundary": "READ_ONLY_RECONCILIATION_OF_RECORDED_RECEIPTS_AND_IMMUTABLE_LANDED_COST_ALLOCATIONS"
    }


@app.get("/api/v1/purchase-orders/{order_id}/landed-cost-allocations", dependencies=[Depends(require_admin)])
def list_purchase_order_landed_cost_allocations(order_id: int, db: Session = Depends(get_db)):
    if db.get(PurchaseOrder, order_id) is None:
        raise HTTPException(status_code=404, detail="采购单不存在")
    rows = db.scalars(select(PurchaseOrderLandedCostAllocation).where(
        PurchaseOrderLandedCostAllocation.purchase_order_id == order_id).order_by(
        PurchaseOrderLandedCostAllocation.created_at.desc(), PurchaseOrderLandedCostAllocation.id.desc())).all()
    return [_purchase_order_landed_cost_dict(db, row) for row in rows]

class KsaFbnFeeEstimateInput(BaseModel):
    selling_price: Decimal = Field(gt=0, max_digits=14, decimal_places=4)
    # New path: supply the physical product weight and packaged dimensions. The
    # endpoint adds Noon packaging material weight and rounds to 50g.
    product_physical_weight_kg: Decimal | None = Field(default=None, gt=0, le=40, max_digits=10, decimal_places=4)
    # Backwards-compatible path: caller supplies a Seller Lab/VMS confirmed
    # shipping weight and size tier. Never treat this as product net weight.
    shipping_weight_kg: Decimal | None = Field(default=None, gt=0, le=40, max_digits=10, decimal_places=4)
    size_tier: str | None = Field(default=None, pattern=r"^(small_envelope|standard_envelope|large_envelope|standard_parcel|oversize_parcel|extra_oversize|bulky)$")
    length_cm: Decimal = Field(gt=0, le=300, max_digits=10, decimal_places=2)
    width_cm: Decimal = Field(gt=0, le=300, max_digits=10, decimal_places=2)
    height_cm: Decimal = Field(gt=0, le=300, max_digits=10, decimal_places=2)
    storage_days: int = Field(default=30, ge=0, le=365)
    referral_fee_rate: Decimal = Field(default=Decimal("0.27"), ge=0, le=1, max_digits=8, decimal_places=6)
    packaging_service: str = Field(default="none", pattern=r"^(none|polybag|bubble_wrap|box_filler)$")


_KSA_FBN_PACKAGING_RULES = {
    "small_envelope": {"packaging_weight_kg": Decimal("0.020"), "max_shipping_weight_kg": Decimal("0.100")},
    "standard_envelope": {"packaging_weight_kg": Decimal("0.040"), "max_shipping_weight_kg": Decimal("0.500")},
    "large_envelope": {"packaging_weight_kg": Decimal("0.040"), "max_shipping_weight_kg": Decimal("1.000")},
    "standard_parcel": {"packaging_weight_kg": Decimal("0.100"), "max_shipping_weight_kg": Decimal("12.000")},
    "oversize_parcel": {"packaging_weight_kg": Decimal("0.240"), "max_shipping_weight_kg": Decimal("30.000")},
    "extra_oversize": {"packaging_weight_kg": Decimal("0.240"), "max_shipping_weight_kg": Decimal("30.000")},
    "bulky": {"packaging_weight_kg": Decimal("0.400"), "max_shipping_weight_kg": Decimal("40.000")},
}


def _ksa_fbn_classify_packaging(length_cm: Decimal, width_cm: Decimal, height_cm: Decimal) -> str:
    longest, median, shortest = sorted((length_cm, width_cm, height_cm), reverse=True)
    if longest <= 20 and median <= 15 and shortest <= 1:
        return "small_envelope"
    if longest <= 33 and median <= 23 and shortest <= Decimal("2.5"):
        return "standard_envelope"
    if longest <= 33 and median <= 23 and shortest <= 5:
        return "large_envelope"
    if longest <= 45 and median <= 34 and shortest <= 26:
        return "standard_parcel"
    if longest <= 130 and median <= 34 and shortest <= 26:
        return "oversize_parcel"
    if longest <= 130 and median <= 130 and shortest <= 130:
        return "extra_oversize"
    return "bulky"


def _ksa_fbn_shipping_weight(product_weight: Decimal, packaging_weight: Decimal) -> Decimal:
    raw_weight = product_weight + packaging_weight
    # Noon rounds the total shipping weight to the nearest 50 grams.
    units = (raw_weight / Decimal("0.05")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return units * Decimal("0.05")


def _ksa_fbn_outbound_fee(size_tier: str, weight: Decimal, selling_price: Decimal) -> Decimal:
    low_price = selling_price < Decimal("25")
    high_price = selling_price > Decimal("25")
    if not low_price and not high_price:
        raise HTTPException(status_code=422, detail={
            "code": "FBN_ASP_BOUNDARY_REQUIRES_CONFIRMATION",
            "message": "Noon 公布费率表使用 ASP <25 与 >25 两档；售价恰为 SAR 25 时请人工核对 Seller Lab 费用计算器。"
        })
    low = low_price
    if size_tier == "small_envelope":
        return Decimal("5.5" if low else "7.5")
    if size_tier == "standard_envelope":
        if weight > Decimal("0.5"):
            raise HTTPException(status_code=422, detail="Standard envelope shipping weight 超过官方上限 0.50kg")
        base = Decimal("6") if weight <= Decimal("0.1") else Decimal("6.2") if weight <= Decimal("0.25") else Decimal("6.5")
        return base + (Decimal("0") if low else Decimal("2"))
    if size_tier == "large_envelope":
        if weight > Decimal("1"):
            raise HTTPException(status_code=422, detail="Large envelope shipping weight 超过官方上限 1.00kg")
        return Decimal("7" if low else "9")
    if size_tier == "standard_parcel":
        if weight > Decimal("12"):
            raise HTTPException(status_code=422, detail="Standard parcel shipping weight 超过官方上限 12kg")
        if weight <= Decimal("0.25"):
            return Decimal("7.2" if low else "9.2")
        if weight <= Decimal("0.5"):
            return Decimal("7.5" if low else "9.5")
        if weight <= Decimal("1"):
            return Decimal("8" if low else "10")
        if weight <= Decimal("1.5"):
            return Decimal("8.5" if low else "11.5")
        if weight <= Decimal("2"):
            return Decimal("9" if low else "12")
        if weight <= Decimal("3"):
            return Decimal("10" if low else "13")
        extra = Decimal(int((weight - Decimal("3")).to_integral_value(rounding="ROUND_CEILING")))
        return (Decimal("10") if low else Decimal("13")) + extra
    if size_tier == "oversize_parcel":
        if weight > Decimal("30"):
            raise HTTPException(status_code=422, detail="Oversize parcel shipping weight 超过官方上限 30kg")
        if weight <= Decimal("1"):
            return Decimal("10" if low else "14")
        if weight <= Decimal("2"):
            return Decimal("11" if low else "15")
        if weight <= Decimal("3"):
            return Decimal("12" if low else "16")
        if weight <= Decimal("4"):
            return Decimal("13" if low else "17")
        if weight <= Decimal("5"):
            return Decimal("14" if low else "18")
        if weight <= Decimal("10"):
            extra = Decimal(int((weight - Decimal("5")).to_integral_value(rounding="ROUND_CEILING")))
            return (Decimal("14") if low else Decimal("18")) + extra
        if weight <= Decimal("15"):
            return Decimal("24" if low else "28")
        if weight <= Decimal("20"):
            return Decimal("29" if low else "33")
        if weight <= Decimal("25"):
            return Decimal("34" if low else "38")
        return Decimal("39" if low else "43")
    if size_tier == "extra_oversize":
        if weight > Decimal("30"):
            raise HTTPException(status_code=422, detail="Extra oversize shipping weight 超过官方费率表 30kg 档位")
        if weight <= Decimal("4"):
            return Decimal("15.5" if low else "18.5")
        if weight <= Decimal("10"):
            extra = Decimal(int((weight - Decimal("4")).to_integral_value(rounding="ROUND_CEILING")))
            return (Decimal("15.5") if low else Decimal("18.5")) + extra
        if weight <= Decimal("15"):
            return Decimal("25" if low else "29")
        if weight <= Decimal("20"):
            return Decimal("30" if low else "34")
        if weight <= Decimal("25"):
            return Decimal("35" if low else "39")
        return Decimal("39" if low else "44")
    if size_tier == "bulky":
        if weight > Decimal("40"):
            raise HTTPException(status_code=422, detail="Bulky shipping weight 超过当前费率表最大显示重量 40kg")
        if weight <= Decimal("20"):
            return Decimal("33" if low else "37")
        if weight <= Decimal("21"):
            return Decimal("35" if low else "39")
        if weight <= Decimal("22"):
            return Decimal("37" if low else "41")
        if weight <= Decimal("23"):
            return Decimal("39" if low else "43")
        if weight <= Decimal("24"):
            return Decimal("41" if low else "45")
        if weight <= Decimal("30"):
            extra = Decimal(int((weight - Decimal("24")).to_integral_value(rounding="ROUND_CEILING")))
            return (Decimal("41") if low else Decimal("45")) + Decimal("2") * extra
        if weight <= Decimal("35"):
            return Decimal("61" if low else "65")
        return Decimal("70" if low else "75")
    raise HTTPException(status_code=422, detail="Unsupported KSA FBN size tier; confirm the tier in Seller Lab")


@app.post("/api/v1/profit/ksa-fbn-fee-estimate", dependencies=[Depends(require_admin)])
def estimate_ksa_fbn_fees(body: KsaFbnFeeEstimateInput):
    classification = None
    packaging_material_weight = Decimal("0")
    if body.product_physical_weight_kg is not None:
        size_tier = _ksa_fbn_classify_packaging(body.length_cm, body.width_cm, body.height_cm)
        packaging_material_weight = _KSA_FBN_PACKAGING_RULES[size_tier]["packaging_weight_kg"]
        shipping_weight = _ksa_fbn_shipping_weight(body.product_physical_weight_kg, packaging_material_weight)
        max_weight = _KSA_FBN_PACKAGING_RULES[size_tier]["max_shipping_weight_kg"]
        if shipping_weight > max_weight:
            raise HTTPException(status_code=422, detail={
                "code": "FBN_PACKAGING_TIER_WEIGHT_EXCEEDED",
                "message": f"{size_tier} 包装档位计费重量 {shipping_weight}kg 超过上限 {max_weight}kg；请检查实物尺寸/重量或升级包装档位。"
            })
        classification = {
            "size_tier": size_tier,
            "longest_side_cm": str(max(body.length_cm, body.width_cm, body.height_cm)),
            "median_side_cm": str(sorted((body.length_cm, body.width_cm, body.height_cm), reverse=True)[1]),
            "shortest_side_cm": str(min(body.length_cm, body.width_cm, body.height_cm)),
            "product_physical_weight_kg": str(body.product_physical_weight_kg),
            "packaging_material_weight_kg": str(packaging_material_weight),
            "unrounded_shipping_weight_kg": str(body.product_physical_weight_kg + packaging_material_weight),
            "shipping_weight_kg": str(shipping_weight),
            "max_shipping_weight_kg": str(max_weight),
            "weight_rounding_increment_kg": "0.05",
            "source": "https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/how-to-calculate-the-fbn-outbound-fee-and-the-inventory-removal-fee-in-ksa"
        }
        if body.size_tier and body.size_tier != size_tier:
            classification["manual_size_tier_mismatch"] = body.size_tier
    else:
        if body.shipping_weight_kg is None or body.size_tier is None:
            raise HTTPException(status_code=422, detail={
                "code": "FBN_WEIGHT_INPUT_REQUIRED",
                "message": "请提供商品实重 product_physical_weight_kg 以自动分类，或同时提供 Seller Lab 确认的 size_tier 和 shipping_weight_kg。"
            })
        size_tier = body.size_tier
        shipping_weight = body.shipping_weight_kg
        classification = {
            "size_tier": size_tier, "shipping_weight_kg": str(shipping_weight),
            "weight_source": "seller_lab_vms_confirmed_legacy_input"
        }
        if size_tier in _KSA_FBN_PACKAGING_RULES and shipping_weight > _KSA_FBN_PACKAGING_RULES[size_tier]["max_shipping_weight_kg"]:
            raise HTTPException(status_code=422, detail="Seller Lab shipping weight exceeds the selected size tier maximum")
    outbound = _ksa_fbn_outbound_fee(size_tier, shipping_weight, body.selling_price)
    cbf = body.length_cm * body.width_cm * body.height_cm / Decimal("28317")
    storage = cbf * Decimal("2.75") * Decimal(body.storage_days) / Decimal("30")
    referral = max(Decimal("1"), body.selling_price * body.referral_fee_rate)
    packaging_rates = {
        "none": Decimal("0"),
        "polybag": Decimal("1.0") if size_tier in ("extra_oversize", "bulky") else Decimal("0.8"),
        "bubble_wrap": Decimal("2.0"),
        "box_filler": Decimal("2.5") if size_tier == "oversize_parcel" else Decimal("2.0"),
    }
    if size_tier in ("extra_oversize", "bulky") and body.packaging_service in ("bubble_wrap", "box_filler"):
        raise HTTPException(status_code=422, detail=f"{body.packaging_service} service is not available for {size_tier} in the published KSA rate card")
    packaging = packaging_rates[body.packaging_service]
    subtotal = outbound + storage + referral + packaging
    return {
        "country": "sa", "currency": "SAR",
        "fee_schedule": {
            "referral_effective_from": "2026-09-10",
            "outbound_effective_from": "2026-09-10",
            "storage_effective_from": "2026-10-01",
            "source": "https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/fulfilled-by-noon-fbn-fees-in-ksa",
            "outbound_calculation_source": "https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/how-to-calculate-the-fbn-outbound-fee-and-the-inventory-removal-fee-in-ksa"
        },
        "inputs": {key: str(value) if isinstance(value, Decimal) else value
                   for key, value in body.model_dump().items()},
        "classification": classification,
        "volume_cubic_feet": str(cbf.quantize(Decimal("0.000001"))),
        "estimated_referral_fee": _money(referral),
        "estimated_outbound_fee": _money(outbound),
        "estimated_monthly_storage_fee": _money(cbf * Decimal("2.75")),
        "estimated_storage_fee_for_days": _money(storage),
        "estimated_packaging_service_fee": _money(packaging),
        "estimated_known_fbn_fees_ex_vat": _money(subtotal),
        "fee_vat_included": False,
        "referral_fee_rate_assumption": str(body.referral_fee_rate),
        "warnings": [
            "Shemagh 默认按 Apparel 27% referral 费率估算；Noon PST/品牌例外可能改变实际费率，需 Seller Lab 确认。",
            "自动档位基于输入的包装后尺寸和 Noon 公开分类表；最终以 Seller Lab/VMS 实测分类为准。",
            "自动计费重量按商品实重加该档位包装材料重量，并按最近 50g 取整；必须使用实测商品实重和完整包装尺寸。",
            "官方费率表在售价恰为 SAR 25 时未明确分档，因此该边界拒绝自动估算。",
            "全部费用为未含 VAT 的估算；不代表卖家可抵扣的进项 VAT。",
            "未包含进口关税、跨境运费、保险、清关、退货管理、长期/不可售库存、广告和税务代表费用。"
        ]
    }


class ProfitScenarioInput(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    country: str = Field(default="sa", pattern=r"^(sa|ae)$")
    selling_price: Decimal = Field(gt=0, max_digits=14, decimal_places=4)
    purchase_cost: Decimal = Field(ge=0, max_digits=14, decimal_places=4)
    inbound_shipping_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    customs_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    referral_fee_rate: Decimal = Field(default=Decimal("0.27"), ge=0, le=1, max_digits=8, decimal_places=6, description="Noon KSA/UAE Fashion > Apparel default from 2026-09-10; verify brand/PST exceptions in Seller Lab.")
    fulfilment_fee: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    storage_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    advertising_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    return_reserve: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    other_cost: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    vat_rate: Decimal | None = Field(default=None, ge=0, le=1, max_digits=8, decimal_places=6)


def _money(value: Decimal) -> str:
    return str(value.quantize(Decimal("0.01")))


def _profit_result(data: ProfitScenarioInput) -> dict[str, Any]:
    vat_rate = data.vat_rate if data.vat_rate is not None else (Decimal("0.15") if data.country == "sa" else Decimal("0.05"))
    currency = "SAR" if data.country == "sa" else "AED"
    gross = data.selling_price
    net_revenue = gross / (Decimal("1") + vat_rate)
    output_vat = gross - net_revenue
    referral = gross * data.referral_fee_rate
    fixed_costs = (data.purchase_cost + data.inbound_shipping_cost + data.customs_cost
                   + data.fulfilment_fee + data.storage_cost + data.advertising_cost
                   + data.return_reserve + data.other_cost)
    total_costs = fixed_costs + referral
    profit = net_revenue - total_costs
    margin = (profit / net_revenue * Decimal("100")) if net_revenue else Decimal("0")
    denominator = (Decimal("1") / (Decimal("1") + vat_rate)) - data.referral_fee_rate
    break_even = (fixed_costs / denominator) if denominator > 0 else None
    return {
        "currency": currency, "country": data.country,
        "selling_price_including_vat": _money(gross),
        "estimated_net_revenue": _money(net_revenue),
        "estimated_output_vat": _money(output_vat),
        "estimated_referral_fee": _money(referral),
        "estimated_total_cost": _money(total_costs),
        "estimated_profit": _money(profit),
        "estimated_margin_percent": _money(margin),
        "estimated_break_even_price": _money(break_even) if break_even is not None else None,
        "profitable": profit > 0,
        "assumptions": [
            "VAT rate is an editable scenario assumption; verify the seller's actual tax treatment.",
            "Referral fee, fulfilment and storage fees are estimates; replace them with the current Seller Lab fee quote.",
            "Import VAT recoverability, duties and tax representation are not inferred by this calculator.",
            "This is a contribution estimate, not a tax return, invoice or accounting statement."
        ]
    }


def _profit_scenario_dict(row: ProfitScenario) -> dict[str, Any]:
    data = ProfitScenarioInput(
        name=row.name, sku=row.sku, country=row.country, selling_price=row.selling_price,
        purchase_cost=row.purchase_cost, inbound_shipping_cost=row.inbound_shipping_cost,
        customs_cost=row.customs_cost, referral_fee_rate=row.referral_fee_rate,
        fulfilment_fee=row.fulfilment_fee, storage_cost=row.storage_cost,
        advertising_cost=row.advertising_cost, return_reserve=row.return_reserve,
        other_cost=row.other_cost, vat_rate=row.vat_rate
    )
    return {"id": row.id, "name": row.name, "sku": row.sku, "created_at": row.created_at,
            "inputs": {key: str(value) if isinstance(value, Decimal) else value
                       for key, value in data.model_dump().items()},
            "result": _profit_result(data)}


class GlobalChinaTransferPriceInput(BaseModel):
    sku: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    product_cost_cny: Decimal = Field(ge=0, max_digits=14, decimal_places=4)
    target_profit_cny: Decimal = Field(ge=0, max_digits=14, decimal_places=4)
    domestic_shipping_to_hub_cny: Decimal = Field(ge=0, max_digits=14, decimal_places=4)
    other_cost_reserve_cny: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=4)
    cny_per_usd: Decimal = Field(gt=0, max_digits=14, decimal_places=8)
    actual_weight_kg: Decimal = Field(gt=0, max_digits=10, decimal_places=3)
    length_cm: Decimal = Field(gt=0, max_digits=10, decimal_places=2)
    width_cm: Decimal = Field(gt=0, max_digits=10, decimal_places=2)
    height_cm: Decimal = Field(gt=0, max_digits=10, decimal_places=2)

    @model_validator(mode="after")
    def validate_global_china_weight(self):
        volumetric = self.length_cm * self.width_cm * self.height_cm / Decimal("5000")
        chargeable = max(self.actual_weight_kg, volumetric)
        if chargeable > Decimal("2"):
            raise ValueError("Global China 单件计费重量不得超过 2kg；请按 Noon Global Product Update 规则核实")
        return self



class GlobalChinaPayoutTimingInput(BaseModel):
    payout_account_type: str = Field(pattern=r"^(local_sar|international_currency)$")
    transfer_price_usd: Decimal = Field(gt=0, max_digits=12, decimal_places=4)
    usd_to_sar: Decimal = Field(gt=0, max_digits=12, decimal_places=6)
    expected_delivered_units_per_week: int = Field(gt=0, le=1000000)
    return_reserve_percent: Decimal = Field(default=Decimal("0"), ge=0, lt=100, max_digits=5, decimal_places=2)


def _global_china_transfer_price_result(data: GlobalChinaTransferPriceInput) -> dict[str, Any]:
    volumetric = data.length_cm * data.width_cm * data.height_cm / Decimal("5000")
    chargeable = max(data.actual_weight_kg, volumetric)
    domestic_total = data.domestic_shipping_to_hub_cny
    total = (data.product_cost_cny + data.target_profit_cny
             + domestic_total + data.other_cost_reserve_cny)
    return {
        "channel": "noon_global_china_directship",
        "sku": data.sku,
        "currency": "USD",
        "transfer_price_cny_equivalent": _money(total),
        "transfer_price_usd": _money(total / data.cny_per_usd),
        "cost_breakdown_cny": {
            "product_cost": _money(data.product_cost_cny),
            "target_profit": _money(data.target_profit_cny),
            "domestic_shipping_to_noon_hub": _money(domestic_total),
            "other_cost_reserve": _money(data.other_cost_reserve_cny),
        },
        "target_profit_percent_of_transfer_price": _money(
            data.target_profit_cny / total * Decimal("100") if total else Decimal("0")
        ),
        "weight_check": {
            "actual_weight_kg": str(data.actual_weight_kg),
            "volumetric_weight_kg": _money(volumetric),
            "chargeable_weight_kg": _money(chargeable),
            "unit_weight_limit_kg": "2.00",
            "within_limit": chargeable <= Decimal("2"),
        },
        "assumptions": [
            "公式依据 Noon Global China 指南：Transfer Price = product cost + target profit + domestic shipping to Noon hub。",
            "USD transfer price 是卖家净结算价格，不是 Noon 面向消费者的零售价。",
            "汇率由运营人员输入；计算结果不自动调用外汇行情。",
            "目的国国际运费、关税和 VAT 按 Global China 指南由 Noon 管理/向消费者收取；仍须以卖家账号合同和 Seller Lab 结算明细为准。",
            "本计算器不套用 FBN referral/storage/outbound 或普通 FBP Directship fee。",
            "计费重量取实重与 L×W×H/5000 体积重的较高者；必须输入完整包装后的实测重量和尺寸。",
            "仅供内部报价测算，不会写入 Noon 价格、库存、Offer 或发货系统。",
        ],
    }


@app.post("/api/v1/profit/global-china-transfer-price/calculate", dependencies=[Depends(require_admin)])
def calculate_global_china_transfer_price(body: GlobalChinaTransferPriceInput):
    return _global_china_transfer_price_result(body)



def _global_china_payout_timing_result(data: GlobalChinaPayoutTimingInput) -> dict[str, Any]:
    # Public policy thresholds are general KSA payment policy assumptions;
    # account-specific NGS overrides must be confirmed in the seller agreement.
    threshold_sar = Decimal("100") if data.payout_account_type == "local_sar" else Decimal("1000")
    gross_weekly_sar = data.transfer_price_usd * data.usd_to_sar * data.expected_delivered_units_per_week
    net_per_unit_sar = data.transfer_price_usd * data.usd_to_sar * (Decimal("1") - data.return_reserve_percent / Decimal("100"))
    net_weekly_sar = net_per_unit_sar * data.expected_delivered_units_per_week
    cycles = int((threshold_sar / net_weekly_sar).to_integral_value(rounding=ROUND_CEILING))
    balance_at_threshold_sar = net_weekly_sar * cycles
    excess_over_threshold_sar = max(Decimal("0"), balance_at_threshold_sar - threshold_sar)
    minimum_units_for_single_cycle = int((threshold_sar / net_per_unit_sar).to_integral_value(rounding=ROUND_CEILING))
    days_to_threshold = cycles * 7
    statement_to_arrival_days = 9
    return {
        "currency": "SAR",
        "payout_account_type": data.payout_account_type,
        "payout_threshold_sar": _money(threshold_sar),
        "gross_weekly_delivered_value_sar": _money(gross_weekly_sar),
        "net_weekly_value_after_return_reserve_sar": _money(net_weekly_sar),
        "estimated_balance_when_threshold_reached_sar": _money(balance_at_threshold_sar),
        "estimated_excess_over_threshold_sar": _money(excess_over_threshold_sar),
        "minimum_delivered_units_per_week_for_single_cycle_payout": minimum_units_for_single_cycle,
        "estimated_statement_cycles_to_threshold": cycles,
        "estimated_days_to_threshold": days_to_threshold,
        "assumed_statement_to_bank_arrival_days": statement_to_arrival_days,
        "estimated_days_from_first_full_week_to_bank_arrival": days_to_threshold + statement_to_arrival_days,
        "assumptions": [
            "按公开 Payment Processing Policy 的一般 KSA 门槛模拟：本地 SAR 账户 SAR 100，国际币种账户 SAR 1,000；当前 Seller ID 的 NGS/Global China 是否适用仍须书面确认。",
            "假设每周妥投订单量稳定，按 Transfer Price × USD/SAR 汇率估算周净额；退货准备金是运营人员输入的压力测试比例，不代表 Noon 实际扣款。",
            "按每周一个 statement 周期估算达到门槛所需周期；达到门槛后的 statement 至银行到账暂按 9 天估算（处理及银行到账），节假日可能延迟。",
            "该估算从第一个完整周周期开始，不是单笔订单的保证到账日期；实际以 Seller Lab statement、Payment Processing Policy 和 NGS Agreement 为准。",
            "不计银行/第三方支付服务商 FX 或收款费；Noon Global Shipping 页面所述 Transfer Price 不额外扣费，不代表第三方收款成本为零。",
        ],
    }


@app.post("/api/v1/profit/global-china-payout-timing/calculate", dependencies=[Depends(require_admin)])
def calculate_global_china_payout_timing(body: GlobalChinaPayoutTimingInput):
    return _global_china_payout_timing_result(body)


@app.post("/api/v1/profit/fbn-ksa-fees/calculate", dependencies=[Depends(require_admin)])
def calculate_ksa_fbn_fee_estimate(body: KsaFbnFeeInput):
    """Estimate published KSA FBN per-unit fees; no persistence or Noon writes."""
    return calculate_ksa_fbn_fees(body)


@app.post("/api/v1/profit/calculate", dependencies=[Depends(require_admin)])
def calculate_profit(body: ProfitScenarioInput):
    return _profit_result(body)


@app.post("/api/v1/profit/scenarios", status_code=201, dependencies=[Depends(require_admin)])
def save_profit_scenario(body: ProfitScenarioInput, db: Session = Depends(get_db)):
    currency = "SAR" if body.country == "sa" else "AED"
    vat_rate = body.vat_rate if body.vat_rate is not None else (Decimal("0.15") if body.country == "sa" else Decimal("0.05"))
    row = ProfitScenario(**body.model_dump(exclude={"vat_rate"}), currency=currency, vat_rate=vat_rate)
    db.add(row)
    db.flush()
    audit(db, None, "profit_scenario.created", None, None, {
        "scenario_id": row.id, "sku": row.sku, "country": row.country
    })
    db.commit()
    db.refresh(row)
    return _profit_scenario_dict(row)


@app.get("/api/v1/profit/scenarios", dependencies=[Depends(require_admin)])
def list_profit_scenarios(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.scalars(select(ProfitScenario).order_by(ProfitScenario.id.desc()).limit(max(1, min(limit, 500)))).all()
    return [_profit_scenario_dict(row) for row in rows]


class FbnInboundPlanLineInput(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=100000)


class FbnWarehouseSnapshotLineInput(BaseModel):
    product_id: int = Field(gt=0)
    on_hand_quantity: int = Field(ge=0, le=10000000)
    reserved_quantity: int = Field(default=0, ge=0, le=10000000)
    damaged_quantity: int = Field(default=0, ge=0, le=10000000)
    inbound_quantity: int = Field(default=0, ge=0, le=10000000)


class FbnWarehouseSnapshotCreate(BaseModel):
    snapshot_ref: str = Field(min_length=3, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    country: str = Field(pattern=r"^(sa|ae)$")
    as_of: datetime
    source_ref: str = Field(min_length=3, max_length=500)
    notes: str | None = Field(default=None, max_length=1000)
    lines: list[FbnWarehouseSnapshotLineInput] = Field(min_length=1, max_length=5000)

    @field_validator("as_of")
    @classmethod
    def require_timezone_aware_as_of(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("as_of 必须包含时区，例如 2026-12-26T10:00:00+03:00")
        return value.astimezone(timezone.utc)


class FbnWarehouseSnapshotExceptionResolutionCreate(BaseModel):
    product_id: int = Field(gt=0)
    exception_type: str = Field(pattern=r"^(reserved_plus_damaged_exceeds_on_hand|on_hand_decreased|damaged_quantity_increased|reserved_quantity_increased)$")
    resolution_ref: str = Field(min_length=3, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    outcome: str = Field(pattern=r"^(confirmed|investigating|corrected_at_source|accepted_variance|false_positive)$")
    notes: str = Field(min_length=3, max_length=1000)
    evidence_ref: str | None = Field(default=None, max_length=500)


class FbnInboundPlanCreate(BaseModel):
    plan_no: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    country: str = Field(default="sa", pattern=r"^(sa|ae)$")
    notes: str | None = Field(default=None, max_length=1000)
    lines: list[FbnInboundPlanLineInput] = Field(min_length=1, max_length=100)


class FbnProcurementSourceLineInput(BaseModel):
    inbound_plan_line_id: int = Field(gt=0)
    purchase_order_line_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=100000)


class FbnProcurementSourceCreate(BaseModel):
    source_ref: str = Field(min_length=3, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    lines: list[FbnProcurementSourceLineInput] = Field(min_length=1, max_length=100)


class FbnInboundPlanTransition(BaseModel):
    status: str = Field(pattern=r"^(ready_for_seller_lab|seller_lab_created|handed_over|receiving|grn_completed|cancelled)$")
    seller_lab_asn_ref: str | None = Field(default=None, max_length=128)
    seller_lab_asn_evidence_ref: str | None = Field(default=None, min_length=3, max_length=500)
    notes: str | None = Field(default=None, max_length=1000)

class FbnDispatchHandoverCreate(BaseModel):
    handover_ref: str = Field(min_length=3, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    carrier_name: str = Field(min_length=2, max_length=160)
    tracking_number: str = Field(min_length=2, max_length=160)
    handed_over_at: datetime
    evidence_ref: str = Field(min_length=3, max_length=500)
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("handed_over_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("handed_over_at 必须包含时区")
        return value

class FbnDispatchBatchLineInput(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=100000)


class FbnDispatchBatchCreate(BaseModel):
    batch_ref: str = Field(min_length=3, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    carrier_name: str = Field(min_length=2, max_length=160)
    tracking_number: str = Field(min_length=2, max_length=160)
    handed_over_at: datetime
    evidence_ref: str = Field(min_length=3, max_length=500)
    lines: list[FbnDispatchBatchLineInput] = Field(min_length=1, max_length=100)
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("handed_over_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("handed_over_at 必须包含时区")
        return value


class FbnDispatchExceptionCreate(BaseModel):
    exception_ref: str = Field(min_length=3, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    product_id: int = Field(gt=0)
    dispatch_batch_ref: str | None = Field(default=None, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    exception_type: str = Field(pattern=r"^(short_shipment|damaged_in_transit|lost_in_transit|delivery_delay)$")
    quantity: int = Field(ge=0, le=100000)
    occurred_at: datetime
    evidence_ref: str = Field(min_length=3, max_length=500)
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("occurred_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at 必须包含时区")
        return value

    @field_validator("quantity")
    @classmethod
    def quantity_matches_exception_type(cls, value: int, info):
        kind = info.data.get("exception_type")
        if kind == "delivery_delay" and value != 0:
            raise ValueError("delivery_delay 的数量必须为 0")
        if kind in {"short_shipment", "damaged_in_transit", "lost_in_transit"} and value <= 0:
            raise ValueError("数量类物流异常必须填写正数")
        return value


class FbnGrnLineInput(BaseModel):
    product_id: int = Field(gt=0)
    accepted_quantity: int = Field(ge=0, le=100000)
    rejected_quantity: int = Field(ge=0, le=100000)
    unidentified_quantity: int = Field(ge=0, le=100000)
    notes: str | None = Field(default=None, max_length=500)


class FbnGrnReconciliationCreate(BaseModel):
    lines: list[FbnGrnLineInput] = Field(min_length=1, max_length=100)


class FbnGrnBatchLineInput(BaseModel):
    product_id: int = Field(gt=0)
    accepted_quantity: int = Field(ge=0, le=100000)
    rejected_quantity: int = Field(ge=0, le=100000)
    unidentified_quantity: int = Field(ge=0, le=100000)
    notes: str | None = Field(default=None, max_length=500)


class FbnGrnBatchCreate(BaseModel):
    batch_ref: str = Field(min_length=3, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    dispatch_batch_ref: str | None = Field(default=None, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    lines: list[FbnGrnBatchLineInput] = Field(min_length=1, max_length=100)


class FbnGrnUnidentifiedResolutionInput(BaseModel):
    resolution_ref: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")
    product_id: int = Field(gt=0)
    outcome: str = Field(pattern=r"^(identified_accepted|identified_rejected)$")
    quantity: int = Field(gt=0, le=100000)
    notes: str | None = Field(default=None, max_length=500)


class FbnRejectedReturnLineInput(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=100000)


class FbnRejectedReturnCreate(BaseModel):
    return_ref: str = Field(min_length=3, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    grn_batch_ref: str | None = Field(default=None, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    lines: list[FbnRejectedReturnLineInput] = Field(min_length=1, max_length=100)


@app.post("/api/v1/fbn/inbound-plans/{plan_id}/rejected-returns", dependencies=[Depends(require_admin)])
def record_fbn_rejected_return(plan_id: int, body: FbnRejectedReturnCreate, db: Session = Depends(get_db)):
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    submitted_ids = [line.product_id for line in body.lines]
    if len(set(submitted_ids)) != len(submitted_ids):
        raise HTTPException(status_code=422, detail="同一退回单中 SKU 不允许重复")
    canonical_data = {
        "lines": sorted([{"product_id": line.product_id, "quantity": line.quantity}
                         for line in body.lines], key=lambda item: item["product_id"])
    }
    # Preserve the canonical payload of historical unlinked return batches.
    if body.grn_batch_ref:
        canonical_data["grn_batch_ref"] = body.grn_batch_ref
    canonical_payload = json.dumps(canonical_data, sort_keys=True, separators=(",", ":"))
    existing_batch = db.scalar(select(FbnRejectedReturnSubmission).where(
        FbnRejectedReturnSubmission.plan_id == plan_id,
        FbnRejectedReturnSubmission.return_ref == body.return_ref
    ))
    if existing_batch is not None:
        if existing_batch.payload_json != canonical_payload:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_REJECTED_RETURN_BATCH_CONFLICT",
                "message": "退回单编号已用于不同 SKU 或数量；原始批次不可覆盖"
            })
        return {"plan_id": plan_id, "return_ref": body.return_ref,
                "grn_batch_ref": existing_batch.grn_batch_ref,
                "already_recorded": True, "lines": json.loads(existing_batch.payload_json)["lines"]}
    # Backward compatibility for per-SKU idempotency records created before batch headers existed.
    legacy_prefix = f"fbn-rejected-return:{plan_id}:{body.return_ref}:"
    legacy_rows = db.scalars(select(InventoryMovement).where(
        InventoryMovement.idempotency_key.like(legacy_prefix + "%")
    )).all()
    if legacy_rows:
        legacy_payload = json.dumps({"lines": sorted([{
            "product_id": row.product_id, "quantity": row.quantity_delta
        } for row in legacy_rows], key=lambda item: item["product_id"])},
            sort_keys=True, separators=(",", ":"))
        if legacy_payload != canonical_payload:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_REJECTED_RETURN_BATCH_CONFLICT",
                "message": "退回单编号已用于不同 SKU 或数量；原始批次不可覆盖"
            })
        db.add(FbnRejectedReturnSubmission(plan_id=plan_id, return_ref=body.return_ref,
                                           payload_json=canonical_payload))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            winner = db.scalar(select(FbnRejectedReturnSubmission).where(
                FbnRejectedReturnSubmission.plan_id == plan_id,
                FbnRejectedReturnSubmission.return_ref == body.return_ref
            ))
            if winner is None or winner.payload_json != canonical_payload:
                raise HTTPException(status_code=409, detail={
                    "code": "FBN_REJECTED_RETURN_BATCH_CONFLICT",
                    "message": "退回批次与现有记录冲突；原始批次不可覆盖"
                })
        return {"plan_id": plan_id, "return_ref": body.return_ref,
                "already_recorded": True, "lines": json.loads(canonical_payload)["lines"]}
    if plan.status not in ("receiving", "grn_completed"):
        raise HTTPException(status_code=409, detail="只有已登记 GRN 的 receiving/grn_completed 计划可以登记拒收退回")
    grn_rows = db.scalars(select(FbnGrnReconciliationLine).where(
        FbnGrnReconciliationLine.plan_id == plan_id)).all()
    if not grn_rows:
        raise HTTPException(status_code=409, detail="必须先完成 GRN 对账，才能登记拒收商品退回")
    grn_by_product = {row.product_id: row for row in grn_rows}
    grn_batches = db.scalars(select(FbnGrnBatch).where(
        FbnGrnBatch.plan_id == plan_id).order_by(FbnGrnBatch.created_at, FbnGrnBatch.id)).all()
    prior_return_submissions = db.scalars(select(FbnRejectedReturnSubmission).where(
        FbnRejectedReturnSubmission.plan_id == plan_id)).all()
    prior_return_movements = db.scalars(select(InventoryMovement).where(
        InventoryMovement.reference_type == "fbn_inbound_plan",
        InventoryMovement.reference_id == plan_id,
        InventoryMovement.movement_type == "fbn_rejected_return"
    )).all()
    known_return_refs = {row.return_ref for row in prior_return_submissions}
    legacy_movement_without_batch_header = False
    prefix = f"fbn-rejected-return:{plan_id}:"
    for movement in prior_return_movements:
        key = movement.idempotency_key or ""
        if not key.startswith(prefix):
            legacy_movement_without_batch_header = True
            break
        return_ref = key[len(prefix):].rsplit(":", 1)[0]
        if return_ref not in known_return_refs:
            legacy_movement_without_batch_header = True
            break
    if grn_batches and (
        any(row.grn_batch_ref is None for row in prior_return_submissions)
        or legacy_movement_without_batch_header
    ):
        raise HTTPException(status_code=409, detail={
            "code": "FBN_REJECTED_RETURN_LEGACY_LINKAGE_AMBIGUOUS",
            "message": "该计划存在未关联 GRN 批次的历史退回流水，无法安全推断其所属批次；请先人工核对"
        })
    if grn_batches and not body.grn_batch_ref:
        raise HTTPException(status_code=409, detail="该计划使用分批 GRN；拒收退回必须关联实际 GRN 批次")
    if body.grn_batch_ref and not grn_batches:
        raise HTTPException(status_code=409, detail="该计划没有分批 GRN 记录，不能指定 GRN 批次")
    selected_grn_batch = None
    batch_rejected_limits = {}
    if body.grn_batch_ref:
        selected_grn_batch = next((row for row in grn_batches
                                   if row.batch_ref == body.grn_batch_ref), None)
        if selected_grn_batch is None:
            raise HTTPException(status_code=409, detail="指定的 GRN 批次不存在")
        batch_payload = json.loads(selected_grn_batch.payload_json)
        batch_rejected_limits = {
            int(item["product_id"]): int(item["rejected_quantity"])
            for item in batch_payload["lines"]
        }
    if any(product_id not in grn_by_product for product_id in submitted_ids):
        raise HTTPException(status_code=422, detail="退回商品必须属于该入仓计划的 GRN SKU")
    if selected_grn_batch is not None and not set(submitted_ids).issubset(batch_rejected_limits):
        raise HTTPException(status_code=422, detail="退回商品必须属于所关联 GRN 批次的 SKU")
    keys = {line.product_id: f"fbn-rejected-return:{plan_id}:{body.return_ref}:{line.product_id}"
            for line in body.lines}
    product_ids = sorted(set(submitted_ids))
    products = db.scalars(select(Product).where(
        Product.id.in_(product_ids)).order_by(Product.id).with_for_update()).all()
    if len(products) != len(product_ids):
        raise HTTPException(status_code=404, detail="退回商品不存在")
    # Recheck the whole batch after acquiring SKU locks; never accept a subset replay.
    existing_batch = db.scalar(select(FbnRejectedReturnSubmission).where(
        FbnRejectedReturnSubmission.plan_id == plan_id,
        FbnRejectedReturnSubmission.return_ref == body.return_ref
    ))
    if existing_batch is not None:
        if existing_batch.payload_json != canonical_payload:
            raise HTTPException(status_code=409, detail="退回单编号已用于不同 SKU 或数量")
        return {"plan_id": plan_id, "return_ref": body.return_ref,
                "grn_batch_ref": existing_batch.grn_batch_ref,
                "already_recorded": True, "lines": json.loads(existing_batch.payload_json)["lines"]}
    prior_returns = db.execute(select(
        InventoryMovement.product_id, func.coalesce(func.sum(InventoryMovement.quantity_delta), 0)
    ).where(
        InventoryMovement.reference_type == "fbn_inbound_plan",
        InventoryMovement.reference_id == plan_id,
        InventoryMovement.movement_type == "fbn_rejected_return"
    ).group_by(InventoryMovement.product_id)).all()
    returned_by_product = {int(row[0]): int(row[1]) for row in prior_returns}
    prior_batch_returns = db.scalars(select(FbnRejectedReturnSubmission).where(
        FbnRejectedReturnSubmission.plan_id == plan_id,
        FbnRejectedReturnSubmission.grn_batch_ref == body.grn_batch_ref
    )).all() if body.grn_batch_ref else []
    returned_by_batch_product: dict[int, int] = {}
    for return_batch in prior_batch_returns:
        for item in json.loads(return_batch.payload_json)["lines"]:
            product_id = int(item["product_id"])
            returned_by_batch_product[product_id] = returned_by_batch_product.get(product_id, 0) + int(item["quantity"])
    for line in body.lines:
        rejected = grn_by_product[line.product_id].rejected_quantity
        already_returned = returned_by_product.get(line.product_id, 0)
        if line.quantity + already_returned > rejected:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_REJECTED_RETURN_EXCEEDS_GRN",
                "message": "登记退回数量不能超过 GRN 拒收数量",
                "product_id": line.product_id, "rejected_quantity": rejected,
                "already_returned": already_returned, "requested": line.quantity
            })
        if selected_grn_batch is not None:
            batch_rejected = batch_rejected_limits.get(line.product_id, 0)
            batch_already_returned = returned_by_batch_product.get(line.product_id, 0)
            if line.quantity + batch_already_returned > batch_rejected:
                raise HTTPException(status_code=409, detail={
                    "code": "FBN_REJECTED_RETURN_BATCH_EXCEEDS_GRN",
                    "message": "本次退回数量不能超过所关联 GRN 批次该 SKU 的拒收数量",
                    "grn_batch_ref": body.grn_batch_ref,
                    "rejected_quantity": batch_rejected,
                    "already_returned": batch_already_returned,
                    "requested": line.quantity
                })
    db.add(FbnRejectedReturnSubmission(
        plan_id=plan_id, return_ref=body.return_ref,
        grn_batch_ref=body.grn_batch_ref, payload_json=canonical_payload))
    movements = [InventoryMovement(
        product_id=line.product_id, quantity_delta=line.quantity,
        movement_type="fbn_rejected_return", reference_type="fbn_inbound_plan",
        reference_id=plan_id, idempotency_key=keys[line.product_id],
        note=f"FBN rejected goods physically returned; ref {body.return_ref}"
    ) for line in body.lines]
    db.add_all(movements)
    audit(db, None, "fbn.rejected_goods.returned", plan.status, plan.status, {
        "plan_id": plan_id, "plan_no": plan.plan_no, "return_ref": body.return_ref,
        "grn_batch_ref": body.grn_batch_ref,
        "lines": [{"product_id": line.product_id, "quantity": line.quantity} for line in body.lines]
    })
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_batch = db.scalar(select(FbnRejectedReturnSubmission).where(
            FbnRejectedReturnSubmission.plan_id == plan_id,
            FbnRejectedReturnSubmission.return_ref == body.return_ref
        ))
        if existing_batch is not None and existing_batch.payload_json == canonical_payload:
            return {"plan_id": plan_id, "return_ref": body.return_ref,
                    "already_recorded": True, "lines": json.loads(existing_batch.payload_json)["lines"]}
        raise HTTPException(status_code=409, detail={
            "code": "FBN_REJECTED_RETURN_BATCH_CONFLICT",
            "message": "退回批次与现有记录冲突；库存流水未重复入账"
        })
    return {"plan_id": plan_id, "return_ref": body.return_ref,
            "grn_batch_ref": body.grn_batch_ref, "already_recorded": False,
            "lines": json.loads(canonical_payload)["lines"]}

def _fbn_plan_dict(db: Session, plan: FbnInboundPlan) -> dict[str, Any]:
    lines = db.scalars(select(FbnInboundPlanLine).where(
        FbnInboundPlanLine.plan_id == plan.id).order_by(FbnInboundPlanLine.id)).all()
    result_lines = []
    for line in lines:
        product = db.get(Product, line.product_id)
        sources = db.scalars(select(FbnInboundPlanProcurementSource).where(
            FbnInboundPlanProcurementSource.plan_line_id == line.id
        ).order_by(FbnInboundPlanProcurementSource.created_at,
                   FbnInboundPlanProcurementSource.id)).all()
        source_rows = _fbn_procurement_source_rows(db, sources)
        mapped_quantity = sum(item["quantity"] for item in source_rows)
        result_lines.append({
            "id": line.id, "product_id": line.product_id,
            "sku": product.sku if product else None,
            "name": product.name if product else None,
            "quantity": line.quantity,
            "pbarcode": product.pbarcode if product else None,
            "dimensions_complete": bool(product and product.pbarcode and product.length_cm and product.width_cm
                                        and product.height_cm and product.weight_kg),
            "procurement_sources": source_rows,
            "procurement_mapped_quantity": mapped_quantity,
            "procurement_unmapped_quantity": max(line.quantity - mapped_quantity, 0),
            "procurement_mapping_status": (
                "unmapped" if mapped_quantity == 0 else
                "complete" if mapped_quantity >= line.quantity else "partial"
            )
        })
    return {"id": plan.id, "plan_no": plan.plan_no, "country": plan.country,
            "status": plan.status, "seller_lab_asn_ref": plan.seller_lab_asn_ref,
            "notes": plan.notes, "created_at": plan.created_at,
            "updated_at": plan.updated_at, "lines": result_lines,
            "total_units": sum(item["quantity"] for item in result_lines),
            "workflow_boundary": "LOCAL_PREPARATION_ONLY; create and manage the official ASN in Noon Seller Lab"}


def _fbn_readiness_report(db: Session, plan: FbnInboundPlan) -> dict[str, Any]:
    lines = db.scalars(select(FbnInboundPlanLine).where(
        FbnInboundPlanLine.plan_id == plan.id).order_by(FbnInboundPlanLine.id)).all()
    # Before handover, active plans reserve local stock. Once handed over,
    # the stock ledger has already been reduced and must not be reserved twice.
    committed_statuses = ("ready_for_seller_lab", "seller_lab_created")
    other_plan_ids = db.scalars(select(FbnInboundPlan.id).where(
        FbnInboundPlan.status.in_(committed_statuses), FbnInboundPlan.id != plan.id
    )).all()
    reserved: dict[int, int] = {}
    if other_plan_ids:
        other_lines = db.scalars(select(FbnInboundPlanLine).where(
            FbnInboundPlanLine.plan_id.in_(other_plan_ids))).all()
        for row in other_lines:
            reserved[row.product_id] = reserved.get(row.product_id, 0) + row.quantity
    issues = []
    line_results = []
    for line in lines:
        product = db.get(Product, line.product_id)
        if product is None:
            issues.append(f"商品 ID {line.product_id} 不存在")
            continue
        if not product.pbarcode or any(value is None or value <= 0 for value in (
            product.length_cm, product.width_cm, product.height_cm, product.weight_kg
        )):
            issues.append(f"{product.sku} 缺少 PBarcode、有效长宽高或重量")
        on_hand = int(db.scalar(select(func.coalesce(func.sum(InventoryMovement.quantity_delta), 0))
                                .where(InventoryMovement.product_id == product.id)) or 0)
        reserved_elsewhere = reserved.get(product.id, 0)
        available = on_hand - reserved_elsewhere
        if available < line.quantity:
            issues.append(f"{product.sku} 可用库存 {available}（现有 {on_hand}，其他有效 FBN 计划占用 {reserved_elsewhere}），低于本计划数量 {line.quantity}")
        line_results.append({
            "product_id": product.id, "sku": product.sku, "planned_quantity": line.quantity,
            "on_hand": on_hand, "reserved_by_other_plans": reserved_elsewhere,
            "available_for_plan": available, "sufficient": available >= line.quantity,
            "dimensions_complete": bool(product.pbarcode and product.length_cm and product.width_cm
                                        and product.height_cm and product.weight_kg)
        })
    return {"plan_id": plan.id, "plan_no": plan.plan_no, "country": plan.country,
            "ready": not issues and bool(lines), "issues": issues, "lines": line_results,
            "reservation_scope": "LOCAL_PRECHECK_ONLY; quantities are derived from active local plans and are not a Noon warehouse reservation"}


def _fbn_snapshot_dict(db: Session, snapshot: FbnWarehouseSnapshot) -> dict[str, Any]:
    lines = db.scalars(select(FbnWarehouseSnapshotLine).where(
        FbnWarehouseSnapshotLine.snapshot_id == snapshot.id
    ).order_by(FbnWarehouseSnapshotLine.product_id)).all()
    return {
        "id": snapshot.id, "snapshot_ref": snapshot.snapshot_ref,
        "country": snapshot.country, "currency": "SAR" if snapshot.country == "sa" else "AED",
        "as_of": snapshot.as_of, "source_ref": snapshot.source_ref,
        "notes": snapshot.notes, "created_at": snapshot.created_at,
        "sku_count": len(lines),
        "totals": {
            "on_hand": sum(row.on_hand_quantity for row in lines),
            "reserved": sum(row.reserved_quantity for row in lines),
            "damaged": sum(row.damaged_quantity for row in lines),
            "inbound": sum(row.inbound_quantity for row in lines),
            "available": sum(row.on_hand_quantity - row.reserved_quantity for row in lines)
        },
        "lines": [{
            "product_id": row.product_id,
            "sku": (product.sku if (product := db.get(Product, row.product_id)) else None),
            "product_name": product.name if product else None,
            "on_hand_quantity": row.on_hand_quantity,
            "reserved_quantity": row.reserved_quantity,
            "damaged_quantity": row.damaged_quantity,
            "inbound_quantity": row.inbound_quantity,
            "available_quantity": row.on_hand_quantity - row.reserved_quantity
        } for row in lines],
        "data_boundary": "MANUALLY_IMPORTED_NOON_WAREHOUSE_SNAPSHOT; not a live Noon API balance"
    }


def _fbn_snapshot_delta(db: Session, snapshot: FbnWarehouseSnapshot) -> dict[str, Any]:
    current = db.scalars(select(FbnWarehouseSnapshotLine).where(
        FbnWarehouseSnapshotLine.snapshot_id == snapshot.id
    )).all()
    current_by_product = {row.product_id: row for row in current}
    previous = db.scalar(select(FbnWarehouseSnapshot).where(
        FbnWarehouseSnapshot.country == snapshot.country,
        FbnWarehouseSnapshot.as_of < snapshot.as_of
    ).order_by(FbnWarehouseSnapshot.as_of.desc(), FbnWarehouseSnapshot.id.desc()).limit(1))
    if previous is None:
        return {
            "snapshot_id": snapshot.id, "snapshot_ref": snapshot.snapshot_ref,
            "previous_snapshot": None, "comparison_available": False,
            "deltas": [], "unmatched_current_product_ids": sorted(current_by_product),
            "unmatched_previous_product_ids": [],
            "comparison_boundary": "Only SKUs present in both snapshots can be compared; missing rows are not assumed to mean zero."
        }
    prior_rows = db.scalars(select(FbnWarehouseSnapshotLine).where(
        FbnWarehouseSnapshotLine.snapshot_id == previous.id
    )).all()
    prior_by_product = {row.product_id: row for row in prior_rows}
    shared_ids = sorted(set(current_by_product) & set(prior_by_product))
    return {
        "snapshot_id": snapshot.id, "snapshot_ref": snapshot.snapshot_ref,
        "previous_snapshot": {"id": previous.id, "snapshot_ref": previous.snapshot_ref,
                              "as_of": previous.as_of},
        "comparison_available": True,
        "deltas": [{
            "product_id": product_id,
            "sku": (product.sku if (product := db.get(Product, product_id)) else None),
            "on_hand_delta": current_by_product[product_id].on_hand_quantity - prior_by_product[product_id].on_hand_quantity,
            "reserved_delta": current_by_product[product_id].reserved_quantity - prior_by_product[product_id].reserved_quantity,
            "damaged_delta": current_by_product[product_id].damaged_quantity - prior_by_product[product_id].damaged_quantity,
            "inbound_delta": current_by_product[product_id].inbound_quantity - prior_by_product[product_id].inbound_quantity
        } for product_id in shared_ids],
        "unmatched_current_product_ids": sorted(set(current_by_product) - set(prior_by_product)),
        "unmatched_previous_product_ids": sorted(set(prior_by_product) - set(current_by_product)),
        "comparison_boundary": "Deltas compare consecutive snapshots for SKUs present in both; unmatched SKUs are reported separately, never treated as zero."
    }


def _fbn_snapshot_matches_request(db: Session, snapshot: FbnWarehouseSnapshot,
                                 body: FbnWarehouseSnapshotCreate, source_ref: str,
                                 as_of: datetime) -> bool:
    stored_as_of = snapshot.as_of
    if stored_as_of.tzinfo is None:
        stored_as_of = stored_as_of.replace(tzinfo=timezone.utc)
    if (snapshot.country != body.country or
            stored_as_of.astimezone(timezone.utc) != as_of or
            snapshot.source_ref != source_ref or snapshot.notes != body.notes):
        return False
    rows = db.scalars(select(FbnWarehouseSnapshotLine).where(
        FbnWarehouseSnapshotLine.snapshot_id == snapshot.id)).all()
    stored = {r.product_id: (r.on_hand_quantity, r.reserved_quantity, r.damaged_quantity, r.inbound_quantity) for r in rows}
    submitted = {x.product_id: (x.on_hand_quantity, x.reserved_quantity, x.damaged_quantity, x.inbound_quantity) for x in body.lines}
    return stored == submitted


def _fbn_snapshot_replay_response(db: Session, snapshot: FbnWarehouseSnapshot) -> dict[str, Any]:
    result = _fbn_snapshot_dict(db, snapshot)
    result["already_recorded"] = True
    return result


def _lock_fbn_snapshot_market(db: Session, country: str) -> None:
    """Serialize snapshot timestamp checks per market on PostgreSQL."""
    if db.get_bind().dialect.name != "postgresql":
        return
    lock_keys = {"sa": 0x46424E530001, "ae": 0x46424E530002}
    db.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"),
        {"lock_key": lock_keys[country]}
    )


@app.post("/api/v1/fbn/warehouse-snapshots", status_code=201, dependencies=[Depends(require_admin)])
def create_fbn_warehouse_snapshot(body: FbnWarehouseSnapshotCreate, response: Response, db: Session = Depends(get_db)):
    snapshot_ref = body.snapshot_ref.strip()
    source_ref = body.source_ref.strip()
    if not snapshot_ref or not source_ref:
        raise HTTPException(status_code=422, detail="快照编号和来源引用不能为空")
    # Lock before both idempotency lookup and latest-as-of validation. The
    # transaction lock remains held through commit, so concurrent imports
    # cannot both pass a stale latest-snapshot check for the same market.
    _lock_fbn_snapshot_market(db, body.country)
    as_of = body.as_of.astimezone(timezone.utc)
    existing_snapshot = db.scalar(select(FbnWarehouseSnapshot).where(FbnWarehouseSnapshot.snapshot_ref == snapshot_ref))
    if existing_snapshot is not None:
        if _fbn_snapshot_matches_request(db, existing_snapshot, body, source_ref, as_of):
            response.status_code = 200
            return _fbn_snapshot_replay_response(db, existing_snapshot)
        raise HTTPException(status_code=409, detail={
            "code": "FBN_SNAPSHOT_REFERENCE_CONFLICT",
            "message": "快照编号已存在，但提交内容与原始记录不一致；不可覆盖历史快照"
        })
    product_ids = [line.product_id for line in body.lines]
    if len(set(product_ids)) != len(product_ids):
        raise HTTPException(status_code=422, detail="同一快照中 SKU 不允许重复")
    if any(line.reserved_quantity > line.on_hand_quantity or line.damaged_quantity > line.on_hand_quantity
           for line in body.lines):
        raise HTTPException(status_code=422, detail="预留或残损数量不能超过现有库存")
    existing_products = set(db.scalars(select(Product.id).where(Product.id.in_(product_ids))).all())
    if existing_products != set(product_ids):
        raise HTTPException(status_code=422, detail="快照包含不存在的商品 SKU")
    latest = db.scalar(select(FbnWarehouseSnapshot).where(
        FbnWarehouseSnapshot.country == body.country
    ).order_by(FbnWarehouseSnapshot.as_of.desc(), FbnWarehouseSnapshot.id.desc()).limit(1))
    if latest is not None:
        latest_as_of = latest.as_of
        if latest_as_of.tzinfo is None:
            latest_as_of = latest_as_of.replace(tzinfo=timezone.utc)
        if as_of <= latest_as_of.astimezone(timezone.utc):
            raise HTTPException(status_code=409, detail={
                "code": "FBN_SNAPSHOT_MUST_BE_NEWER",
                "message": "新快照时间必须晚于该市场最近一次快照；历史补录请先走专门的校正流程",
                "latest_snapshot_ref": latest.snapshot_ref,
                "latest_as_of": latest.as_of.isoformat() if latest.as_of else None
            })
    snapshot = FbnWarehouseSnapshot(
        snapshot_ref=snapshot_ref, country=body.country, as_of=as_of,
        source_ref=source_ref, notes=body.notes
    )
    db.add(snapshot)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        # The unique snapshot_ref constraint may reject a concurrent replay
        # during INSERT/flush, before the later commit boundary.
        existing_snapshot = db.scalar(select(FbnWarehouseSnapshot).where(
            FbnWarehouseSnapshot.snapshot_ref == snapshot_ref))
        if existing_snapshot is not None and _fbn_snapshot_matches_request(
            db, existing_snapshot, body, source_ref, as_of
        ):
            response.status_code = 200
            return _fbn_snapshot_replay_response(db, existing_snapshot)
        raise HTTPException(status_code=409, detail={
            "code": "FBN_SNAPSHOT_CONFLICT",
            "message": "快照提交与现有记录冲突；历史快照不会被覆盖"
        })
    db.add_all([FbnWarehouseSnapshotLine(
        snapshot_id=snapshot.id, product_id=line.product_id,
        on_hand_quantity=line.on_hand_quantity, reserved_quantity=line.reserved_quantity,
        damaged_quantity=line.damaged_quantity, inbound_quantity=line.inbound_quantity
    ) for line in body.lines])
    audit(db, None, "fbn.warehouse_snapshot.created", None, "recorded", {
        "snapshot_id": snapshot.id, "snapshot_ref": snapshot.snapshot_ref,
        "country": snapshot.country, "as_of": snapshot.as_of.isoformat(),
        "sku_count": len(body.lines), "source_ref": snapshot.source_ref
    })
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_snapshot = db.scalar(select(FbnWarehouseSnapshot).where(FbnWarehouseSnapshot.snapshot_ref == snapshot_ref))
        if existing_snapshot is not None and _fbn_snapshot_matches_request(db, existing_snapshot, body, source_ref, as_of):
            response.status_code = 200
            return _fbn_snapshot_replay_response(db, existing_snapshot)
        raise HTTPException(status_code=409, detail={
            "code": "FBN_SNAPSHOT_CONFLICT",
            "message": "快照提交与现有记录冲突；历史快照不会被覆盖"
        })
    db.refresh(snapshot)
    result = _fbn_snapshot_dict(db, snapshot)
    result["already_recorded"] = False
    return result


@app.get("/api/v1/fbn/warehouse-snapshots", dependencies=[Depends(require_admin)])
def list_fbn_warehouse_snapshots(country: str | None = None, limit: int = 100,
                                 db: Session = Depends(get_db)):
    if country is not None and country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    query = select(FbnWarehouseSnapshot)
    if country is not None:
        query = query.where(FbnWarehouseSnapshot.country == country)
    rows = db.scalars(query.order_by(
        FbnWarehouseSnapshot.as_of.desc(), FbnWarehouseSnapshot.id.desc()
    ).limit(max(1, min(limit, 500)))).all()
    return [_fbn_snapshot_dict(db, row) for row in rows]


@app.get("/api/v1/fbn/warehouse-snapshots/{snapshot_id}/delta", dependencies=[Depends(require_admin)])
def get_fbn_warehouse_snapshot_delta(snapshot_id: int, db: Session = Depends(get_db)):
    snapshot = db.get(FbnWarehouseSnapshot, snapshot_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="FBN 仓库快照不存在")
    return _fbn_snapshot_delta(db, snapshot)


def _fbn_snapshot_exception_flags(db: Session, snapshot: FbnWarehouseSnapshot) -> dict[int, list[str]]:
    current_rows = db.scalars(select(FbnWarehouseSnapshotLine).where(
        FbnWarehouseSnapshotLine.snapshot_id == snapshot.id
    )).all()
    current_by_product = {row.product_id: row for row in current_rows}
    previous = db.scalar(select(FbnWarehouseSnapshot).where(
        FbnWarehouseSnapshot.country == snapshot.country,
        FbnWarehouseSnapshot.as_of < snapshot.as_of
    ).order_by(FbnWarehouseSnapshot.as_of.desc(), FbnWarehouseSnapshot.id.desc()).limit(1))
    previous_by_product = {}
    if previous is not None:
        prior_rows = db.scalars(select(FbnWarehouseSnapshotLine).where(
            FbnWarehouseSnapshotLine.snapshot_id == previous.id
        )).all()
        previous_by_product = {row.product_id: row for row in prior_rows}
    flags: dict[int, list[str]] = {}
    for product_id, current in current_by_product.items():
        item_flags = []
        if current.reserved_quantity + current.damaged_quantity > current.on_hand_quantity:
            item_flags.append("reserved_plus_damaged_exceeds_on_hand")
        prior = previous_by_product.get(product_id)
        if prior is not None:
            if current.on_hand_quantity < prior.on_hand_quantity:
                item_flags.append("on_hand_decreased")
            if current.damaged_quantity > prior.damaged_quantity:
                item_flags.append("damaged_quantity_increased")
            if current.reserved_quantity > prior.reserved_quantity:
                item_flags.append("reserved_quantity_increased")
        if item_flags:
            flags[product_id] = item_flags
    return flags


@app.get("/api/v1/fbn/warehouse-snapshots/{snapshot_id}/exceptions", dependencies=[Depends(require_admin)])
def list_fbn_warehouse_snapshot_exceptions(snapshot_id: int, db: Session = Depends(get_db)):
    snapshot = db.get(FbnWarehouseSnapshot, snapshot_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="FBN 仓库快照不存在")
    flags = _fbn_snapshot_exception_flags(db, snapshot)
    events = db.scalars(select(FbnWarehouseSnapshotExceptionEvent).where(
        FbnWarehouseSnapshotExceptionEvent.snapshot_id == snapshot_id
    ).order_by(FbnWarehouseSnapshotExceptionEvent.created_at, FbnWarehouseSnapshotExceptionEvent.id)).all()
    history_by_key: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for event in events:
        key = (event.product_id, event.exception_type)
        history_by_key.setdefault(key, []).append({
            "id": event.id, "resolution_ref": event.resolution_ref,
            "outcome": event.outcome, "notes": event.notes,
            "evidence_ref": event.evidence_ref, "actor": event.actor,
            "created_at": event.created_at
        })
    items = []
    for product_id, exception_types in sorted(flags.items()):
        product = db.get(Product, product_id)
        for exception_type in exception_types:
            history = history_by_key.get((product_id, exception_type), [])
            latest_outcome = history[-1]["outcome"] if history else None
            resolved_outcomes = {"corrected_at_source", "accepted_variance", "false_positive"}
            items.append({
                "product_id": product_id, "sku": product.sku if product else None,
                "exception_type": exception_type,
                "status": latest_outcome or "unreviewed",
                "work_status": "resolved" if latest_outcome in resolved_outcomes else "open",
                "history": history
            })
    delta = _fbn_snapshot_delta(db, snapshot)
    status_counts: dict[str, int] = {"unreviewed": 0}
    work_status_counts: dict[str, int] = {"open": 0, "resolved": 0}
    exception_type_counts: dict[str, int] = {}
    for item in items:
        status = item["status"]
        status_counts[status] = status_counts.get(status, 0) + 1
        work_status_counts[item["work_status"]] += 1
        exception_type_counts[item["exception_type"]] = (
            exception_type_counts.get(item["exception_type"], 0) + 1
        )
    return {
        "snapshot_id": snapshot.id, "snapshot_ref": snapshot.snapshot_ref,
        "exceptions": items,
        "summary": {
            "total": len(items),
            "reviewed": len(items) - status_counts.get("unreviewed", 0),
            "unreviewed": status_counts.get("unreviewed", 0),
            "open": work_status_counts["open"],
            "resolved": work_status_counts["resolved"],
            "by_work_status": work_status_counts,
            "by_status": status_counts,
            "by_exception_type": exception_type_counts
        },
        "unmatched_previous_product_ids": delta["unmatched_previous_product_ids"],
        "unmatched_current_product_ids": delta["unmatched_current_product_ids"],
        "history_is_append_only": True
    }


@app.post("/api/v1/fbn/warehouse-snapshots/{snapshot_id}/exceptions", status_code=201,
          dependencies=[Depends(require_admin)])
def record_fbn_warehouse_snapshot_exception(
    snapshot_id: int, body: FbnWarehouseSnapshotExceptionResolutionCreate,
    response: Response, db: Session = Depends(get_db)
):
    snapshot = db.get(FbnWarehouseSnapshot, snapshot_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="FBN 仓库快照不存在")
    product = db.get(Product, body.product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="异常 SKU 不存在")
    flags = _fbn_snapshot_exception_flags(db, snapshot)
    if body.exception_type not in flags.get(body.product_id, []):
        raise HTTPException(status_code=409, detail={
            "code": "FBN_SNAPSHOT_EXCEPTION_NOT_PRESENT",
            "message": "该快照 SKU 当前不存在所选异常；未匹配 SKU 不会按零库存推断"
        })
    evidence_ref = body.evidence_ref.strip() if body.evidence_ref else None
    notes = body.notes.strip()
    existing = db.scalar(select(FbnWarehouseSnapshotExceptionEvent).where(
        FbnWarehouseSnapshotExceptionEvent.resolution_ref == body.resolution_ref
    ))
    if existing is not None:
        same = (
            existing.snapshot_id == snapshot_id and existing.product_id == body.product_id and
            existing.exception_type == body.exception_type and existing.outcome == body.outcome and
            existing.notes == notes and existing.evidence_ref == evidence_ref
        )
        if same:
            response.status_code = 200
            return {"id": existing.id, "snapshot_id": snapshot_id, "product_id": body.product_id,
                    "exception_type": body.exception_type, "resolution_ref": existing.resolution_ref,
                    "outcome": existing.outcome, "already_recorded": True, "history_is_append_only": True}
        raise HTTPException(status_code=409, detail={
            "code": "FBN_SNAPSHOT_EXCEPTION_REFERENCE_CONFLICT",
            "message": "处理引用已用于不同异常或结论；历史事件不可覆盖"
        })
    event = FbnWarehouseSnapshotExceptionEvent(
        snapshot_id=snapshot_id, product_id=body.product_id,
        exception_type=body.exception_type, resolution_ref=body.resolution_ref,
        outcome=body.outcome, notes=notes, evidence_ref=evidence_ref, actor="admin"
    )
    db.add(event)
    audit(db, None, "fbn.warehouse_snapshot.exception_reviewed", None, body.outcome, {
        "snapshot_id": snapshot_id, "snapshot_ref": snapshot.snapshot_ref,
        "product_id": body.product_id, "sku": product.sku,
        "exception_type": body.exception_type, "resolution_ref": body.resolution_ref,
        "evidence_ref": evidence_ref, "notes": notes
    })
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = db.scalar(select(FbnWarehouseSnapshotExceptionEvent).where(
            FbnWarehouseSnapshotExceptionEvent.resolution_ref == body.resolution_ref
        ))
        if winner is not None and (
            winner.snapshot_id == snapshot_id and winner.product_id == body.product_id and
            winner.exception_type == body.exception_type and winner.outcome == body.outcome and
            winner.notes == notes and winner.evidence_ref == evidence_ref
        ):
            response.status_code = 200
            return {"id": winner.id, "snapshot_id": snapshot_id, "product_id": body.product_id,
                    "exception_type": body.exception_type, "resolution_ref": winner.resolution_ref,
                    "outcome": winner.outcome, "already_recorded": True, "history_is_append_only": True}
        raise HTTPException(status_code=409, detail={
            "code": "FBN_SNAPSHOT_EXCEPTION_REFERENCE_CONFLICT",
            "message": "异常处理记录与并发提交冲突；历史事件不可覆盖"
        })
    db.refresh(event)
    return {"id": event.id, "snapshot_id": snapshot_id, "product_id": body.product_id,
            "exception_type": body.exception_type, "resolution_ref": event.resolution_ref,
            "outcome": event.outcome, "already_recorded": False, "history_is_append_only": True}


@app.get("/api/v1/reports/fbn-warehouse-snapshot-exception-reviews.csv",
          dependencies=[Depends(require_admin)])
def export_fbn_warehouse_snapshot_exception_reviews_csv(
    country: str | None = None, snapshot_id: int | None = None,
    product_id: int | None = None, sku: str | None = None,
    db: Session = Depends(get_db)
):
    if country is not None and country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    if snapshot_id is not None and snapshot_id < 1:
        raise HTTPException(status_code=422, detail="snapshot_id 必须为正整数")
    if product_id is not None and product_id < 1:
        raise HTTPException(status_code=422, detail="product_id 必须为正整数")
    if sku is not None:
        sku = sku.strip()
        if not sku or len(sku) > 128:
            raise HTTPException(status_code=422, detail="sku 必须为 1–128 个字符")
    if snapshot_id is not None:
        snapshot = db.get(FbnWarehouseSnapshot, snapshot_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="FBN 仓库快照不存在")
        if country is not None and snapshot.country != country:
            raise HTTPException(status_code=422, detail="snapshot_id 与 country 不匹配")
    query = (
        select(FbnWarehouseSnapshotExceptionEvent, FbnWarehouseSnapshot, Product)
        .join(FbnWarehouseSnapshot,
              FbnWarehouseSnapshot.id == FbnWarehouseSnapshotExceptionEvent.snapshot_id)
        .join(Product, Product.id == FbnWarehouseSnapshotExceptionEvent.product_id)
    )
    if snapshot_id is not None:
        query = query.where(FbnWarehouseSnapshot.id == snapshot_id)
    if country is not None:
        query = query.where(FbnWarehouseSnapshot.country == country)
    if product_id is not None:
        query = query.where(FbnWarehouseSnapshotExceptionEvent.product_id == product_id)
    if sku is not None:
        sku_product_id = _resolve_fbn_sku_code_product_id(db, sku)
        if sku_product_id is None:
            query = query.where(Product.id == -1)
        elif product_id is not None and product_id != sku_product_id:
            raise HTTPException(status_code=422, detail="sku 与 product_id 不匹配")
        else:
            query = query.where(FbnWarehouseSnapshotExceptionEvent.product_id == sku_product_id)
    records = db.execute(query.order_by(
        FbnWarehouseSnapshot.country, FbnWarehouseSnapshot.as_of,
        FbnWarehouseSnapshot.id, FbnWarehouseSnapshotExceptionEvent.created_at,
        FbnWarehouseSnapshotExceptionEvent.id
    )).all()
    rows = [[
        snapshot.snapshot_ref, snapshot.country, snapshot.as_of, snapshot.source_ref,
        product.sku, event.exception_type, event.outcome, event.resolution_ref,
        event.evidence_ref or "", event.notes, event.actor, event.created_at
    ] for event, snapshot, product in records]
    return _csv_download("noon-fbn-warehouse-snapshot-exception-reviews.csv", [
        "snapshot_ref", "country", "snapshot_as_of", "snapshot_source_ref", "sku",
        "exception_type", "outcome", "resolution_ref", "evidence_ref", "notes",
        "actor", "reviewed_at"
    ], rows)


@app.get("/api/v1/fbn/inbound-plans/{plan_id}/readiness", dependencies=[Depends(require_admin)])
def get_fbn_inbound_plan_readiness(plan_id: int, db: Session = Depends(get_db)):
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    return _fbn_readiness_report(db, plan)


@app.post("/api/v1/fbn/inbound-plans", status_code=201, dependencies=[Depends(require_admin)])
def create_fbn_inbound_plan(body: FbnInboundPlanCreate, db: Session = Depends(get_db)):
    if db.scalar(select(FbnInboundPlan).where(FbnInboundPlan.plan_no == body.plan_no.strip())):
        raise HTTPException(status_code=409, detail="FBN 入仓计划编号已存在")
    product_ids = [line.product_id for line in body.lines]
    if len(set(product_ids)) != len(product_ids):
        raise HTTPException(status_code=422, detail="同一入仓计划不能重复出现同一 SKU，请先合并数量")
    existing = set(db.scalars(select(Product.id).where(Product.id.in_(product_ids))).all())
    if existing != set(product_ids):
        raise HTTPException(status_code=422, detail="入仓计划包含不存在的商品 SKU")
    plan = FbnInboundPlan(plan_no=body.plan_no.strip(), country=body.country, notes=body.notes)
    db.add(plan)
    db.flush()
    for line in body.lines:
        db.add(FbnInboundPlanLine(plan_id=plan.id, product_id=line.product_id, quantity=line.quantity))
    audit(db, None, "fbn.inbound_plan.created", None, "draft", {
        "plan_id": plan.id, "plan_no": plan.plan_no, "country": plan.country,
        "line_count": len(body.lines), "total_units": sum(line.quantity for line in body.lines)
    })
    db.commit()
    db.refresh(plan)
    return _fbn_plan_dict(db, plan)


@app.post("/api/v1/fbn/inbound-plans/{plan_id}/procurement-sources", dependencies=[Depends(require_admin)])
def create_fbn_procurement_sources(
    plan_id: int, body: FbnProcurementSourceCreate, response: Response,
    db: Session = Depends(get_db)
):
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    pairs = [(line.inbound_plan_line_id, line.purchase_order_line_id) for line in body.lines]
    if len(set(pairs)) != len(pairs):
        raise HTTPException(status_code=422, detail="同一来源批次不能重复提交相同的入仓行与采购行")
    # Serialize the entire source-ref batch on the plan lines before the first
    # idempotency lookup. Waiting requests must see a committed winner, even
    # if their submitted PO lines do not overlap the winner's PO lines.
    plan_lines = {row.id: row for row in db.scalars(select(FbnInboundPlanLine).where(
        FbnInboundPlanLine.plan_id == plan_id
    ).order_by(FbnInboundPlanLine.id).with_for_update()).all()}
    existing = db.scalars(select(FbnInboundPlanProcurementSource).where(
        FbnInboundPlanProcurementSource.plan_id == plan_id,
        FbnInboundPlanProcurementSource.source_ref == body.source_ref
    ).order_by(FbnInboundPlanProcurementSource.id)).all()
    submitted = sorted((line.inbound_plan_line_id, line.purchase_order_line_id, line.quantity)
                       for line in body.lines)
    if existing:
        recorded = sorted((row.plan_line_id, row.purchase_order_line_id, row.quantity) for row in existing)
        if recorded != submitted:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_PROCUREMENT_SOURCE_CONFLICT",
                "message": "来源批次编号已用于不同采购明细或数量；原始映射不可覆盖"
            })
        response.status_code = 200
        return {"plan_id": plan_id, "source_ref": body.source_ref,
                "already_recorded": True, "lines": _fbn_procurement_source_rows(db, existing)}
    po_line_ids = [line.purchase_order_line_id for line in body.lines]
    po_lines = {row.id: row for row in db.scalars(select(PurchaseOrderLine).where(
        PurchaseOrderLine.id.in_(po_line_ids)
    ).order_by(PurchaseOrderLine.id).with_for_update()).all()}
    if len(po_lines) != len(set(po_line_ids)):
        raise HTTPException(status_code=422, detail="采购明细不存在")
    planned_additions: dict[int, int] = {}
    received_additions: dict[int, int] = {}
    for item in body.lines:
        plan_line = plan_lines.get(item.inbound_plan_line_id)
        po_line = po_lines[item.purchase_order_line_id]
        if plan_line is None:
            raise HTTPException(status_code=422, detail="入仓明细不属于当前计划")
        if plan_line.product_id != po_line.product_id:
            raise HTTPException(status_code=422, detail="入仓明细与采购明细的 SKU 不一致")
        order = db.get(PurchaseOrder, po_line.purchase_order_id)
        if order is None or order.status not in ("partially_received", "received"):
            raise HTTPException(status_code=409, detail="采购单必须至少部分收货后才能关联 FBN 入仓来源")
        planned_additions[plan_line.id] = planned_additions.get(plan_line.id, 0) + item.quantity
        received_additions[po_line.id] = received_additions.get(po_line.id, 0) + item.quantity
    for plan_line_id, quantity in planned_additions.items():
        already = int(db.scalar(select(func.coalesce(func.sum(FbnInboundPlanProcurementSource.quantity), 0))
            .where(FbnInboundPlanProcurementSource.plan_line_id == plan_line_id)) or 0)
        if already + quantity > plan_lines[plan_line_id].quantity:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_PROCUREMENT_SOURCE_EXCEEDS_PLAN_QUANTITY",
                "inbound_plan_line_id": plan_line_id,
                "planned_quantity": plan_lines[plan_line_id].quantity,
                "already_mapped_quantity": already, "requested_quantity": quantity
            })
    for po_line_id, quantity in received_additions.items():
        po_line = po_lines[po_line_id]
        already = int(db.scalar(select(func.coalesce(func.sum(FbnInboundPlanProcurementSource.quantity), 0))
            .where(FbnInboundPlanProcurementSource.purchase_order_line_id == po_line_id)) or 0)
        if already + quantity > po_line.received_quantity:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_PROCUREMENT_SOURCE_EXCEEDS_RECEIVED_QUANTITY",
                "purchase_order_line_id": po_line_id,
                "received_quantity": po_line.received_quantity,
                "already_mapped_quantity": already, "requested_quantity": quantity
            })
    rows = [FbnInboundPlanProcurementSource(
        plan_id=plan_id, plan_line_id=item.inbound_plan_line_id,
        purchase_order_id=po_lines[item.purchase_order_line_id].purchase_order_id,
        purchase_order_line_id=item.purchase_order_line_id,
        source_ref=body.source_ref, quantity=item.quantity
    ) for item in body.lines]
    db.add_all(rows)
    audit(db, None, "fbn.procurement_sources.created", None, "recorded", {
        "plan_id": plan_id, "source_ref": body.source_ref,
        "line_count": len(rows), "total_units": sum(row.quantity for row in rows)
    })
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = db.scalars(select(FbnInboundPlanProcurementSource).where(
            FbnInboundPlanProcurementSource.plan_id == plan_id,
            FbnInboundPlanProcurementSource.source_ref == body.source_ref
        ).order_by(FbnInboundPlanProcurementSource.id)).all()
        recorded = sorted((row.plan_line_id, row.purchase_order_line_id, row.quantity) for row in winner)
        if recorded == submitted:
            response.status_code = 200
            return {"plan_id": plan_id, "source_ref": body.source_ref,
                    "already_recorded": True, "lines": _fbn_procurement_source_rows(db, winner)}
        raise HTTPException(status_code=409, detail="采购来源映射与并发记录冲突；未覆盖原始数据")
    return {"plan_id": plan_id, "source_ref": body.source_ref,
            "already_recorded": False, "lines": _fbn_procurement_source_rows(db, rows)}


@app.get("/api/v1/fbn/inbound-plans/{plan_id}/procurement-sources", dependencies=[Depends(require_admin)])
def list_fbn_procurement_sources(plan_id: int, db: Session = Depends(get_db)):
    if db.get(FbnInboundPlan, plan_id) is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    rows = db.scalars(select(FbnInboundPlanProcurementSource).where(
        FbnInboundPlanProcurementSource.plan_id == plan_id
    ).order_by(FbnInboundPlanProcurementSource.created_at, FbnInboundPlanProcurementSource.id)).all()
    return {"plan_id": plan_id, "lines": _fbn_procurement_source_rows(db, rows)}


def _fbn_procurement_source_rows(db: Session, rows: list[FbnInboundPlanProcurementSource]) -> list[dict[str, Any]]:
    result = []
    for row in rows:
        plan_line = db.get(FbnInboundPlanLine, row.plan_line_id)
        product = db.get(Product, plan_line.product_id) if plan_line else None
        order = db.get(PurchaseOrder, row.purchase_order_id)
        po_line = db.get(PurchaseOrderLine, row.purchase_order_line_id)
        supplier = db.get(Supplier, order.supplier_id) if order else None
        cost_allocations = db.execute(
            select(PurchaseOrderLandedCostAllocation, PurchaseOrderLandedCostLine)
            .join(PurchaseOrderLandedCostLine,
                  PurchaseOrderLandedCostLine.allocation_id == PurchaseOrderLandedCostAllocation.id)
            .where(PurchaseOrderLandedCostAllocation.purchase_order_id == row.purchase_order_id,
                   PurchaseOrderLandedCostLine.purchase_order_line_id == row.purchase_order_line_id)
            .order_by(PurchaseOrderLandedCostAllocation.created_at,
                      PurchaseOrderLandedCostAllocation.id)
        ).all()
        result.append({
            "id": row.id, "source_ref": row.source_ref,
            "inbound_plan_line_id": row.plan_line_id,
            "purchase_order_id": row.purchase_order_id,
            "purchase_order_no": order.order_no if order else None,
            "supplier_name": supplier.name if supplier else None,
            "purchase_order_line_id": row.purchase_order_line_id,
            "sku": product.sku if product else None, "quantity": row.quantity,
            "purchase_order_status": order.status if order else None,
            "ordered_quantity": po_line.quantity if po_line else None,
            "received_quantity": po_line.received_quantity if po_line else None,
            "landed_costed_quantity": po_line.landed_costed_quantity if po_line else None,
            "unlanded_received_quantity": (
                po_line.received_quantity - po_line.landed_costed_quantity if po_line else None
            ),
            # These are immutable PO-line allocations. They are exposed as source
            # evidence, not attributed to this FBN batch: a PO line may feed
            # multiple FBN plans and allocations are not batch-specific.
            "landed_cost_allocation_scope": "purchase_order_line",
            "landed_cost_allocations": [{
                "allocation_ref": allocation.allocation_ref,
                "currency": allocation.currency,
                "allocation_basis": allocation.allocation_basis,
                "quantity": allocation_line.quantity,
                "purchase_unit_cost": str(allocation_line.purchase_unit_cost),
                "allocated_shipping": str(allocation_line.allocated_shipping),
                "allocated_customs": str(allocation_line.allocated_customs),
                "allocated_handling": str(allocation_line.allocated_handling),
                "landed_total": str(allocation_line.landed_total),
                "landed_unit_cost": str(allocation_line.landed_unit_cost),
            } for allocation, allocation_line in cost_allocations],
            "created_at": row.created_at
        })
    return result


@app.get("/api/v1/fbn/inbound-plans", dependencies=[Depends(require_admin)])
def list_fbn_inbound_plans(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.scalars(select(FbnInboundPlan).order_by(FbnInboundPlan.id.desc()).limit(max(1, min(limit, 500)))).all()
    return [_fbn_plan_dict(db, row) for row in rows]


@app.get("/api/v1/fbn/inbound-plans/{plan_id}", dependencies=[Depends(require_admin)])
def get_fbn_inbound_plan(plan_id: int, db: Session = Depends(get_db)):
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    return _fbn_plan_dict(db, plan)


def _fbn_grn_batch_summary(db: Session, plan_id: int):
    plan = db.get(FbnInboundPlan, plan_id)
    plan_lines = db.scalars(select(FbnInboundPlanLine).where(
        FbnInboundPlanLine.plan_id == plan_id).order_by(FbnInboundPlanLine.product_id)).all()
    expected = {line.product_id: line.quantity for line in plan_lines}
    batches = db.scalars(select(FbnGrnBatch).where(
        FbnGrnBatch.plan_id == plan_id).order_by(FbnGrnBatch.created_at, FbnGrnBatch.id)).all()
    totals = {product_id: {"accepted_quantity": 0, "rejected_quantity": 0,
                           "unidentified_quantity": 0} for product_id in expected}
    batch_items = []
    for batch in batches:
        payload = json.loads(batch.payload_json)
        batch_items.append({
            "batch_ref": batch.batch_ref,
            "dispatch_batch_ref": batch.dispatch_batch_ref,
            "lines": payload["lines"],
            "created_at": batch.created_at,
        })
        for item in payload["lines"]:
            product_id = int(item["product_id"])
            if product_id in totals:
                for key in ("accepted_quantity", "rejected_quantity", "unidentified_quantity"):
                    totals[product_id][key] += int(item[key])
    lines = []
    for product_id, planned in expected.items():
        row = totals[product_id]
        accounted = row["accepted_quantity"] + row["rejected_quantity"] + row["unidentified_quantity"]
        product = db.get(Product, product_id)
        lines.append({
            "product_id": product_id, "sku": product.sku if product else str(product_id),
            "planned_quantity": planned, **row, "accounted_quantity": accounted,
            "remaining_quantity": planned - accounted, "complete": accounted == planned,
        })
    complete = bool(expected) and all(line["complete"] for line in lines)
    return {
        "plan_id": plan_id, "plan_no": plan.plan_no if plan else None,
        "status": plan.status if plan else None, "complete": complete,
        "append_only": True, "inventory_mutated": False,
        "totals": {
            "planned": sum(expected.values()),
            "accounted": sum(line["accounted_quantity"] for line in lines),
            "remaining": sum(line["remaining_quantity"] for line in lines),
            "accepted": sum(line["accepted_quantity"] for line in lines),
            "rejected": sum(line["rejected_quantity"] for line in lines),
            "unidentified": sum(line["unidentified_quantity"] for line in lines),
        },
        "lines": lines, "batches": batch_items,
        "data_boundary": "Operator-entered incremental GRN records; not a live Noon warehouse confirmation"
    }


@app.get("/api/v1/fbn/inbound-plans/{plan_id}/grn-batches", dependencies=[Depends(require_admin)])
def get_fbn_grn_batches(plan_id: int, db: Session = Depends(get_db)):
    if db.get(FbnInboundPlan, plan_id) is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    return _fbn_grn_batch_summary(db, plan_id)


@app.post("/api/v1/fbn/inbound-plans/{plan_id}/grn-batches", status_code=201,
          dependencies=[Depends(require_admin)])
def create_fbn_grn_batch(plan_id: int, body: FbnGrnBatchCreate,
                         response: Response, db: Session = Depends(get_db)):
    plan = db.scalar(select(FbnInboundPlan).where(
        FbnInboundPlan.id == plan_id).with_for_update())
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    submitted_ids = [line.product_id for line in body.lines]
    if len(set(submitted_ids)) != len(submitted_ids):
        raise HTTPException(status_code=422, detail="同一 GRN 批次中 SKU 不允许重复")
    payload_lines = sorted([{
        "product_id": line.product_id,
        "accepted_quantity": line.accepted_quantity,
        "rejected_quantity": line.rejected_quantity,
        "unidentified_quantity": line.unidentified_quantity,
        "notes": line.notes,
    } for line in body.lines], key=lambda item: item["product_id"])
    if any(item["accepted_quantity"] + item["rejected_quantity"] + item["unidentified_quantity"] <= 0
           for item in payload_lines):
        raise HTTPException(status_code=422, detail="GRN 批次每个 SKU 至少登记一个正数量")
    canonical_payload = {"lines": payload_lines}
    # Keep the canonical shape of historical unlinked GRN batches unchanged.
    if body.dispatch_batch_ref:
        canonical_payload["dispatch_batch_ref"] = body.dispatch_batch_ref
    canonical = json.dumps(canonical_payload, ensure_ascii=False,
                           sort_keys=True, separators=(",", ":"))
    existing = db.scalar(select(FbnGrnBatch).where(
        FbnGrnBatch.plan_id == plan_id, FbnGrnBatch.batch_ref == body.batch_ref))
    if existing is not None:
        if existing.payload_json != canonical:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_GRN_BATCH_CONFLICT",
                "message": "GRN 批次编号已用于不同内容；原始批次不可覆盖"
            })
        response.status_code = 200
        return {**_fbn_grn_batch_summary(db, plan_id), "already_recorded": True}
    if plan.status != "receiving":
        raise HTTPException(status_code=409, detail="只有 receiving 状态的入仓计划可以追加 GRN 批次")
    if db.scalar(select(FbnGrnSubmission.id).where(FbnGrnSubmission.plan_id == plan_id)):
        raise HTTPException(status_code=409, detail="该计划已使用一次性 GRN 提交，不能混用分批 GRN")
    if db.scalar(select(FbnGrnReconciliationLine.id).where(FbnGrnReconciliationLine.plan_id == plan_id)):
        raise HTTPException(status_code=409, detail="GRN 汇总明细已存在但没有可核对的批次提交，请先人工核查")
    plan_lines = db.scalars(select(FbnInboundPlanLine).where(
        FbnInboundPlanLine.plan_id == plan_id)).all()
    expected = {line.product_id: line.quantity for line in plan_lines}
    if not expected or not set(submitted_ids).issubset(expected):
        raise HTTPException(status_code=422, detail="GRN 批次只能包含入仓计划中的 SKU")
    prior = db.scalars(select(FbnGrnBatch).where(
        FbnGrnBatch.plan_id == plan_id).order_by(FbnGrnBatch.created_at, FbnGrnBatch.id)).all()
    dispatch_batches = db.scalars(select(FbnDispatchBatch).where(
        FbnDispatchBatch.plan_id == plan_id).order_by(FbnDispatchBatch.created_at, FbnDispatchBatch.id)).all()
    if dispatch_batches and not body.dispatch_batch_ref:
        raise HTTPException(status_code=409, detail="该计划存在分批承运交接；GRN 批次必须关联实际对应的交接批次")
    if body.dispatch_batch_ref and not dispatch_batches:
        raise HTTPException(status_code=409, detail="该计划没有分批承运交接记录，不能指定交接批次")
    if prior:
        linked_mode = bool(prior[0].dispatch_batch_ref)
        if any(bool(row.dispatch_batch_ref) != linked_mode for row in prior):
            raise HTTPException(status_code=409, detail="历史 GRN 批次已混合关联模式，请先人工核查")
        if linked_mode != bool(body.dispatch_batch_ref):
            raise HTTPException(status_code=409, detail="同一计划不能混用关联交接批次与未关联的 GRN 批次")
    dispatch_line_limits = None
    if body.dispatch_batch_ref:
        dispatch_batch = next((row for row in dispatch_batches
                               if row.batch_ref == body.dispatch_batch_ref), None)
        if dispatch_batch is None:
            raise HTTPException(status_code=409, detail="指定的承运交接批次不存在")
        dispatch_payload = json.loads(dispatch_batch.payload_json)
        dispatch_line_limits = {
            int(row["product_id"]): int(row["quantity"])
            for row in dispatch_payload["lines"]
        }
        if not set(submitted_ids).issubset(dispatch_line_limits):
            raise HTTPException(status_code=422, detail="GRN 批次中的 SKU 必须属于所关联的承运交接批次")
    cumulative = {product_id: {"accepted_quantity": 0, "rejected_quantity": 0,
                               "unidentified_quantity": 0} for product_id in expected}
    dispatch_cumulative = {product_id: 0 for product_id in (dispatch_line_limits or {})}
    if body.dispatch_batch_ref:
        for old_batch in prior:
            if old_batch.dispatch_batch_ref != body.dispatch_batch_ref:
                continue
            for old_line in json.loads(old_batch.payload_json)["lines"]:
                product_id = int(old_line["product_id"])
                dispatch_cumulative[product_id] += sum(
                    int(old_line[key]) for key in
                    ("accepted_quantity", "rejected_quantity", "unidentified_quantity"))

    for batch in prior:
        for item in json.loads(batch.payload_json)["lines"]:
            product_id = int(item["product_id"])
            for key in cumulative[product_id]:
                cumulative[product_id][key] += int(item[key])
    for item in payload_lines:
        product_id = int(item["product_id"])
        current_total = sum(cumulative[product_id].values())
        requested_total = item["accepted_quantity"] + item["rejected_quantity"] + item["unidentified_quantity"]
        if current_total + requested_total > expected[product_id]:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_GRN_BATCH_QUANTITY_EXCEEDED",
                "product_id": product_id, "planned_quantity": expected[product_id],
                "already_accounted": current_total, "requested": requested_total,
                "message": "该 SKU 的累计 GRN 数量不能超过入仓计划数量"
            })
        if dispatch_line_limits is not None:
            batch_requested = requested_total
            if dispatch_cumulative[product_id] + batch_requested > dispatch_line_limits[product_id]:
                raise HTTPException(status_code=409, detail={
                    "code": "FBN_GRN_DISPATCH_BATCH_QUANTITY_EXCEEDED",
                    "dispatch_batch_ref": body.dispatch_batch_ref,
                    "product_id": product_id,
                    "dispatched_quantity": dispatch_line_limits[product_id],
                    "already_received_for_dispatch_batch": dispatch_cumulative[product_id],
                    "requested": batch_requested,
                    "message": "关联交接批次的同一 SKU 累计 GRN 数量不能超过该批次实际交接数量"
                })
            dispatch_cumulative[product_id] += batch_requested
        for key in cumulative[product_id]:
            cumulative[product_id][key] += int(item[key])
    record = FbnGrnBatch(plan_id=plan_id, batch_ref=body.batch_ref,
                          dispatch_batch_ref=body.dispatch_batch_ref, payload_json=canonical)
    db.add(record)
    audit(db, None, "fbn.grn_batch.recorded", plan.status, plan.status, {
        "plan_id": plan_id, "plan_no": plan.plan_no, "batch_ref": body.batch_ref,
        "dispatch_batch_ref": body.dispatch_batch_ref,
        "line_count": len(payload_lines),
        "accounted_units": sum(item["accepted_quantity"] + item["rejected_quantity"] + item["unidentified_quantity"]
                               for item in payload_lines)
    })
    complete = all(sum(cumulative[product_id].values()) == expected[product_id]
                   for product_id in expected)
    if complete:
        aggregate_lines = []
        final_payload_lines = []
        for product_id in sorted(expected):
            row = cumulative[product_id]
            final_payload_lines.append({
                "product_id": product_id, **row, "notes": "Aggregated from immutable GRN batches"
            })
            aggregate_lines.append(FbnGrnReconciliationLine(
                plan_id=plan_id, product_id=product_id, planned_quantity=expected[product_id],
                accepted_quantity=row["accepted_quantity"], rejected_quantity=row["rejected_quantity"],
                unidentified_quantity=row["unidentified_quantity"],
                notes="Aggregated from immutable GRN batches"
            ))
        aggregate_payload = json.dumps({"lines": final_payload_lines}, ensure_ascii=False,
                                       sort_keys=True, separators=(",", ":"))
        db.add(FbnGrnSubmission(plan_id=plan_id, payload_json=aggregate_payload))
        db.add_all(aggregate_lines)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = db.scalar(select(FbnGrnBatch).where(
            FbnGrnBatch.plan_id == plan_id, FbnGrnBatch.batch_ref == body.batch_ref))
        if winner is not None and winner.payload_json == canonical:
            response.status_code = 200
            return {**_fbn_grn_batch_summary(db, plan_id), "already_recorded": True}
        raise HTTPException(status_code=409, detail={
            "code": "FBN_GRN_BATCH_CONFLICT",
            "message": "GRN 批次并发写入冲突；请刷新批次记录后重试"
        })
    return {**_fbn_grn_batch_summary(db, plan_id), "already_recorded": False}


@app.post("/api/v1/fbn/inbound-plans/{plan_id}/grn-reconciliation", status_code=201, dependencies=[Depends(require_admin)])
def create_fbn_grn_reconciliation(plan_id: int, body: FbnGrnReconciliationCreate, response: Response, db: Session = Depends(get_db)):
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    canonical_payload = json.dumps({
        "lines": sorted([{
            "product_id": line.product_id,
            "accepted_quantity": line.accepted_quantity,
            "rejected_quantity": line.rejected_quantity,
            "unidentified_quantity": line.unidentified_quantity,
            "notes": line.notes,
        } for line in body.lines], key=lambda item: item["product_id"])
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    existing_submission = db.scalar(select(FbnGrnSubmission).where(FbnGrnSubmission.plan_id == plan_id))
    if existing_submission is not None:
        if existing_submission.payload_json != canonical_payload:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_GRN_SUBMISSION_CONFLICT",
                "message": "该入仓计划已提交不同内容的 GRN；原始提交不可覆盖"
            })
        response.status_code = 200
        result = get_fbn_grn_reconciliation(plan_id, db)
        result["already_recorded"] = True
        return result
    if plan.status != "receiving":
        raise HTTPException(status_code=409, detail="只有 receiving 状态的入仓计划可以登记 GRN 对账")
    if db.scalar(select(FbnGrnBatch.id).where(FbnGrnBatch.plan_id == plan_id)):
        raise HTTPException(status_code=409, detail="该计划已使用分批 GRN，不能再提交一次性 GRN")
    if db.scalar(select(FbnGrnReconciliationLine.id).where(FbnGrnReconciliationLine.plan_id == plan_id)):
        raise HTTPException(status_code=409, detail="GRN 对账明细已存在但缺少原始提交记录，请先人工核查")
    plan_lines = db.scalars(select(FbnInboundPlanLine).where(
        FbnInboundPlanLine.plan_id == plan_id)).all()
    expected = {line.product_id: line.quantity for line in plan_lines}
    submitted = [line.product_id for line in body.lines]
    if len(set(submitted)) != len(submitted) or set(submitted) != set(expected):
        raise HTTPException(status_code=422, detail="GRN 对账必须且只能包含入仓计划中的每个 SKU 一次")
    records = []
    for line in body.lines:
        planned = expected[line.product_id]
        accounted = line.accepted_quantity + line.rejected_quantity + line.unidentified_quantity
        if accounted != planned:
            raise HTTPException(status_code=422, detail=f"商品 {line.product_id} 的接收、拒收及未识别数量之和必须等于计划数量 {planned}")
        records.append(FbnGrnReconciliationLine(
            plan_id=plan_id, product_id=line.product_id, planned_quantity=planned,
            accepted_quantity=line.accepted_quantity, rejected_quantity=line.rejected_quantity,
            unidentified_quantity=line.unidentified_quantity, notes=line.notes
        ))
    db.add(FbnGrnSubmission(plan_id=plan_id, payload_json=canonical_payload))
    db.add_all(records)
    audit(db, None, "fbn.grn_reconciliation.created", "receiving", "receiving", {
        "plan_id": plan_id, "plan_no": plan.plan_no, "line_count": len(records),
        "accepted_units": sum(row.accepted_quantity for row in records),
        "rejected_units": sum(row.rejected_quantity for row in records),
        "unidentified_units": sum(row.unidentified_quantity for row in records)
    })
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_submission = db.scalar(select(FbnGrnSubmission).where(FbnGrnSubmission.plan_id == plan_id))
        if existing_submission is not None and existing_submission.payload_json == canonical_payload:
            response.status_code = 200
            result = get_fbn_grn_reconciliation(plan_id, db)
            result["already_recorded"] = True
            return result
        raise HTTPException(status_code=409, detail={
            "code": "FBN_GRN_SUBMISSION_CONFLICT",
            "message": "GRN 提交与已有记录冲突；原始提交不可覆盖"
        })
    result = get_fbn_grn_reconciliation(plan_id, db)
    result["already_recorded"] = False
    return result


def _fbn_grn_sku_coverage(db: Session, plan_id: int, rows: list[FbnGrnReconciliationLine] | None = None):
    expected_quantities = {
        row.product_id: row.quantity for row in db.scalars(select(FbnInboundPlanLine).where(
            FbnInboundPlanLine.plan_id == plan_id)).all()
    }
    expected_ids = set(expected_quantities)
    if rows is None:
        rows = db.scalars(select(FbnGrnReconciliationLine).where(
            FbnGrnReconciliationLine.plan_id == plan_id)).all()
    actual_by_product = {row.product_id: row for row in rows}
    actual_ids = set(actual_by_product)
    quantity_mismatches = [{
        "product_id": product_id,
        "expected_quantity": expected_quantities[product_id],
        "grn_planned_quantity": actual_by_product[product_id].planned_quantity,
    } for product_id in sorted(expected_ids & actual_ids)
        if actual_by_product[product_id].planned_quantity != expected_quantities[product_id]]
    return {
        "complete": bool(expected_ids) and actual_ids == expected_ids and not quantity_mismatches,
        "has_rows": bool(actual_ids),
        "expected_product_ids": sorted(expected_ids),
        "missing_product_ids": sorted(expected_ids - actual_ids),
        "unexpected_product_ids": sorted(actual_ids - expected_ids),
        "planned_quantity_mismatches": quantity_mismatches,
    }


@app.get("/api/v1/fbn/inbound-plans/{plan_id}/grn-reconciliation", dependencies=[Depends(require_admin)])
def get_fbn_grn_reconciliation(plan_id: int, db: Session = Depends(get_db)):
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    rows = db.scalars(select(FbnGrnReconciliationLine).where(
        FbnGrnReconciliationLine.plan_id == plan_id).order_by(FbnGrnReconciliationLine.id)).all()
    coverage = _fbn_grn_sku_coverage(db, plan_id, rows)
    resolution_rows = db.scalars(select(FbnGrnUnidentifiedResolution).where(
        FbnGrnUnidentifiedResolution.plan_id == plan_id
    ).order_by(FbnGrnUnidentifiedResolution.created_at, FbnGrnUnidentifiedResolution.id)).all()
    resolutions_by_product: dict[int, list[FbnGrnUnidentifiedResolution]] = {}
    for resolution in resolution_rows:
        resolutions_by_product.setdefault(resolution.product_id, []).append(resolution)
    return {
        "plan_id": plan_id, "plan_no": plan.plan_no, "status": plan.status,
        **coverage,
        "totals": {
            "planned": sum(row.planned_quantity for row in rows),
            "accepted": sum(row.accepted_quantity for row in rows),
            "rejected": sum(row.rejected_quantity for row in rows),
            "unidentified": sum(row.unidentified_quantity for row in rows),
            "identified_accepted": sum(item.quantity for item in resolution_rows
                                       if item.outcome == "identified_accepted"),
            "identified_rejected": sum(item.quantity for item in resolution_rows
                                       if item.outcome == "identified_rejected"),
            "resolution_count": len(resolution_rows),
        },
        "resolution_history_is_append_only": True,
        "lines": [{
            "product_id": row.product_id, "planned_quantity": row.planned_quantity,
            "accepted_quantity": row.accepted_quantity, "rejected_quantity": row.rejected_quantity,
            "unidentified_quantity": row.unidentified_quantity, "notes": row.notes,
            "resolutions": [{
                "resolution_ref": item.resolution_ref, "outcome": item.outcome,
                "quantity": item.quantity, "notes": item.notes, "created_at": item.created_at
            } for item in resolutions_by_product.get(row.product_id, [])]
        } for row in rows]
    }


@app.get("/api/v1/fbn/inbound-plans/{plan_id}/procurement-grn-trace", dependencies=[Depends(require_admin)])
def get_fbn_procurement_grn_trace(plan_id: int, db: Session = Depends(get_db)):
    """Read-only SKU-level trace from purchase orders through FBN GRN reconciliation."""
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    plan_lines = db.scalars(select(FbnInboundPlanLine).where(
        FbnInboundPlanLine.plan_id == plan_id
    ).order_by(FbnInboundPlanLine.id)).all()
    grn_rows = db.scalars(select(FbnGrnReconciliationLine).where(
        FbnGrnReconciliationLine.plan_id == plan_id)).all()
    grn_by_product = {row.product_id: row for row in grn_rows}
    grn_submission = db.scalar(select(FbnGrnSubmission).where(
        FbnGrnSubmission.plan_id == plan_id))
    submitted_grn_by_product = {}
    if grn_submission is not None:
        for item in json.loads(grn_submission.payload_json).get("lines", []):
            submitted_grn_by_product[int(item["product_id"])] = item
    resolution_rows = db.scalars(select(FbnGrnUnidentifiedResolution).where(
        FbnGrnUnidentifiedResolution.plan_id == plan_id
    ).order_by(FbnGrnUnidentifiedResolution.created_at, FbnGrnUnidentifiedResolution.id)).all()
    resolutions_by_product: dict[int, list[FbnGrnUnidentifiedResolution]] = {}
    for resolution in resolution_rows:
        resolutions_by_product.setdefault(resolution.product_id, []).append(resolution)
    return_batches = db.scalars(select(FbnRejectedReturnSubmission).where(
        FbnRejectedReturnSubmission.plan_id == plan_id
    ).order_by(FbnRejectedReturnSubmission.created_at, FbnRejectedReturnSubmission.id)).all()
    dispatch_batches = db.scalars(select(FbnDispatchBatch).where(
        FbnDispatchBatch.plan_id == plan_id
    ).order_by(FbnDispatchBatch.created_at, FbnDispatchBatch.id)).all()
    dispatch_exceptions = db.scalars(select(FbnDispatchExceptionEvent).where(
        FbnDispatchExceptionEvent.plan_id == plan_id
    ).order_by(FbnDispatchExceptionEvent.created_at, FbnDispatchExceptionEvent.id)).all()
    grn_batches = db.scalars(select(FbnGrnBatch).where(
        FbnGrnBatch.plan_id == plan_id
    ).order_by(FbnGrnBatch.created_at, FbnGrnBatch.id)).all()
    returned_by_product: dict[int, int] = {}
    for batch in return_batches:
        for item in json.loads(batch.payload_json).get("lines", []):
            product_id = int(item["product_id"])
            returned_by_product[product_id] = returned_by_product.get(product_id, 0) + int(item["quantity"])
    trace_lines = []
    totals = {"planned_quantity": 0, "procurement_mapped_quantity": 0,
              "purchase_order_received_quantity": 0, "landed_costed_quantity": 0,
              "grn_accepted_quantity": 0, "grn_rejected_quantity": 0,
              "grn_unidentified_quantity": 0}
    reconciliation_counts = {
        "awaiting_grn": 0, "in_progress": 0, "attention": 0,
        "blocked": 0, "reconciled": 0
    }
    for plan_line in plan_lines:
        source_rows = db.scalars(select(FbnInboundPlanProcurementSource).where(
            FbnInboundPlanProcurementSource.plan_line_id == plan_line.id
        ).order_by(FbnInboundPlanProcurementSource.created_at,
                   FbnInboundPlanProcurementSource.id)).all()
        sources = _fbn_procurement_source_rows(db, source_rows)
        mapped = sum(int(row["quantity"]) for row in sources)
        # Mapping batches are additive, but the PO-line metrics are cumulative.
        # Count each underlying PO line once in this plan/SKU, even if it was
        # allocated by multiple independently recorded source references.
        unique_po_lines = {row["purchase_order_line_id"]: row for row in sources}
        received = sum(int(row["received_quantity"] or 0) for row in unique_po_lines.values())
        landed = sum(int(row["landed_costed_quantity"] or 0) for row in unique_po_lines.values())
        grn = grn_by_product.get(plan_line.product_id)
        submitted_grn = submitted_grn_by_product.get(plan_line.product_id, {})
        submitted_accepted = int(submitted_grn.get("accepted_quantity", 0))
        submitted_rejected = int(submitted_grn.get("rejected_quantity", 0))
        submitted_unidentified = int(submitted_grn.get("unidentified_quantity", 0))
        product_resolutions = resolutions_by_product.get(plan_line.product_id, [])
        identified_accepted = sum(item.quantity for item in product_resolutions
                                  if item.outcome == "identified_accepted")
        identified_rejected = sum(item.quantity for item in product_resolutions
                                  if item.outcome == "identified_rejected")
        # The reconciliation row is the current effective balance: the resolution
        # endpoint already moves quantities from unidentified into accepted/rejected.
        # Never add the append-only audit events a second time.
        accepted = int(grn.accepted_quantity) if grn else 0
        rejected = int(grn.rejected_quantity) if grn else 0
        unidentified = int(grn.unidentified_quantity) if grn else 0
        returned = returned_by_product.get(plan_line.product_id, 0)
        product = db.get(Product, plan_line.product_id)
        product_id = plan_line.product_id
        dispatch_batch_trace = []
        for batch in dispatch_batches:
            payload = json.loads(batch.payload_json)
            item = next((row for row in payload["lines"]
                         if int(row["product_id"]) == product_id), None)
            if item is not None:
                dispatch_batch_trace.append({
                    "batch_ref": batch.batch_ref,
                    "carrier_name": payload["carrier_name"],
                    "tracking_number": payload["tracking_number"],
                    "handed_over_at": payload["handed_over_at"],
                    "quantity": int(item["quantity"]),
                    "evidence_ref": payload["evidence_ref"],
                })
        dispatch_exception_trace = [{
            "exception_ref": event.exception_ref,
            "dispatch_batch_ref": event.dispatch_batch_ref,
            "exception_type": event.exception_type,
            "quantity": int(event.quantity),
            "occurred_at": event.occurred_at,
            "evidence_ref": event.evidence_ref,
            "notes": event.notes,
        } for event in dispatch_exceptions if event.product_id == product_id]
        grn_batch_trace = []
        for batch in grn_batches:
            payload = json.loads(batch.payload_json)
            item = next((row for row in payload["lines"]
                         if int(row["product_id"]) == product_id), None)
            if item is not None:
                grn_batch_trace.append({
                    "batch_ref": batch.batch_ref,
                    "dispatch_batch_ref": batch.dispatch_batch_ref,
                    "accepted_quantity": int(item["accepted_quantity"]),
                    "rejected_quantity": int(item["rejected_quantity"]),
                    "unidentified_quantity": int(item["unidentified_quantity"]),
                    "accounted_quantity": sum(int(item[key]) for key in (
                        "accepted_quantity", "rejected_quantity", "unidentified_quantity")),
                    "notes": item.get("notes"),
                })
        rejected_return_batch_trace = []
        for batch in return_batches:
            payload = json.loads(batch.payload_json)
            item = next((row for row in payload["lines"]
                         if int(row["product_id"]) == product_id), None)
            if item is not None:
                rejected_return_batch_trace.append({
                    "return_ref": batch.return_ref,
                    "grn_batch_ref": batch.grn_batch_ref,
                    "returned_quantity": int(item["quantity"]),
                    "created_at": batch.created_at,
                })
        accounted = accepted + rejected + unidentified
        grn_status = (
            "not_recorded" if grn is None else
            "balanced" if accounted == plan_line.quantity else
            "under_accounted" if accounted < plan_line.quantity else
            "over_accounted"
        )
        risk_flags = []
        if mapped < plan_line.quantity:
            risk_flags.append("procurement_mapping_incomplete")
        elif mapped > plan_line.quantity:
            risk_flags.append("procurement_mapping_over_mapped")
        if grn is None:
            risk_flags.append("grn_not_recorded")
        elif grn_status == "under_accounted":
            risk_flags.append("grn_quantity_under_accounted")
        elif grn_status == "over_accounted":
            risk_flags.append("grn_quantity_over_accounted")
        if unidentified > 0:
            risk_flags.append("grn_unidentified_pending")
        if returned < rejected:
            risk_flags.append("grn_rejected_return_pending")
        if grn is None and mapped == plan_line.quantity:
            line_status = "awaiting_grn"
        elif "procurement_mapping_over_mapped" in risk_flags or "grn_quantity_over_accounted" in risk_flags:
            line_status = "blocked"
        elif risk_flags:
            line_status = "attention"
        elif mapped == plan_line.quantity and grn_status == "balanced":
            line_status = "reconciled"
        else:
            line_status = "in_progress"
        reconciliation_counts[line_status] += 1
        totals["planned_quantity"] += plan_line.quantity
        totals["procurement_mapped_quantity"] += mapped
        totals["purchase_order_received_quantity"] += received
        totals["landed_costed_quantity"] += landed
        totals["grn_accepted_quantity"] += accepted
        totals["grn_rejected_quantity"] += rejected
        totals["grn_unidentified_quantity"] += unidentified
        trace_lines.append({
            "plan_line_id": plan_line.id, "product_id": plan_line.product_id,
            "sku": product.sku if product else None, "planned_quantity": plan_line.quantity,
            "procurement_mapped_quantity": mapped,
            "procurement_unmapped_quantity": max(0, plan_line.quantity - mapped),
            "procurement_mapping_status": "complete" if mapped == plan_line.quantity else (
                "over_mapped" if mapped > plan_line.quantity else "incomplete"),
            "purchase_order_received_quantity": received, "landed_costed_quantity": landed,
            "received_not_landed_costed_quantity": max(0, received - landed),
            "grn_recorded": grn is not None,
            "grn_accepted_quantity": accepted,
            "grn_rejected_quantity": rejected,
            "grn_unidentified_quantity": unidentified,
            "grn_submitted_accepted_quantity": submitted_accepted,
            "grn_submitted_rejected_quantity": submitted_rejected,
            "grn_submitted_unidentified_quantity": submitted_unidentified,
            "grn_identified_accepted_quantity": identified_accepted,
            "grn_identified_rejected_quantity": identified_rejected,
            "grn_rejected_returned_quantity": returned,
            "grn_rejected_quantity_not_yet_returned": max(0, rejected - returned),
            "grn_accounted_quantity": accounted,
            "grn_reconciliation_status": grn_status,
            "reconciliation_status": line_status,
            "risk_flags": risk_flags,
            "grn_resolution_refs": [item.resolution_ref for item in product_resolutions],
            "grn_rejected_return_refs": [batch.return_ref for batch in return_batches
                if any(int(line["product_id"]) == plan_line.product_id
                       for line in json.loads(batch.payload_json).get("lines", []))],
            "fbn_dispatch_batches": dispatch_batch_trace,
            "fbn_dispatch_exceptions": dispatch_exception_trace,
            "fbn_grn_batches": grn_batch_trace,
            "fbn_rejected_return_batches": rejected_return_batch_trace,
            "grn_quantity_matches_plan": grn is not None and grn.planned_quantity == plan_line.quantity,
            "procurement_sources": sources,
        })
    procurement_counts = {
        "complete_lines": sum(1 for row in trace_lines if row["procurement_mapping_status"] == "complete"),
        "partial_lines": sum(1 for row in trace_lines if row["procurement_mapped_quantity"] > 0
                             and row["procurement_mapping_status"] == "incomplete"),
        "unmapped_lines": sum(1 for row in trace_lines if row["procurement_mapped_quantity"] == 0),
        "over_mapped_lines": sum(1 for row in trace_lines if row["procurement_mapping_status"] == "over_mapped"),
    }
    procurement_unmapped = sum(row["procurement_unmapped_quantity"] for row in trace_lines)
    procurement_summary = {
        "line_count": len(trace_lines),
        **procurement_counts,
        "planned_quantity": totals["planned_quantity"],
        "mapped_quantity": totals["procurement_mapped_quantity"],
        "unmapped_quantity": procurement_unmapped,
        "status": (
            "not_applicable" if not trace_lines else
            "blocked" if procurement_counts["over_mapped_lines"] else
            "incomplete" if procurement_unmapped else "complete"
        ),
        "scope": "inbound_plan_lines",
        "boundary": "Internal PO-to-FBN traceability only; not proof of supplier payment, export clearance, carrier handover, or Noon warehouse receipt."
    }
    return {
        "plan_id": plan.id, "plan_no": plan.plan_no, "country": plan.country,
        "status": plan.status, "lines": trace_lines, "totals": totals,
        "procurement_summary": procurement_summary,
        "reconciliation_summary": {
            "line_count": len(trace_lines),
            "awaiting_grn": reconciliation_counts["awaiting_grn"],
            "in_progress": reconciliation_counts["in_progress"],
            "attention": reconciliation_counts["attention"],
            "blocked": reconciliation_counts["blocked"],
            "reconciled": reconciliation_counts["reconciled"],
            "scope": "inbound_plan_lines",
        },
        "source_is_read_only": True,
        "quantity_semantics": {
            "procurement_mapped_quantity": "采购订单行分配到该 FBN 入仓计划的数量，不代表已收货",
            "purchase_order_received_quantity": "关联采购订单行累计收货量，计划内同一采购行只统计一次；非该计划独占数量",
            "landed_costed_quantity": "关联采购订单行累计成本分摊数量，计划内同一采购行只统计一次；非该计划独占数量",
            "grn_accounted_quantity": "扣除已识别数量后的有效接收、拒收及未识别数量之和",
            "grn_submitted_accepted_quantity": "原始 GRN 提交时登记的接收数量",
            "grn_identified_accepted_quantity": "后续未识别数量处理中确认可接收的数量",
        },
    }


@app.post("/api/v1/fbn/inbound-plans/{plan_id}/grn-unidentified-resolutions",
            dependencies=[Depends(require_admin)])
def resolve_fbn_grn_unidentified(plan_id: int, body: FbnGrnUnidentifiedResolutionInput,
                                 db: Session = Depends(get_db)):
    plan = db.scalar(select(FbnInboundPlan).where(
        FbnInboundPlan.id == plan_id).with_for_update())
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    if plan.status not in ("receiving", "grn_completed"):
        raise HTTPException(status_code=409, detail="只有 receiving/grn_completed 状态可以处理未识别数量")
    row = db.scalar(select(FbnGrnReconciliationLine).where(
        FbnGrnReconciliationLine.plan_id == plan_id,
        FbnGrnReconciliationLine.product_id == body.product_id
    ).with_for_update())
    if row is None:
        raise HTTPException(status_code=404, detail="该商品没有对应的 GRN 对账行")
    key = f"fbn-grn-resolution:{plan_id}:{body.product_id}:{body.resolution_ref}"
    existing = db.scalar(select(FbnGrnUnidentifiedResolution).where(
        FbnGrnUnidentifiedResolution.idempotency_key == key))
    if existing is not None:
        if (existing.outcome == body.outcome and existing.quantity == body.quantity
                and existing.notes == body.notes):
            return {
                "plan_id": plan_id, "product_id": body.product_id,
                "resolution_ref": body.resolution_ref, "outcome": existing.outcome,
                "quantity": existing.quantity, "already_recorded": True,
                "remaining_unidentified": row.unidentified_quantity
            }
        raise HTTPException(status_code=409, detail="处理编号已用于不同结果或数量")
    if body.quantity > row.unidentified_quantity:
        raise HTTPException(status_code=409, detail={
            "code": "FBN_GRN_RESOLUTION_EXCEEDS_UNIDENTIFIED",
            "message": "处理数量不能超过该 SKU 当前未识别数量",
            "product_id": body.product_id,
            "unidentified_quantity": row.unidentified_quantity,
            "requested": body.quantity
        })
    row.unidentified_quantity -= body.quantity
    if body.outcome == "identified_accepted":
        row.accepted_quantity += body.quantity
    else:
        row.rejected_quantity += body.quantity
    resolution = FbnGrnUnidentifiedResolution(
        plan_id=plan_id, product_id=body.product_id,
        resolution_ref=body.resolution_ref, outcome=body.outcome,
        quantity=body.quantity, idempotency_key=key, notes=body.notes
    )
    db.add(resolution)
    audit(db, None, "fbn.grn_unidentified.resolved", plan.status, plan.status, {
        "plan_id": plan_id, "plan_no": plan.plan_no, "product_id": body.product_id,
        "resolution_ref": body.resolution_ref, "outcome": body.outcome,
        "quantity": body.quantity, "remaining_unidentified": row.unidentified_quantity
    })
    db.commit()
    return {
        "plan_id": plan_id, "product_id": body.product_id,
        "resolution_ref": body.resolution_ref, "outcome": body.outcome,
        "quantity": body.quantity, "already_recorded": False,
        "accepted_quantity": row.accepted_quantity,
        "rejected_quantity": row.rejected_quantity,
        "remaining_unidentified": row.unidentified_quantity
    }


def _fbn_dispatch_handover_dict(db: Session, record: FbnDispatchHandover) -> dict[str, Any]:
    plan = db.get(FbnInboundPlan, record.plan_id)
    return {
        "id": record.id, "plan_id": record.plan_id,
        "plan_no": plan.plan_no if plan else None,
        "handover_ref": record.handover_ref,
        "carrier_name": record.carrier_name,
        "tracking_number": record.tracking_number,
        "handed_over_at": record.handed_over_at,
        "evidence_ref": record.evidence_ref,
        "manifest": json.loads(record.manifest_json),
        "notes": record.notes, "created_at": record.created_at,
        "data_boundary": "LOCALLY_RECORDED_CARRIER_HANDOVER_EVIDENCE; not Noon warehouse receipt confirmation"
    }


@app.get("/api/v1/fbn/inbound-plans/{plan_id}/seller-lab-asn", dependencies=[Depends(require_admin)])
def get_fbn_seller_lab_asn_evidence(plan_id: int, db: Session = Depends(get_db)):
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    record = db.scalar(select(FbnSellerLabAsnEvidence).where(
        FbnSellerLabAsnEvidence.plan_id == plan_id))
    if record is None:
        return {"plan_id": plan_id, "recorded": False,
                "data_boundary": "No local Seller Lab ASN evidence reference has been recorded"}
    return {
        "plan_id": plan_id, "plan_no": plan.plan_no,
        "seller_lab_asn_ref": record.seller_lab_asn_ref,
        "evidence_ref": record.evidence_ref,
        "manifest": json.loads(record.manifest_json),
        "created_at": record.created_at,
        "data_boundary": "Operator-entered Seller Lab ASN and external evidence reference; not independently verified against Noon"
    }


def _fbn_dispatch_batch_summary(db: Session, plan_id: int) -> dict[str, Any]:
    plan = db.get(FbnInboundPlan, plan_id)
    expected_lines = db.scalars(select(FbnInboundPlanLine).where(
        FbnInboundPlanLine.plan_id == plan_id).order_by(FbnInboundPlanLine.product_id)).all()
    expected = {line.product_id: line.quantity for line in expected_lines}
    batches = db.scalars(select(FbnDispatchBatch).where(
        FbnDispatchBatch.plan_id == plan_id).order_by(
            FbnDispatchBatch.created_at, FbnDispatchBatch.id)).all()
    totals = {product_id: 0 for product_id in expected}
    batch_items = []
    carriers = set()
    for batch in batches:
        payload = json.loads(batch.payload_json)
        carriers.add(payload["carrier_name"])
        batch_items.append({
            "batch_ref": batch.batch_ref, "carrier_name": payload["carrier_name"],
            "tracking_number": payload["tracking_number"],
            "handed_over_at": payload["handed_over_at"],
            "evidence_ref": payload["evidence_ref"],
            "lines": payload["lines"], "created_at": batch.created_at,
        })
        for item in payload["lines"]:
            product_id = int(item["product_id"])
            if product_id in totals:
                totals[product_id] += int(item["quantity"])
    lines = []
    for product_id, planned in expected.items():
        product = db.get(Product, product_id)
        handed = totals[product_id]
        lines.append({
            "product_id": product_id, "sku": product.sku if product else str(product_id),
            "planned_quantity": planned, "handed_over_quantity": handed,
            "remaining_quantity": planned - handed, "complete": handed == planned,
        })
    complete = bool(expected) and all(row["complete"] for row in lines)
    legacy = db.scalar(select(FbnDispatchHandover).where(
        FbnDispatchHandover.plan_id == plan_id))
    return {
        "plan_id": plan_id, "plan_no": plan.plan_no if plan else None,
        "status": plan.status if plan else None,
        "complete": complete, "legacy_handover": bool(legacy and not batches),
        "append_only": True, "inventory_mutated": False,
        "totals": {
            "planned": sum(expected.values()),
            "handed_over": sum(row["handed_over_quantity"] for row in lines),
            "remaining": sum(row["remaining_quantity"] for row in lines),
        },
        "lines": lines, "batches": batch_items,
        "data_boundary": "Operator-entered carrier handover batches; inventory is deducted only after the full plan is handed over and the plan transitions to handed_over"
    }


@app.get("/api/v1/fbn/inbound-plans/{plan_id}/dispatch-batches",
         dependencies=[Depends(require_admin)])
def get_fbn_dispatch_batches(plan_id: int, db: Session = Depends(get_db)):
    if db.get(FbnInboundPlan, plan_id) is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    return _fbn_dispatch_batch_summary(db, plan_id)


@app.post("/api/v1/fbn/inbound-plans/{plan_id}/dispatch-batches", status_code=201,
          dependencies=[Depends(require_admin)])
def create_fbn_dispatch_batch(plan_id: int, body: FbnDispatchBatchCreate,
                              response: Response, db: Session = Depends(get_db)):
    plan = db.scalar(select(FbnInboundPlan).where(
        FbnInboundPlan.id == plan_id).with_for_update())
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    submitted_ids = [line.product_id for line in body.lines]
    if len(set(submitted_ids)) != len(submitted_ids):
        raise HTTPException(status_code=422, detail="同一交接批次中 SKU 不允许重复")
    payload_lines = sorted([{"product_id": line.product_id, "quantity": line.quantity}
                            for line in body.lines], key=lambda row: row["product_id"])
    canonical_payload = {
        "batch_ref": body.batch_ref,
        "carrier_name": body.carrier_name.strip(),
        "tracking_number": body.tracking_number.strip(),
        "handed_over_at": body.handed_over_at.isoformat(),
        "evidence_ref": body.evidence_ref.strip(),
        "lines": payload_lines,
        "notes": body.notes.strip() if body.notes else None,
    }
    canonical = json.dumps(canonical_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    existing = db.scalar(select(FbnDispatchBatch).where(
        FbnDispatchBatch.plan_id == plan_id, FbnDispatchBatch.batch_ref == body.batch_ref))
    if existing is not None:
        if existing.payload_json != canonical:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_DISPATCH_BATCH_CONFLICT",
                "message": "交接批次编号已用于不同承运信息或 SKU 数量；原始批次不可覆盖"
            })
        response.status_code = 200
        return {**_fbn_dispatch_batch_summary(db, plan_id), "already_recorded": True}
    if plan.status != "seller_lab_created":
        raise HTTPException(status_code=409, detail="只有已登记 Seller Lab ASN 的计划可以追加交接批次")
    if db.scalar(select(FbnDispatchHandover.id).where(FbnDispatchHandover.plan_id == plan_id)):
        raise HTTPException(status_code=409, detail="该计划已有一次性交接凭证，不能混用分批交接")
    expected_lines = db.scalars(select(FbnInboundPlanLine).where(
        FbnInboundPlanLine.plan_id == plan_id)).all()
    expected = {line.product_id: line.quantity for line in expected_lines}
    if not expected or not set(submitted_ids).issubset(expected):
        raise HTTPException(status_code=422, detail="交接批次只能包含入仓计划中的 SKU")
    prior = db.scalars(select(FbnDispatchBatch).where(
        FbnDispatchBatch.plan_id == plan_id).order_by(
            FbnDispatchBatch.created_at, FbnDispatchBatch.id)).all()
    cumulative = {product_id: 0 for product_id in expected}
    for batch in prior:
        for item in json.loads(batch.payload_json)["lines"]:
            cumulative[int(item["product_id"])] += int(item["quantity"])
    for item in payload_lines:
        product_id = item["product_id"]
        if cumulative[product_id] + item["quantity"] > expected[product_id]:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_DISPATCH_BATCH_QUANTITY_EXCEEDED",
                "product_id": product_id, "planned_quantity": expected[product_id],
                "already_handed_over": cumulative[product_id], "requested": item["quantity"],
                "message": "同一 SKU 的累计交接数量不能超过入仓计划数量"
            })
        cumulative[product_id] += item["quantity"]
    record = FbnDispatchBatch(
        plan_id=plan_id, batch_ref=body.batch_ref,
        payload_json=canonical,
        manifest_json=json.dumps(payload_lines, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
    )
    db.add(record)
    audit(db, None, "fbn.dispatch_batch.recorded", plan.status, plan.status, {
        "plan_id": plan_id, "plan_no": plan.plan_no, "batch_ref": body.batch_ref,
        "carrier_name": body.carrier_name.strip(),
        "tracking_number": body.tracking_number.strip(),
        "line_count": len(payload_lines),
        "handed_over_units": sum(row["quantity"] for row in payload_lines),
        "evidence_ref": body.evidence_ref.strip(),
    })
    complete = all(cumulative[product_id] == expected[product_id] for product_id in expected)
    if complete:
        all_batches = prior + [record]
        payloads = [json.loads(item.payload_json) for item in all_batches]
        carrier_names = sorted({item["carrier_name"] for item in payloads})
        latest = max((datetime.fromisoformat(item["handed_over_at"]) for item in payloads))
        manifest = []
        for product_id in sorted(expected):
            product = db.get(Product, product_id)
            manifest.append({
                "product_id": product_id, "sku": product.sku if product else str(product_id),
                "planned_quantity": expected[product_id],
                "handover_quantity": expected[product_id],
            })
        aggregate_payload = json.dumps({
            "batch_refs": [item["batch_ref"] for item in payloads],
            "batch_count": len(payloads),
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        db.add(FbnDispatchHandover(
            plan_id=plan_id, handover_ref=f"BATCHED-{plan_id}",
            carrier_name=carrier_names[0] if len(carrier_names) == 1 else "Multiple carriers",
            tracking_number="MULTI-BATCH",
            handed_over_at=latest.isoformat(),
            evidence_ref=f"dispatch-batch-ledger:{plan_id}",
            manifest_json=json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            payload_json=aggregate_payload,
            notes="Aggregated from immutable incremental dispatch batches; see dispatch-batches endpoint",
        ))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = db.scalar(select(FbnDispatchBatch).where(
            FbnDispatchBatch.plan_id == plan_id, FbnDispatchBatch.batch_ref == body.batch_ref))
        if winner is not None and winner.payload_json == canonical:
            response.status_code = 200
            return {**_fbn_dispatch_batch_summary(db, plan_id), "already_recorded": True}
        raise HTTPException(status_code=409, detail={
            "code": "FBN_DISPATCH_BATCH_CONFLICT",
            "message": "并发交接批次写入冲突，请刷新批次历史后重试"
        })
    return {**_fbn_dispatch_batch_summary(db, plan_id), "already_recorded": False}


@app.post("/api/v1/fbn/inbound-plans/{plan_id}/dispatch-handover", status_code=201,
          dependencies=[Depends(require_admin)])
def create_fbn_dispatch_handover(plan_id: int, body: FbnDispatchHandoverCreate,
                                 response: Response, db: Session = Depends(get_db)):
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    if db.scalar(select(FbnDispatchBatch.id).where(FbnDispatchBatch.plan_id == plan_id)):
        raise HTTPException(status_code=409, detail="该计划已使用分批交接，不能再登记一次性交接")
    canonical = json.dumps({
        "handover_ref": body.handover_ref,
        "carrier_name": body.carrier_name.strip(),
        "tracking_number": body.tracking_number.strip(),
        "handed_over_at": body.handed_over_at.isoformat(),
        "evidence_ref": body.evidence_ref.strip(),
        "notes": body.notes.strip() if body.notes else None,
    }, sort_keys=True, separators=(",", ":"))
    existing = db.scalar(select(FbnDispatchHandover).where(
        FbnDispatchHandover.plan_id == plan_id))
    if existing is not None:
        if existing.handover_ref != body.handover_ref or existing.payload_json != canonical:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_DISPATCH_HANDOVER_CONFLICT",
                "message": "该计划已有交接凭证；不同交接信息不可覆盖原始记录"
            })
        response.status_code = 200
        return {**_fbn_dispatch_handover_dict(db, existing), "already_recorded": True}
    if plan.status != "seller_lab_created":
        raise HTTPException(status_code=409, detail="必须先登记真实 Seller Lab ASN，才能登记承运交接凭证")
    if not plan.seller_lab_asn_ref:
        raise HTTPException(status_code=409, detail="当前计划缺少 Seller Lab ASN 编号")
    lines = db.scalars(select(FbnInboundPlanLine).where(
        FbnInboundPlanLine.plan_id == plan_id).order_by(FbnInboundPlanLine.id)).all()
    if not lines:
        raise HTTPException(status_code=409, detail="空入仓计划不能登记物流交接")
    manifest = []
    for line in lines:
        product = db.get(Product, line.product_id)
        manifest.append({
            "product_id": line.product_id,
            "sku": product.sku if product else str(line.product_id),
            "planned_quantity": line.quantity,
            "handover_quantity": line.quantity,
        })
    record = FbnDispatchHandover(
        plan_id=plan_id, handover_ref=body.handover_ref,
        carrier_name=body.carrier_name.strip(),
        tracking_number=body.tracking_number.strip(),
        handed_over_at=body.handed_over_at.isoformat(),
        evidence_ref=body.evidence_ref.strip(),
        manifest_json=json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        payload_json=canonical,
        notes=body.notes.strip() if body.notes else None,
    )
    db.add(record)
    audit(db, None, "fbn.dispatch_handover.recorded", plan.status, plan.status, {
        "plan_id": plan_id, "plan_no": plan.plan_no,
        "handover_ref": body.handover_ref,
        "carrier_name": body.carrier_name.strip(),
        "tracking_number": body.tracking_number.strip(),
        "sku_count": len(manifest),
        "total_units": sum(row["handover_quantity"] for row in manifest),
        "evidence_ref": body.evidence_ref.strip()
    })
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = db.scalar(select(FbnDispatchHandover).where(
            FbnDispatchHandover.plan_id == plan_id))
        if winner is None or winner.payload_json != canonical:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_DISPATCH_HANDOVER_CONFLICT",
                "message": "并发交接登记与已有记录冲突；未覆盖原始凭证"
            })
        response.status_code = 200
        return {**_fbn_dispatch_handover_dict(db, winner), "already_recorded": True}
    return {**_fbn_dispatch_handover_dict(db, record), "already_recorded": False}


@app.get("/api/v1/fbn/inbound-plans/{plan_id}/dispatch-handover",
         dependencies=[Depends(require_admin)])
def get_fbn_dispatch_handover(plan_id: int, db: Session = Depends(get_db)):
    if db.get(FbnInboundPlan, plan_id) is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    record = db.scalar(select(FbnDispatchHandover).where(
        FbnDispatchHandover.plan_id == plan_id))
    return _fbn_dispatch_handover_dict(db, record) if record else {
        "plan_id": plan_id, "recorded": False,
        "data_boundary": "No local dispatch handover evidence has been recorded"
    }


@app.post("/api/v1/fbn/inbound-plans/{plan_id}/dispatch-exceptions", status_code=201,
          dependencies=[Depends(require_admin)])
def create_fbn_dispatch_exception(plan_id: int, body: FbnDispatchExceptionCreate,
                                  response: Response, db: Session = Depends(get_db)):
    plan = db.scalar(select(FbnInboundPlan).where(
        FbnInboundPlan.id == plan_id).with_for_update())
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    batch = None
    handover = None
    if body.dispatch_batch_ref:
        batch = db.scalar(select(FbnDispatchBatch).where(
            FbnDispatchBatch.plan_id == plan_id,
            FbnDispatchBatch.batch_ref == body.dispatch_batch_ref
        ).with_for_update())
        if batch is None:
            raise HTTPException(status_code=409, detail="指定交接批次尚未登记，不能关联运输异常")
        if plan.status not in {"seller_lab_created", "handed_over", "receiving", "grn_completed"}:
            raise HTTPException(status_code=409, detail="当前计划状态不允许登记交接批次异常")
        batch_payload = json.loads(batch.payload_json)
        manifest = [{
            "product_id": int(row["product_id"]),
            "handover_quantity": int(row["quantity"]),
        } for row in batch_payload["lines"]]
    else:
        handover = db.scalar(select(FbnDispatchHandover).where(
            FbnDispatchHandover.plan_id == plan_id).with_for_update())
        if handover is None or plan.status not in {"handed_over", "receiving", "grn_completed"}:
            raise HTTPException(status_code=409, detail="必须先登记完整承运交接，或指定已登记的交接批次，才能登记运输异常")
        manifest = json.loads(handover.manifest_json)
    canonical_payload = {
        "exception_ref": body.exception_ref,
        "product_id": body.product_id,
        "exception_type": body.exception_type,
        "quantity": body.quantity,
        "occurred_at": body.occurred_at.isoformat(),
        "evidence_ref": body.evidence_ref.strip(),
        "notes": body.notes.strip() if body.notes else None,
    }
    # Preserve the canonical payload of legacy events that predate batch linkage.
    if body.dispatch_batch_ref:
        canonical_payload["dispatch_batch_ref"] = body.dispatch_batch_ref
    canonical = json.dumps(
        canonical_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    existing = db.scalar(select(FbnDispatchExceptionEvent).where(
        FbnDispatchExceptionEvent.plan_id == plan_id,
        FbnDispatchExceptionEvent.exception_ref == body.exception_ref))
    if existing is not None:
        if existing.payload_json != canonical:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_DISPATCH_EXCEPTION_CONFLICT",
                "message": "同一异常编号已登记不同内容，原始记录不可覆盖"
            })
        response.status_code = 200
        return {**_fbn_dispatch_exception_dict(existing), "already_recorded": True}
    manifest_line = next((row for row in manifest if int(row["product_id"]) == body.product_id), None)
    if manifest_line is None:
        raise HTTPException(status_code=422, detail="异常商品不属于指定交接清单")
    if body.exception_type != "delivery_delay":
        plan_line = db.scalar(select(FbnInboundPlanLine).where(
            FbnInboundPlanLine.plan_id == plan_id,
            FbnInboundPlanLine.product_id == body.product_id))
        if plan_line is None:
            raise HTTPException(status_code=422, detail="异常商品不属于入仓计划")
        plan_reported = db.scalar(select(func.coalesce(
            func.sum(FbnDispatchExceptionEvent.quantity), 0)).where(
                FbnDispatchExceptionEvent.plan_id == plan_id,
                FbnDispatchExceptionEvent.product_id == body.product_id,
                FbnDispatchExceptionEvent.exception_type.in_(
                    ["short_shipment", "damaged_in_transit", "lost_in_transit"]))) or 0
        if plan_reported + body.quantity > plan_line.quantity:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_DISPATCH_EXCEPTION_QUANTITY_EXCEEDED",
                "message": "同一 SKU 跨所有交接批次的累计运输异常数量不能超过入仓计划数量",
                "planned_quantity": plan_line.quantity,
                "already_reported_quantity": int(plan_reported),
                "requested_quantity": body.quantity
            })
        if batch is not None:
            batch_reported = db.scalar(select(func.coalesce(
                func.sum(FbnDispatchExceptionEvent.quantity), 0)).where(
                    FbnDispatchExceptionEvent.plan_id == plan_id,
                    FbnDispatchExceptionEvent.product_id == body.product_id,
                    FbnDispatchExceptionEvent.dispatch_batch_ref == body.dispatch_batch_ref,
                    FbnDispatchExceptionEvent.exception_type.in_(
                        ["short_shipment", "damaged_in_transit", "lost_in_transit"]))) or 0
            batch_limit = int(manifest_line["handover_quantity"])
            if batch_reported + body.quantity > batch_limit:
                raise HTTPException(status_code=409, detail={
                    "code": "FBN_DISPATCH_EXCEPTION_BATCH_QUANTITY_EXCEEDED",
                    "message": "该交接批次内同一 SKU 的累计运输异常数量不能超过本批交接数量",
                    "batch_ref": body.dispatch_batch_ref,
                    "batch_quantity": batch_limit,
                    "already_reported_quantity": int(batch_reported),
                    "requested_quantity": body.quantity
                })
    product = db.get(Product, body.product_id)
    record = FbnDispatchExceptionEvent(
        plan_id=plan_id, product_id=body.product_id,
        exception_ref=body.exception_ref, dispatch_batch_ref=body.dispatch_batch_ref,
        exception_type=body.exception_type,
        quantity=body.quantity, occurred_at=body.occurred_at.isoformat(),
        evidence_ref=body.evidence_ref.strip(), payload_json=canonical,
        notes=body.notes.strip() if body.notes else None)
    db.add(record)
    audit(db, None, "fbn.dispatch_exception.recorded", plan.status, plan.status, {
        "plan_id": plan_id, "plan_no": plan.plan_no,
        "exception_ref": body.exception_ref, "product_id": body.product_id,
        "sku": product.sku if product else None,
        "dispatch_batch_ref": body.dispatch_batch_ref,
        "exception_type": body.exception_type, "quantity": body.quantity,
        "evidence_ref": body.evidence_ref.strip()
    })
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = db.scalar(select(FbnDispatchExceptionEvent).where(
            FbnDispatchExceptionEvent.plan_id == plan_id,
            FbnDispatchExceptionEvent.exception_ref == body.exception_ref))
        if winner is None or winner.payload_json != canonical:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_DISPATCH_EXCEPTION_CONFLICT",
                "message": "并发异常登记与已有记录冲突；未覆盖原始记录"
            })
        response.status_code = 200
        return {**_fbn_dispatch_exception_dict(winner), "already_recorded": True}
    return {**_fbn_dispatch_exception_dict(record), "already_recorded": False}


def _fbn_dispatch_exception_dict(record: FbnDispatchExceptionEvent) -> dict[str, Any]:
    return {
        "id": record.id, "plan_id": record.plan_id,
        "product_id": record.product_id, "exception_ref": record.exception_ref,
        "dispatch_batch_ref": record.dispatch_batch_ref,
        "exception_type": record.exception_type, "quantity": record.quantity,
        "occurred_at": record.occurred_at, "evidence_ref": record.evidence_ref,
        "notes": record.notes, "created_at": record.created_at,
        "data_boundary": "LOCALLY_RECORDED_CARRIER_EXCEPTION; not independently verified"
    }


@app.get("/api/v1/fbn/inbound-plans/{plan_id}/dispatch-exceptions",
         dependencies=[Depends(require_admin)])
def list_fbn_dispatch_exceptions(plan_id: int, db: Session = Depends(get_db)):
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    rows = db.scalars(select(FbnDispatchExceptionEvent).where(
        FbnDispatchExceptionEvent.plan_id == plan_id).order_by(
            FbnDispatchExceptionEvent.created_at, FbnDispatchExceptionEvent.id)).all()
    return {
        "plan_id": plan_id, "plan_no": plan.plan_no,
        "items": [_fbn_dispatch_exception_dict(row) for row in rows],
        "unit_exception_quantity": sum(row.quantity for row in rows
            if row.exception_type in {"short_shipment", "damaged_in_transit", "lost_in_transit"}),
        "delivery_delay_events": sum(1 for row in rows if row.exception_type == "delivery_delay"),
        "append_only": True,
        "inventory_mutated": False,
        "data_boundary": "Events are operator-entered evidence references; no carrier verification or automatic stock adjustment"
    }


def _fbn_dispatch_batch_reconciliation(db: Session, plan_id: int):
    batches = db.scalars(select(FbnDispatchBatch).where(
        FbnDispatchBatch.plan_id == plan_id).order_by(
            FbnDispatchBatch.created_at, FbnDispatchBatch.id)).all()
    exceptions = db.scalars(select(FbnDispatchExceptionEvent).where(
        FbnDispatchExceptionEvent.plan_id == plan_id)).all()
    grn_batches = db.scalars(select(FbnGrnBatch).where(
        FbnGrnBatch.plan_id == plan_id)).all()
    result = []
    for batch in batches:
        payload = json.loads(batch.payload_json)
        batch_exceptions = [row for row in exceptions
                            if row.dispatch_batch_ref == batch.batch_ref]
        batch_grn = [row for row in grn_batches
                     if row.dispatch_batch_ref == batch.batch_ref]
        exception_totals: dict[int, dict[str, int]] = {}
        grn_totals: dict[int, dict[str, int]] = {}
        for event in batch_exceptions:
            totals = exception_totals.setdefault(event.product_id, {
                "short_shipment": 0, "lost_in_transit": 0,
                "damaged_in_transit": 0, "delivery_delay_events": 0,
            })
            if event.exception_type == "delivery_delay":
                totals["delivery_delay_events"] += 1
            else:
                totals[event.exception_type] += event.quantity
        for receipt in batch_grn:
            for item in json.loads(receipt.payload_json)["lines"]:
                product_id = int(item["product_id"])
                totals = grn_totals.setdefault(product_id, {
                    "accepted_quantity": 0, "rejected_quantity": 0,
                    "unidentified_quantity": 0,
                })
                for key in totals:
                    totals[key] += int(item[key])
        lines = []
        for item in payload["lines"]:
            product_id = int(item["product_id"])
            product = db.get(Product, product_id)
            dispatched = int(item["quantity"])
            exceptions_for_sku = exception_totals.get(product_id, {})
            short_or_lost = int(exceptions_for_sku.get("short_shipment", 0)) + int(
                exceptions_for_sku.get("lost_in_transit", 0))
            damaged = int(exceptions_for_sku.get("damaged_in_transit", 0))
            expected_delivery = dispatched - short_or_lost
            grn = grn_totals.get(product_id)
            accounted = (sum(grn.values()) if grn is not None else None)
            delta = accounted - expected_delivery if accounted is not None else None
            lines.append({
                "product_id": product_id,
                "sku": product.sku if product else str(product_id),
                "dispatched_quantity": dispatched,
                "short_shipment_quantity": int(exceptions_for_sku.get("short_shipment", 0)),
                "lost_in_transit_quantity": int(exceptions_for_sku.get("lost_in_transit", 0)),
                "damaged_in_transit_quantity": damaged,
                "delivery_delay_events": int(exceptions_for_sku.get("delivery_delay_events", 0)),
                "expected_delivery_quantity": expected_delivery,
                "grn_accepted_quantity": int(grn["accepted_quantity"]) if grn else 0,
                "grn_rejected_quantity": int(grn["rejected_quantity"]) if grn else 0,
                "grn_unidentified_quantity": int(grn["unidentified_quantity"]) if grn else 0,
                "grn_accounted_quantity": accounted,
                "grn_vs_expected_delta": delta,
                "status": "awaiting_grn" if accounted is None else (
                    "matched" if delta == 0 else "variance"
                ),
            })
        result.append({
            "batch_ref": batch.batch_ref,
            "carrier_name": payload["carrier_name"],
            "tracking_number": payload["tracking_number"],
            "handed_over_at": payload["handed_over_at"],
            "evidence_ref": payload["evidence_ref"],
            "exception_event_count": len(batch_exceptions),
            "grn_batch_count": len(batch_grn),
            "lines": lines,
        })
    unallocated = [row for row in exceptions if not row.dispatch_batch_ref]
    return {
        "batches": result,
        "unallocated_exception_event_count": len(unallocated),
        "unallocated_exception_quantity": sum(
            row.quantity for row in unallocated
            if row.exception_type in {"short_shipment", "damaged_in_transit", "lost_in_transit"}
        ),
    }


@app.get("/api/v1/fbn/inbound-plans/{plan_id}/dispatch-reconciliation",
         dependencies=[Depends(require_admin)])
def get_fbn_dispatch_reconciliation(plan_id: int, db: Session = Depends(get_db)):
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    handover = db.scalar(select(FbnDispatchHandover).where(
        FbnDispatchHandover.plan_id == plan_id))
    batch_reconciliation = _fbn_dispatch_batch_reconciliation(db, plan_id)
    if handover is None:
        if not batch_reconciliation["batches"]:
            return {"plan_id": plan_id, "recorded": False, "status": "awaiting_handover"}
        return {
            "plan_id": plan_id, "plan_no": plan.plan_no, "status": plan.status,
            "recorded": True, "handover_complete": False,
            "batch_reconciliation": batch_reconciliation["batches"],
            "unallocated_exception_event_count": batch_reconciliation["unallocated_exception_event_count"],
            "unallocated_exception_quantity": batch_reconciliation["unallocated_exception_quantity"],
            "inventory_mutated": False,
            "data_boundary": "Per-batch comparison of locally recorded carrier exceptions and GRN; partial handover does not imply inventory deduction or Noon warehouse confirmation",
        }
    manifest = json.loads(handover.manifest_json)
    exceptions = db.scalars(select(FbnDispatchExceptionEvent).where(
        FbnDispatchExceptionEvent.plan_id == plan_id)).all()
    short_or_lost_by_product: dict[int, int] = {}
    damaged_by_product: dict[int, int] = {}
    for row in exceptions:
        if row.exception_type in {"short_shipment", "lost_in_transit"}:
            short_or_lost_by_product[row.product_id] = short_or_lost_by_product.get(row.product_id, 0) + row.quantity
        elif row.exception_type == "damaged_in_transit":
            # Damage does not prove non-delivery: damaged units may still be
            # included in GRN as rejected or unidentified. Keep it visible,
            # but do not subtract it from the expected delivered quantity.
            damaged_by_product[row.product_id] = damaged_by_product.get(row.product_id, 0) + row.quantity
    grn_rows = db.scalars(select(FbnGrnReconciliationLine).where(
        FbnGrnReconciliationLine.plan_id == plan_id)).all()
    grn_by_product = {row.product_id: row for row in grn_rows}
    lines = []
    for item in manifest:
        product_id = int(item["product_id"])
        short_or_lost_units = short_or_lost_by_product.get(product_id, 0)
        damaged_units = damaged_by_product.get(product_id, 0)
        expected_after_exceptions = int(item["handover_quantity"]) - short_or_lost_units
        grn = grn_by_product.get(product_id)
        accounted = (grn.accepted_quantity + grn.rejected_quantity + grn.unidentified_quantity) if grn else None
        delta = accounted - expected_after_exceptions if accounted is not None else None
        lines.append({
            **item,
            "reported_exception_quantity": short_or_lost_units + damaged_units,
            "reported_short_or_lost_quantity": short_or_lost_units,
            "reported_damaged_quantity": damaged_units,
            "expected_delivery_after_exceptions": expected_after_exceptions,
            "grn_accounted_quantity": accounted,
            "grn_vs_expected_delivery_delta": delta,
            "status": "awaiting_grn" if accounted is None else ("matched" if delta == 0 else "variance")
        })
    return {
        "plan_id": plan_id, "plan_no": plan.plan_no, "status": plan.status,
        "handover_ref": handover.handover_ref, "carrier_name": handover.carrier_name,
        "tracking_number": handover.tracking_number, "manifest": manifest,
        "exception_event_count": len(exceptions),
        "reported_exception_quantity": sum(short_or_lost_by_product.values()) + sum(damaged_by_product.values()),
        "lines": lines,
        "batch_reconciliation": batch_reconciliation["batches"],
        "unallocated_exception_event_count": batch_reconciliation["unallocated_exception_event_count"],
        "unallocated_exception_quantity": batch_reconciliation["unallocated_exception_quantity"],
        "inventory_mutated": False,
        "data_boundary": "Comparison of locally recorded carrier exceptions against GRN; discrepancies require manual evidence review and do not automatically change stock or GRN"
    }


@app.get("/api/v1/reports/fbn-dispatch-grn-reconciliation.csv",
          dependencies=[Depends(require_admin)])
def export_fbn_dispatch_grn_reconciliation_csv(
    plan_id: int | None = None, country: str | None = None,
    product_id: int | None = None, sku: str | None = None,
    db: Session = Depends(get_db)
):
    """Export one row per dispatch-batch/SKU reconciliation without mutating source ledgers."""
    for value, name in ((plan_id, "plan_id"), (product_id, "product_id")):
        if value is not None and value < 1:
            raise HTTPException(status_code=422, detail=f"{name} 必须为正整数")
    if sku is not None:
        sku = sku.strip()
        if not sku or len(sku) > 128:
            raise HTTPException(status_code=422, detail="sku 必须为 1–128 个字符")
        sku_product_id = _resolve_fbn_sku_code_product_id(db, sku)
        if sku_product_id is None:
            product_id = -1
        elif product_id is not None and product_id != sku_product_id:
            raise HTTPException(status_code=422, detail="sku 与 product_id 不匹配")
        else:
            product_id = sku_product_id
    if country is not None and country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    if plan_id is not None:
        selected = db.get(FbnInboundPlan, plan_id)
        if selected is None:
            raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
        if country is not None and selected.country != country:
            raise HTTPException(status_code=422, detail="plan_id 与 country 不匹配")
    query = select(FbnInboundPlan)
    if plan_id is not None:
        query = query.where(FbnInboundPlan.id == plan_id)
    if country is not None:
        query = query.where(FbnInboundPlan.country == country)
    plans = db.scalars(query.order_by(
        FbnInboundPlan.created_at.desc(), FbnInboundPlan.id.desc()
    )).all()
    rows = []
    columns = [
        "row_type", "plan_id", "plan_no", "country", "plan_status",
        "dispatch_batch_ref", "carrier_name", "tracking_number", "handed_over_at",
        "evidence_ref", "product_id", "sku", "dispatched_quantity",
        "short_shipment_quantity", "lost_in_transit_quantity",
        "damaged_in_transit_quantity", "delivery_delay_events",
        "expected_delivery_quantity", "grn_accepted_quantity",
        "grn_rejected_quantity", "grn_unidentified_quantity",
        "grn_accounted_quantity", "grn_vs_expected_delta", "reconciliation_status",
        "unallocated_exception_event_count", "unallocated_exception_quantity",
    ]
    for plan in plans:
        report = get_fbn_dispatch_reconciliation(plan.id, db)
        if report.get("recorded") is False:
            continue
        for batch in report.get("batch_reconciliation", []):
            for line in batch.get("lines", []):
                if product_id is not None and product_id != line["product_id"]:
                    continue
                rows.append([
                    "dispatch_batch_sku", plan.id, plan.plan_no, plan.country, plan.status,
                    batch["batch_ref"], batch["carrier_name"], batch["tracking_number"],
                    batch["handed_over_at"], batch["evidence_ref"],
                    line["product_id"], line["sku"], line["dispatched_quantity"],
                    line["short_shipment_quantity"], line["lost_in_transit_quantity"],
                    line["damaged_in_transit_quantity"], line["delivery_delay_events"],
                    line["expected_delivery_quantity"], line["grn_accepted_quantity"],
                    line["grn_rejected_quantity"], line["grn_unidentified_quantity"],
                    line["grn_accounted_quantity"], line["grn_vs_expected_delta"],
                    line["status"], "", "",
                ])
        # Legacy one-time handovers have no batch ledger; export their plan/SKU grain once.
        if not report.get("batch_reconciliation"):
            for line in report.get("lines", []):
                if product_id is not None and product_id != line["product_id"]:
                    continue
                rows.append([
                    "single_handover_sku", plan.id, plan.plan_no, plan.country, plan.status,
                    report.get("handover_ref", ""), report.get("carrier_name", ""),
                    report.get("tracking_number", ""), "", "",
                    line["product_id"], line.get("sku", ""), line["handover_quantity"],
                    line["reported_short_or_lost_quantity"], "", line["reported_damaged_quantity"], "",
                    line["expected_delivery_after_exceptions"], "", "", "",
                    line["grn_accounted_quantity"], line["grn_vs_expected_delivery_delta"],
                    line["status"], "", "",
                ])
        unallocated_query = select(FbnDispatchExceptionEvent).where(
            FbnDispatchExceptionEvent.plan_id == plan.id,
            FbnDispatchExceptionEvent.dispatch_batch_ref.is_(None),
        )
        if product_id is not None:
            unallocated_query = unallocated_query.where(
                FbnDispatchExceptionEvent.product_id == product_id
            )
        unallocated_events = db.scalars(unallocated_query).all()
        unallocated_count = len(unallocated_events)
        unallocated_quantity = sum(
            event.quantity for event in unallocated_events
            if event.exception_type in {"short_shipment", "damaged_in_transit", "lost_in_transit"}
        )
        if unallocated_count:
            rows.append([
                "unallocated_exception_summary", plan.id, plan.plan_no, plan.country,
                plan.status, "", "", "", "", "", "", "", "", "", "", "", "", "",
                "", "", "", "", "", "requires_manual_batch_linkage",
                unallocated_count, unallocated_quantity,
            ])
    return _csv_download("noon-fbn-dispatch-grn-reconciliation.csv", columns, rows)


@app.post("/api/v1/fbn/inbound-plans/{plan_id}/transition", dependencies=[Depends(require_admin)])
def transition_fbn_inbound_plan(plan_id: int, body: FbnInboundPlanTransition, db: Session = Depends(get_db)):
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    transitions = {
        "draft": {"ready_for_seller_lab", "cancelled"},
        "ready_for_seller_lab": {"seller_lab_created", "cancelled"},
        "seller_lab_created": {"handed_over"},
        "handed_over": {"receiving"},
        "receiving": {"grn_completed"},
    }
    if body.status not in transitions.get(plan.status, set()):
        raise HTTPException(status_code=409, detail=f"不允许从 {plan.status} 转换到 {body.status}")
    if body.status in ("ready_for_seller_lab", "handed_over"):
        # Local readiness reserves stock; handover consumes it. Use the same
        # deterministic product locks for both so separate plans cannot each
        # reserve the same available units in concurrent transactions.
        lines = db.scalars(select(FbnInboundPlanLine).where(
            FbnInboundPlanLine.plan_id == plan.id).order_by(FbnInboundPlanLine.product_id)).all()
        product_ids = sorted({line.product_id for line in lines})
        locked_products = db.scalars(select(Product).where(
            Product.id.in_(product_ids)).order_by(Product.id).with_for_update()).all()
        if len(locked_products) != len(product_ids):
            raise HTTPException(status_code=409, detail="入仓计划商品已变化，请刷新后重试")
    if body.status == "ready_for_seller_lab":
        readiness = _fbn_readiness_report(db, plan)
        if not readiness["ready"]:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_PLAN_NOT_READY", "message": "入仓计划未通过本地预检",
                "issues": readiness["issues"]
            })
    if body.status == "seller_lab_created":
        if not (body.seller_lab_asn_ref or "").strip():
            raise HTTPException(status_code=422, detail="登记 Seller Lab ASN 时必须填写真实 ASN 编号")
        if not (body.seller_lab_asn_evidence_ref or "").strip():
            raise HTTPException(status_code=422, detail="登记 Seller Lab ASN 时必须填写外部凭证引用（文件编号/截图存档引用）")
        asn_owner = db.scalar(select(FbnSellerLabAsnEvidence).where(
            FbnSellerLabAsnEvidence.seller_lab_asn_ref == body.seller_lab_asn_ref.strip()))
        if asn_owner is not None and asn_owner.plan_id != plan_id:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_SELLER_LAB_ASN_REF_CONFLICT",
                "message": "该 Seller Lab ASN 编号已关联其他入仓计划"
            })
    if body.status == "grn_completed":
        coverage = _fbn_grn_sku_coverage(db, plan_id)
        if not coverage["has_rows"] or not coverage["expected_product_ids"]:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_GRN_RECONCILIATION_REQUIRED",
                "message": "GRN 完成前必须登记所有 SKU 的接收、拒收和未识别数量"
            })
        if coverage["missing_product_ids"] or coverage["unexpected_product_ids"]:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_GRN_RECONCILIATION_SKU_MISMATCH",
                "message": "GRN 完成前必须逐一登记入仓计划中的全部 SKU，且不得包含计划外 SKU",
                "missing_product_ids": coverage["missing_product_ids"],
                "unexpected_product_ids": coverage["unexpected_product_ids"],
            })
        if coverage["planned_quantity_mismatches"]:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_GRN_PLANNED_QUANTITY_MISMATCH",
                "message": "GRN 对账中的计划数量必须与原入仓计划逐 SKU 完全一致",
                "mismatches": coverage["planned_quantity_mismatches"],
            })
        unidentified_count = db.scalar(select(func.coalesce(
            func.sum(FbnGrnReconciliationLine.unidentified_quantity), 0
        )).where(FbnGrnReconciliationLine.plan_id == plan_id)) or 0
        if unidentified_count:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_GRN_UNIDENTIFIED_REMAINS",
                "message": "GRN 完成前必须处理全部未识别数量",
                "unidentified_quantity": int(unidentified_count)
            })
    before = plan.status
    if body.status == "handed_over":
        handover = db.scalar(select(FbnDispatchHandover).where(
            FbnDispatchHandover.plan_id == plan_id))
        if handover is None:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_DISPATCH_HANDOVER_EVIDENCE_REQUIRED",
                "message": "确认已交仓前必须登记承运商、物流单号、交接时间及交接凭证"
            })
        for line in lines:
            on_hand = int(db.scalar(select(func.coalesce(func.sum(InventoryMovement.quantity_delta), 0))
                                    .where(InventoryMovement.product_id == line.product_id)) or 0)
            reserved_elsewhere = db.scalar(select(func.coalesce(func.sum(FbnInboundPlanLine.quantity), 0))
                .join(FbnInboundPlan, FbnInboundPlan.id == FbnInboundPlanLine.plan_id)
                .where(FbnInboundPlanLine.product_id == line.product_id,
                       FbnInboundPlan.id != plan.id,
                       FbnInboundPlan.status.in_(("ready_for_seller_lab", "seller_lab_created")))) or 0
            available = on_hand - int(reserved_elsewhere)
            if available < line.quantity:
                product = db.get(Product, line.product_id)
                sku = product.sku if product else str(line.product_id)
                raise HTTPException(status_code=409, detail={
                    "code": "FBN_HANDOVER_STOCK_CHANGED",
                    "message": "交接前库存复核未通过，不能确认已交接",
                    "sku": sku, "on_hand": on_hand,
                    "reserved_by_other_plans": int(reserved_elsewhere),
                    "available": available, "required": line.quantity
                })
    if body.status == "seller_lab_created":
        asn_lines = db.scalars(select(FbnInboundPlanLine).where(
            FbnInboundPlanLine.plan_id == plan_id).order_by(FbnInboundPlanLine.product_id)).all()
        if not asn_lines:
            raise HTTPException(status_code=409, detail="空入仓计划不能登记 Seller Lab ASN")
        manifest = []
        for line in asn_lines:
            product = db.get(Product, line.product_id)
            manifest.append({
                "product_id": line.product_id,
                "sku": product.sku if product else str(line.product_id),
                "planned_quantity": line.quantity,
            })
        asn_payload = {
            "seller_lab_asn_ref": body.seller_lab_asn_ref.strip(),
            "evidence_ref": body.seller_lab_asn_evidence_ref.strip(),
        }
        asn_canonical = json.dumps(asn_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        db.add(FbnSellerLabAsnEvidence(
            plan_id=plan_id, seller_lab_asn_ref=body.seller_lab_asn_ref.strip(),
            evidence_ref=body.seller_lab_asn_evidence_ref.strip(),
            manifest_json=json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            payload_json=asn_canonical,
        ))
        audit(db, None, "fbn.seller_lab_asn.evidence_recorded", before, before, {
            "plan_id": plan_id, "plan_no": plan.plan_no,
            "seller_lab_asn_ref": body.seller_lab_asn_ref.strip(),
            "evidence_ref": body.seller_lab_asn_evidence_ref.strip(),
            "sku_count": len(manifest),
            "total_units": sum(row["planned_quantity"] for row in manifest),
        })
    changed = db.execute(update(FbnInboundPlan).where(
        FbnInboundPlan.id == plan_id, FbnInboundPlan.status == before
    ).values(status=body.status,
             seller_lab_asn_ref=(body.seller_lab_asn_ref.strip()
                                 if body.seller_lab_asn_ref else plan.seller_lab_asn_ref),
             notes=body.notes if body.notes is not None else plan.notes))
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="入仓计划状态已变化，请刷新后重试")
    # Claim the expected status transition before inserting ledger rows. A competing
    # request for the same plan then loses the conditional update and cannot race
    # the unique idempotency key insertion.
    if body.status == "handed_over":
        for line in lines:
            db.add(InventoryMovement(
                product_id=line.product_id, quantity_delta=-line.quantity,
                movement_type="fbn_handover", reference_type="fbn_inbound_plan",
                reference_id=plan.id,
                idempotency_key=f"fbn-handover:{plan.id}:{line.product_id}",
                note=f"FBN plan {plan.plan_no} handed over to carrier/warehouse"
            ))
    audit(db, None, "fbn.inbound_plan.transitioned", before, body.status, {
        "plan_id": plan.id, "plan_no": plan.plan_no,
        "seller_lab_asn_ref": plan.seller_lab_asn_ref
    })
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail={
            "code": "FBN_TRANSITION_LEDGER_CONFLICT",
            "message": "入仓状态或凭证记录发生并发冲突，请刷新后核对原始记录"
        })
    db.refresh(plan)
    return _fbn_plan_dict(db, plan)


@app.get("/api/v1/dashboard/summary", dependencies=[Depends(require_admin)])
def dashboard_summary(db: Session = Depends(get_db)):
    product_count = db.scalar(select(func.count(Product.id))) or 0
    supplier_count = db.scalar(select(func.count(Supplier.id))) or 0
    task_pending = db.scalar(select(func.count(Task.id)).where(Task.status == "pending")) or 0
    task_approved = db.scalar(select(func.count(Task.id)).where(Task.status == "approved")) or 0
    po_open = db.scalar(select(func.count(PurchaseOrder.id)).where(
        PurchaseOrder.status.in_(["draft", "approved", "partially_received"]))) or 0
    fbn_open = db.scalar(select(func.count(FbnInboundPlan.id)).where(
        FbnInboundPlan.status.notin_(["grn_completed", "cancelled"]))) or 0
    inventory_units = db.scalar(select(func.coalesce(func.sum(InventoryMovement.quantity_delta), 0))) or 0
    return {
        "market_priority": ["sa", "ae"],
        "modules": {"products": product_count, "suppliers": supplier_count,
                    "pending_tasks": task_pending, "approved_tasks": task_approved,
                    "open_purchase_orders": po_open, "open_fbn_plans": fbn_open,
                    "local_inventory_units_net": int(inventory_units)},
        "noon_integration": credential_status(),
        "live_order_sync": False,
        "live_order_sync_note": "订单 API 尚未接入；当前数字仅反映本地采购、库存和任务记录。",
        "generated_at": datetime.now(timezone.utc).isoformat()
    }


# CSV exports for reconciliation and offline bookkeeping. All exports are read-only.
def _csv_download(filename: str, columns: list[str], rows: list[list[Any]]) -> Response:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(columns)
    writer.writerows(rows)
    return Response(
        content="\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


@app.get("/api/v1/reports/products.csv", dependencies=[Depends(require_admin)])
def export_products_csv(db: Session = Depends(get_db)):
    products = db.scalars(select(Product).order_by(Product.sku)).all()
    rows = [[p.sku, p.name, p.category, p.material, p.size, p.color_or_pattern, p.pbarcode,
             p.length_cm, p.width_cm, p.height_cm, p.weight_kg, p.status] for p in products]
    return _csv_download("noon-products.csv", [
        "partner_sku", "name", "category", "material", "size", "color_or_pattern",
        "pbarcode", "length_cm", "width_cm", "height_cm", "weight_kg", "local_status"
    ], rows)


@app.get("/api/v1/reports/purchase-orders.csv", dependencies=[Depends(require_admin)])
def export_purchase_orders_csv(db: Session = Depends(get_db)):
    orders = db.scalars(select(PurchaseOrder).order_by(PurchaseOrder.created_at.desc())).all()
    rows = []
    for order in orders:
        supplier = db.get(Supplier, order.supplier_id)
        lines = db.scalars(select(PurchaseOrderLine).where(
            PurchaseOrderLine.purchase_order_id == order.id).order_by(PurchaseOrderLine.id)).all()
        for line in lines:
            product = db.get(Product, line.product_id)
            rows.append([order.order_no, order.status, supplier.name if supplier else "",
                         order.currency, product.sku if product else "", line.quantity,
                         line.received_quantity, line.quantity - line.received_quantity,
                         str(line.unit_cost), str(line.unit_cost * line.received_quantity),
                         str(line.unit_cost * (line.quantity - line.received_quantity)),
                         str(order.total_amount), order.created_at])
    return _csv_download("noon-purchase-orders.csv", [
        "order_no", "status", "supplier", "currency", "sku", "quantity",
        "received_quantity", "remaining_quantity", "unit_cost", "received_value",
        "remaining_value", "order_total", "created_at"
    ], rows)


@app.get("/api/v1/fbn/inbound-plans/{plan_id}/rejected-returns", dependencies=[Depends(require_admin)])
def list_fbn_rejected_returns(plan_id: int, db: Session = Depends(get_db)):
    plan = db.get(FbnInboundPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
    batches = db.scalars(select(FbnRejectedReturnSubmission).where(
        FbnRejectedReturnSubmission.plan_id == plan_id
    ).order_by(FbnRejectedReturnSubmission.created_at.desc(),
               FbnRejectedReturnSubmission.id.desc())).all()
    result = []
    for batch in batches:
        payload = json.loads(batch.payload_json)
        lines = []
        for item in payload["lines"]:
            product = db.get(Product, item["product_id"])
            lines.append({
                "product_id": item["product_id"],
                "sku": product.sku if product else None,
                "product_name": product.name if product else None,
                "quantity": item["quantity"]
            })
        result.append({
            "id": batch.id, "plan_id": plan.id, "plan_no": plan.plan_no,
            "country": plan.country, "return_ref": batch.return_ref,
            "grn_batch_ref": batch.grn_batch_ref,
            "created_at": batch.created_at, "lines": lines,
            "total_units": sum(item["quantity"] for item in lines)
        })
    return result


@app.get("/api/v1/reports/fbn-rejected-returns.csv", dependencies=[Depends(require_admin)])
def export_fbn_rejected_returns_csv(country: str | None = None, plan_id: int | None = None,
                                    db: Session = Depends(get_db)):
    if country is not None and country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    if plan_id is not None and plan_id < 1:
        raise HTTPException(status_code=422, detail="plan_id 必须为正整数")
    query = select(FbnRejectedReturnSubmission).join(
        FbnInboundPlan, FbnInboundPlan.id == FbnRejectedReturnSubmission.plan_id
    )
    if country is not None:
        query = query.where(FbnInboundPlan.country == country)
    if plan_id is not None:
        query = query.where(FbnRejectedReturnSubmission.plan_id == plan_id)
    batches = db.scalars(query.order_by(FbnRejectedReturnSubmission.created_at.desc(),
        FbnRejectedReturnSubmission.id.desc())).all()
    rows = []
    for batch in batches:
        plan = db.get(FbnInboundPlan, batch.plan_id)
        for item in json.loads(batch.payload_json)["lines"]:
            product = db.get(Product, item["product_id"])
            rows.append([
                plan.plan_no if plan else "", plan.country if plan else "",
                batch.return_ref, batch.grn_batch_ref or "", batch.created_at,
                product.sku if product else str(item["product_id"]),
                product.name if product else "", item["quantity"]
            ])
    return _csv_download("noon-fbn-rejected-returns.csv", [
        "plan_no", "country", "return_ref", "grn_batch_ref", "created_at", "sku", "product_name", "returned_quantity"
    ], rows)

@app.get("/api/v1/reports/fbn-warehouse-snapshots.csv", dependencies=[Depends(require_admin)])
def export_fbn_warehouse_snapshots_csv(country: str | None = None, db: Session = Depends(get_db)):
    if country is not None and country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    query = select(FbnWarehouseSnapshot)
    if country is not None:
        query = query.where(FbnWarehouseSnapshot.country == country)
    snapshots = db.scalars(query.order_by(
        FbnWarehouseSnapshot.country, FbnWarehouseSnapshot.as_of, FbnWarehouseSnapshot.id
    )).all()
    rows = []
    for snapshot in snapshots:
        delta = _fbn_snapshot_delta(db, snapshot)
        delta_by_product = {item["product_id"]: item for item in delta["deltas"]}
        current_lines = db.scalars(select(FbnWarehouseSnapshotLine).where(
            FbnWarehouseSnapshotLine.snapshot_id == snapshot.id
        ).order_by(FbnWarehouseSnapshotLine.product_id)).all()
        current_by_product = {line.product_id: line for line in current_lines}
        previous_id = delta["previous_snapshot"]["id"] if delta["previous_snapshot"] else None
        previous_lines = db.scalars(select(FbnWarehouseSnapshotLine).where(
            FbnWarehouseSnapshotLine.snapshot_id == previous_id
        )).all() if previous_id is not None else []
        previous_by_product = {line.product_id: line for line in previous_lines}
        product_ids = sorted(set(current_by_product) | set(previous_by_product))
        for product_id in product_ids:
            current = current_by_product.get(product_id)
            comparison = delta_by_product.get(product_id)
            product = db.get(Product, product_id)
            if current is not None and comparison is not None:
                comparison_status = "compared"
            elif current is not None:
                comparison_status = "new_in_snapshot_or_no_prior_row"
            else:
                comparison_status = "not_listed_in_current_snapshot"
            rows.append([
                snapshot.snapshot_ref, snapshot.country, snapshot.as_of, snapshot.source_ref,
                delta["previous_snapshot"]["snapshot_ref"] if delta["previous_snapshot"] else "",
                product.sku if product else str(product_id),
                current.on_hand_quantity if current else "",
                current.reserved_quantity if current else "",
                current.damaged_quantity if current else "",
                current.inbound_quantity if current else "",
                comparison["on_hand_delta"] if comparison else "",
                comparison["reserved_delta"] if comparison else "",
                comparison["damaged_delta"] if comparison else "",
                comparison["inbound_delta"] if comparison else "",
                comparison_status
            ])
    return _csv_download("noon-fbn-warehouse-snapshots.csv", [
        "snapshot_ref", "country", "as_of_utc", "source_ref", "previous_snapshot_ref",
        "sku", "on_hand_quantity", "reserved_quantity", "damaged_quantity", "inbound_quantity",
        "on_hand_delta", "reserved_delta", "damaged_delta", "inbound_delta", "comparison_status"
    ], rows)

@app.get("/api/v1/reports/fbn-grn-reconciliation.csv", dependencies=[Depends(require_admin)])
def export_fbn_grn_reconciliation_csv(
    plan_id: int | None = None, country: str | None = None, db: Session = Depends(get_db)
):
    if plan_id is not None and plan_id < 1:
        raise HTTPException(status_code=422, detail="plan_id 必须为正整数")
    if country is not None and country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    query = select(FbnInboundPlan)
    if plan_id is not None:
        plan = db.get(FbnInboundPlan, plan_id)
        if plan is None:
            raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
        if country is not None and plan.country != country:
            raise HTTPException(status_code=422, detail="plan_id 与 country 不匹配")
        query = query.where(FbnInboundPlan.id == plan_id)
    if country is not None:
        query = query.where(FbnInboundPlan.country == country)
    plans = db.scalars(query.order_by(
        FbnInboundPlan.created_at.desc(), FbnInboundPlan.id.desc()
    )).all()
    rows = []
    for plan in plans:
        plan_lines = db.scalars(select(FbnInboundPlanLine).where(
            FbnInboundPlanLine.plan_id == plan.id).order_by(FbnInboundPlanLine.id)).all()
        reconciliations = db.scalars(select(FbnGrnReconciliationLine).where(
            FbnGrnReconciliationLine.plan_id == plan.id)).all()
        by_product = {row.product_id: row for row in reconciliations}
        grn_submission = db.scalar(select(FbnGrnSubmission).where(
            FbnGrnSubmission.plan_id == plan.id
        ))
        submitted_grn_by_product = {
            int(item["product_id"]): item
            for item in (json.loads(grn_submission.payload_json).get("lines", [])
                         if grn_submission else [])
        }
        resolutions = db.scalars(select(FbnGrnUnidentifiedResolution).where(
            FbnGrnUnidentifiedResolution.plan_id == plan.id
        ).order_by(FbnGrnUnidentifiedResolution.created_at, FbnGrnUnidentifiedResolution.id)).all()
        resolutions_by_product: dict[int, list[FbnGrnUnidentifiedResolution]] = {}
        for item in resolutions:
            resolutions_by_product.setdefault(item.product_id, []).append(item)
        returned_by_product: dict[int, int] = {}
        return_refs_by_product: dict[int, list[str]] = {}
        return_batches = db.scalars(select(FbnRejectedReturnSubmission).where(
            FbnRejectedReturnSubmission.plan_id == plan.id
        ).order_by(FbnRejectedReturnSubmission.created_at, FbnRejectedReturnSubmission.id)).all()
        for batch in return_batches:
            for item in json.loads(batch.payload_json).get("lines", []):
                product_id = int(item["product_id"])
                returned_by_product[product_id] = returned_by_product.get(product_id, 0) + int(item["quantity"])
                return_refs_by_product.setdefault(product_id, []).append(batch.return_ref)
        for line in plan_lines:
            product = db.get(Product, line.product_id)
            reconciliation = by_product.get(line.product_id)
            product_resolutions = resolutions_by_product.get(line.product_id, [])
            accepted_resolved = sum(item.quantity for item in product_resolutions
                                    if item.outcome == "identified_accepted")
            rejected_resolved = sum(item.quantity for item in product_resolutions
                                    if item.outcome == "identified_rejected")
            returned = returned_by_product.get(line.product_id, 0)
            rejected = reconciliation.rejected_quantity if reconciliation else ""
            unidentified = reconciliation.unidentified_quantity if reconciliation else ""
            rows.append([
                plan.plan_no, plan.country, plan.status, plan.seller_lab_asn_ref or "",
                product.sku if product else str(line.product_id), line.quantity,
                reconciliation.accepted_quantity if reconciliation else "",
                rejected, unidentified,
                (reconciliation.notes or "") if reconciliation else "",
                reconciliation.created_at if reconciliation else "",
                accepted_resolved if reconciliation else "",
                rejected_resolved if reconciliation else "",
                ";".join(item.resolution_ref for item in product_resolutions),
                returned if reconciliation else "",
                max(int(rejected) - returned, 0) if reconciliation else "",
                unidentified if reconciliation else "",
                ";".join(return_refs_by_product.get(line.product_id, [])),
                submitted_grn_by_product.get(line.product_id, {}).get("accepted_quantity", ""),
                submitted_grn_by_product.get(line.product_id, {}).get("rejected_quantity", ""),
                submitted_grn_by_product.get(line.product_id, {}).get("unidentified_quantity", "")
            ])
    return _csv_download("noon-fbn-grn-reconciliation.csv", [
        "plan_no", "country", "internal_status", "seller_lab_asn_ref", "sku",
        "planned_quantity", "accepted_quantity", "rejected_quantity",
        "unidentified_quantity", "grn_notes", "reconciled_at",
        "identified_accepted_quantity", "identified_rejected_quantity",
        "resolution_refs", "rejected_returned_quantity",
        "rejected_quantity_not_yet_returned", "unidentified_quantity_remaining",
        "rejected_return_refs", "submitted_accepted_quantity", "submitted_rejected_quantity",
        "submitted_unidentified_quantity"
    ], rows)

@app.get("/api/v1/reports/purchase-order-landed-costs.csv", dependencies=[Depends(require_admin)])
def export_purchase_order_landed_costs_csv(
    purchase_order_id: int | None = None, product_id: int | None = None,
    db: Session = Depends(get_db)
):
    if purchase_order_id is not None and purchase_order_id < 1:
        raise HTTPException(status_code=422, detail="purchase_order_id 必须为正整数")
    if product_id is not None and product_id < 1:
        raise HTTPException(status_code=422, detail="product_id 必须为正整数")
    query = (select(PurchaseOrderLandedCostAllocation, PurchaseOrderLandedCostLine,
                    PurchaseOrder, Product)
             .join(PurchaseOrderLandedCostLine,
                   PurchaseOrderLandedCostLine.allocation_id == PurchaseOrderLandedCostAllocation.id)
             .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderLandedCostAllocation.purchase_order_id)
             .join(Product, Product.id == PurchaseOrderLandedCostLine.product_id)
             .order_by(PurchaseOrderLandedCostAllocation.created_at,
                       PurchaseOrderLandedCostAllocation.id,
                       PurchaseOrderLandedCostLine.id))
    if purchase_order_id is not None:
        query = query.where(PurchaseOrderLandedCostAllocation.purchase_order_id == purchase_order_id)
        if db.get(PurchaseOrder, purchase_order_id) is None:
            raise HTTPException(status_code=404, detail="采购单不存在")
    if product_id is not None:
        if db.get(Product, product_id) is None:
            raise HTTPException(status_code=404, detail="商品不存在")
        query = query.where(PurchaseOrderLandedCostLine.product_id == product_id)
    records = db.execute(query).all()
    rows = [[
        order.order_no, allocation.allocation_ref, allocation.created_at,
        allocation.currency, allocation.allocation_basis, product.sku,
        line.quantity, _money(line.purchase_unit_cost),
        _money(line.allocated_shipping), _money(line.allocated_customs),
        _money(line.allocated_handling), _money(line.landed_total),
        str(line.landed_unit_cost)
    ] for allocation, line, order, product in records]
    return _csv_download("noon-purchase-order-landed-costs.csv", [
        "purchase_order_no", "allocation_ref", "allocated_at", "currency",
        "allocation_basis", "sku", "quantity", "purchase_unit_cost",
        "allocated_shipping", "allocated_customs", "allocated_handling",
        "landed_total", "landed_unit_cost"
    ], rows)


@app.get("/api/v1/reports/fbn-warehouse-snapshot-delta.csv", dependencies=[Depends(require_admin)])
def export_fbn_warehouse_snapshot_delta_csv(
    country: str | None = None, snapshot_id: int | None = None,
    db: Session = Depends(get_db)
):
    if country is not None and country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    if snapshot_id is not None and snapshot_id < 1:
        raise HTTPException(status_code=422, detail="snapshot_id 必须为正整数")
    query = select(FbnWarehouseSnapshot)
    if country is not None:
        query = query.where(FbnWarehouseSnapshot.country == country)
    if snapshot_id is not None:
        snapshot = db.get(FbnWarehouseSnapshot, snapshot_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="FBN 仓库快照不存在")
        if country is not None and snapshot.country != country:
            raise HTTPException(status_code=422, detail="snapshot_id 与 country 不匹配")
        query = query.where(FbnWarehouseSnapshot.id == snapshot_id)
    snapshots = db.scalars(query.order_by(
        FbnWarehouseSnapshot.country, FbnWarehouseSnapshot.as_of, FbnWarehouseSnapshot.id
    )).all()
    rows = []
    for snapshot in snapshots:
        delta = _fbn_snapshot_delta(db, snapshot)
        delta_by_product = {item["product_id"]: item for item in delta["deltas"]}
        current_lines = db.scalars(select(FbnWarehouseSnapshotLine).where(
            FbnWarehouseSnapshotLine.snapshot_id == snapshot.id
        ).order_by(FbnWarehouseSnapshotLine.product_id)).all()
        current_by_product = {line.product_id: line for line in current_lines}
        previous_id = delta["previous_snapshot"]["id"] if delta["previous_snapshot"] else None
        previous_lines = db.scalars(select(FbnWarehouseSnapshotLine).where(
            FbnWarehouseSnapshotLine.snapshot_id == previous_id
        )).all() if previous_id is not None else []
        previous_by_product = {line.product_id: line for line in previous_lines}
        product_ids = sorted(set(current_by_product) | set(previous_by_product))
        for product_id in product_ids:
            current = current_by_product.get(product_id)
            previous = previous_by_product.get(product_id)
            comparison = delta_by_product.get(product_id)
            product = db.get(Product, product_id)
            if current is not None and previous is not None:
                comparison_status = "compared"
            elif current is not None:
                comparison_status = "new_in_current_or_no_prior_row"
            else:
                comparison_status = "not_listed_in_current_snapshot"
            current_available = (
                current.on_hand_quantity - current.reserved_quantity - current.damaged_quantity
                if current else None
            )
            capacity_conflict = bool(
                current and current.reserved_quantity + current.damaged_quantity > current.on_hand_quantity
            )
            if current is None or previous is None:
                stock_change_status = "not_comparable"
                damage_change_status = "not_comparable"
                reservation_change_status = "not_comparable"
            else:
                stock_change_status = (
                    "decreased" if comparison["on_hand_delta"] < 0 else
                    "increased" if comparison["on_hand_delta"] > 0 else "unchanged"
                )
                damage_change_status = (
                    "increased" if comparison["damaged_delta"] > 0 else
                    "decreased" if comparison["damaged_delta"] < 0 else "unchanged"
                )
                reservation_change_status = (
                    "increased" if comparison["reserved_delta"] > 0 else
                    "decreased" if comparison["reserved_delta"] < 0 else "unchanged"
                )
            risk_flags = []
            if capacity_conflict:
                risk_flags.append("reserved_plus_damaged_exceeds_on_hand")
            if stock_change_status == "decreased":
                risk_flags.append("on_hand_decreased")
            if damage_change_status == "increased":
                risk_flags.append("damaged_quantity_increased")
            if reservation_change_status == "increased":
                risk_flags.append("reserved_quantity_increased")
            review_events = db.scalars(select(FbnWarehouseSnapshotExceptionEvent).where(
                FbnWarehouseSnapshotExceptionEvent.snapshot_id == snapshot.id,
                FbnWarehouseSnapshotExceptionEvent.product_id == product_id
            ).order_by(FbnWarehouseSnapshotExceptionEvent.created_at,
                       FbnWarehouseSnapshotExceptionEvent.id)).all() if current is not None else []
            latest_reviews = {}
            review_history = []
            for event in review_events:
                latest_reviews[event.exception_type] = event
                review_history.append({
                    "exception_type": event.exception_type,
                    "resolution_ref": event.resolution_ref,
                    "outcome": event.outcome, "notes": event.notes,
                    "evidence_ref": event.evidence_ref, "actor": event.actor,
                    "created_at": event.created_at.isoformat() if event.created_at else None
                })
            if not risk_flags:
                review_status = "no_exceptions"
            elif all(flag in latest_reviews for flag in risk_flags):
                review_status = "reviewed"
            elif latest_reviews:
                review_status = "partially_reviewed"
            else:
                review_status = "unreviewed"
            review_outcomes = ";".join(
                f"{flag}={latest_reviews[flag].outcome}"
                for flag in risk_flags if flag in latest_reviews
            )
            rows.append([
                snapshot.snapshot_ref, snapshot.country, snapshot.as_of, snapshot.source_ref,
                delta["previous_snapshot"]["snapshot_ref"] if delta["previous_snapshot"] else "",
                product.sku if product else str(product_id),
                current.on_hand_quantity if current else "",
                current.reserved_quantity if current else "",
                current.damaged_quantity if current else "",
                current.inbound_quantity if current else "",
                current_available if current is not None else "",
                capacity_conflict if current is not None else "",
                previous.on_hand_quantity if previous else "",
                previous.reserved_quantity if previous else "",
                previous.damaged_quantity if previous else "",
                previous.inbound_quantity if previous else "",
                comparison["on_hand_delta"] if comparison else "",
                comparison["reserved_delta"] if comparison else "",
                comparison["damaged_delta"] if comparison else "",
                comparison["inbound_delta"] if comparison else "",
                comparison_status, stock_change_status, reservation_change_status,
                damage_change_status, ";".join(risk_flags),
                review_status, review_outcomes,
                json.dumps(review_history, ensure_ascii=False, separators=(",", ":"))
            ])
    return _csv_download("noon-fbn-warehouse-snapshot-delta.csv", [
        "snapshot_ref", "country", "as_of", "source_ref", "previous_snapshot_ref", "sku",
        "current_on_hand", "current_reserved", "current_damaged", "current_inbound",
        "estimated_unreserved_undamaged_quantity", "reserved_plus_damaged_exceeds_on_hand",
        "previous_on_hand", "previous_reserved", "previous_damaged", "previous_inbound",
        "on_hand_delta", "reserved_delta", "damaged_delta", "inbound_delta", "comparison_status",
        "stock_change_status", "reservation_change_status", "damage_change_status", "risk_flags",
        "exception_review_status", "exception_review_outcomes", "exception_review_history"
    ], rows)


@app.get("/api/v1/reports/fbn-procurement-traceability.csv", dependencies=[Depends(require_admin)])
def export_fbn_procurement_traceability_csv(
    plan_id: int | None = None, country: str | None = None,
    purchase_order_id: int | None = None, db: Session = Depends(get_db)
):
    for value, name in ((plan_id, "plan_id"), (purchase_order_id, "purchase_order_id")):
        if value is not None and value < 1:
            raise HTTPException(status_code=422, detail=f"{name} 必须为正整数")
    if country is not None and country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    if plan_id is not None:
        plan = db.get(FbnInboundPlan, plan_id)
        if plan is None:
            raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
        if country is not None and plan.country != country:
            raise HTTPException(status_code=422, detail="plan_id 与 country 不匹配")
    if purchase_order_id is not None and db.get(PurchaseOrder, purchase_order_id) is None:
        raise HTTPException(status_code=404, detail="采购单不存在")
    query = select(FbnInboundPlan)
    if plan_id is not None:
        query = query.where(FbnInboundPlan.id == plan_id)
    if country is not None:
        query = query.where(FbnInboundPlan.country == country)
    plans = db.scalars(query.order_by(FbnInboundPlan.created_at.desc(), FbnInboundPlan.id.desc())).all()
    rows = []
    # PO-line totals are a separate grain from FBN source mappings. Emit them
    # once per PO line so spreadsheet SUMs across plans cannot multiply totals.
    emitted_po_line_metrics: set[int] = set()
    for plan in plans:
        plan_lines = db.scalars(select(FbnInboundPlanLine).where(
            FbnInboundPlanLine.plan_id == plan.id).order_by(FbnInboundPlanLine.id)).all()
        grn_submission = db.scalar(select(FbnGrnSubmission).where(
            FbnGrnSubmission.plan_id == plan.id
        ))
        submitted_grn_by_product = {
            int(item["product_id"]): item
            for item in (json.loads(grn_submission.payload_json).get("lines", [])
                         if grn_submission else [])
        }
        return_batches = db.scalars(select(FbnRejectedReturnSubmission).where(
            FbnRejectedReturnSubmission.plan_id == plan.id
        ).order_by(FbnRejectedReturnSubmission.created_at,
                   FbnRejectedReturnSubmission.id)).all()
        dispatch_batch_rows = db.scalars(select(FbnDispatchBatch).where(
            FbnDispatchBatch.plan_id == plan.id
        ).order_by(FbnDispatchBatch.created_at, FbnDispatchBatch.id)).all()
        dispatch_exception_rows = db.scalars(select(FbnDispatchExceptionEvent).where(
            FbnDispatchExceptionEvent.plan_id == plan.id
        ).order_by(FbnDispatchExceptionEvent.created_at, FbnDispatchExceptionEvent.id)).all()
        grn_batch_rows = db.scalars(select(FbnGrnBatch).where(
            FbnGrnBatch.plan_id == plan.id
        ).order_by(FbnGrnBatch.created_at, FbnGrnBatch.id)).all()
        for plan_line in plan_lines:
            product = db.get(Product, plan_line.product_id)
            source_query = select(FbnInboundPlanProcurementSource).where(
                FbnInboundPlanProcurementSource.plan_line_id == plan_line.id)
            if purchase_order_id is not None:
                source_query = source_query.where(
                    FbnInboundPlanProcurementSource.purchase_order_id == purchase_order_id)
            sources = db.scalars(source_query.order_by(
                FbnInboundPlanProcurementSource.created_at, FbnInboundPlanProcurementSource.id)).all()
            total_mapped = int(db.scalar(select(func.coalesce(func.sum(
                FbnInboundPlanProcurementSource.quantity), 0
            )).where(FbnInboundPlanProcurementSource.plan_line_id == plan_line.id)) or 0)
            grn = db.scalar(select(FbnGrnReconciliationLine).where(
                FbnGrnReconciliationLine.plan_id == plan.id,
                FbnGrnReconciliationLine.product_id == plan_line.product_id
            ))
            resolutions = db.scalars(select(FbnGrnUnidentifiedResolution).where(
                FbnGrnUnidentifiedResolution.plan_id == plan.id,
                FbnGrnUnidentifiedResolution.product_id == plan_line.product_id
            ).order_by(FbnGrnUnidentifiedResolution.created_at,
                       FbnGrnUnidentifiedResolution.id)).all()
            returned_quantity = 0
            return_refs = []
            for batch in return_batches:
                for returned_line in json.loads(batch.payload_json).get("lines", []):
                    if int(returned_line["product_id"]) == plan_line.product_id:
                        returned_quantity += int(returned_line["quantity"])
                        return_refs.append(batch.return_ref)
            dispatch_trace = []
            for batch in dispatch_batch_rows:
                payload = json.loads(batch.payload_json)
                item = next((entry for entry in payload["lines"]
                             if int(entry["product_id"]) == plan_line.product_id), None)
                if item is not None:
                    dispatch_trace.append({
                        "batch_ref": batch.batch_ref, "carrier_name": payload["carrier_name"],
                        "tracking_number": payload["tracking_number"],
                        "quantity": int(item["quantity"]), "evidence_ref": payload["evidence_ref"]
                    })
            dispatch_exception_trace = [{
                "exception_ref": event.exception_ref,
                "dispatch_batch_ref": event.dispatch_batch_ref,
                "exception_type": event.exception_type,
                "quantity": int(event.quantity),
                "occurred_at": event.occurred_at,
                "evidence_ref": event.evidence_ref,
                "notes": event.notes,
            } for event in dispatch_exception_rows if event.product_id == plan_line.product_id]
            grn_trace = []
            for batch in grn_batch_rows:
                payload = json.loads(batch.payload_json)
                item = next((entry for entry in payload["lines"]
                             if int(entry["product_id"]) == plan_line.product_id), None)
                if item is not None:
                    grn_trace.append({
                        "batch_ref": batch.batch_ref, "dispatch_batch_ref": batch.dispatch_batch_ref,
                        "accepted_quantity": int(item["accepted_quantity"]),
                        "rejected_quantity": int(item["rejected_quantity"]),
                        "unidentified_quantity": int(item["unidentified_quantity"])
                    })
            return_trace = []
            for batch in return_batches:
                payload = json.loads(batch.payload_json)
                item = next((entry for entry in payload["lines"]
                             if int(entry["product_id"]) == plan_line.product_id), None)
                if item is not None:
                    return_trace.append({
                        "return_ref": batch.return_ref, "grn_batch_ref": batch.grn_batch_ref,
                        "returned_quantity": int(item["quantity"])
                    })
            grn_fields = [
                grn.accepted_quantity if grn else "",
                grn.rejected_quantity if grn else "",
                grn.unidentified_quantity if grn else "",
                sum(item.quantity for item in resolutions if item.outcome == "identified_accepted") if grn else "",
                sum(item.quantity for item in resolutions if item.outcome == "identified_rejected") if grn else "",
                ";".join(item.resolution_ref for item in resolutions),
                returned_quantity if grn else "",
                max(grn.rejected_quantity - returned_quantity, 0) if grn else "",
                ";".join(dict.fromkeys(return_refs)),
                json.dumps(dispatch_trace, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                json.dumps(dispatch_exception_trace, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                json.dumps(grn_trace, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                json.dumps(return_trace, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                submitted_grn_by_product.get(plan_line.product_id, {}).get("accepted_quantity", ""),
                submitted_grn_by_product.get(plan_line.product_id, {}).get("rejected_quantity", ""),
                submitted_grn_by_product.get(plan_line.product_id, {}).get("unidentified_quantity", "")
            ]
            # Emit one plan-line summary row, then one row per procurement source.
            # GRN quantities belong to the plan/SKU grain and must never be repeated
            # on each source row, otherwise spreadsheet totals multiply them.
            if sources or purchase_order_id is None:
                rows.append([
                    "plan_line_summary",
                    plan.plan_no, plan.country, plan.status, plan_line.id,
                    product.sku if product else str(plan_line.product_id),
                    plan_line.quantity, total_mapped, max(plan_line.quantity - total_mapped, 0),
                    *grn_fields, "", "", "", "", "", "", "", "", "", ""
                ])
            for source in sources:
                order = db.get(PurchaseOrder, source.purchase_order_id)
                po_line = db.get(PurchaseOrderLine, source.purchase_order_line_id)
                supplier = db.get(Supplier, order.supplier_id) if order else None
                allocations = db.execute(
                    select(PurchaseOrderLandedCostAllocation, PurchaseOrderLandedCostLine)
                    .join(PurchaseOrderLandedCostLine,
                        PurchaseOrderLandedCostLine.allocation_id == PurchaseOrderLandedCostAllocation.id)
                    .where(PurchaseOrderLandedCostLine.purchase_order_line_id == source.purchase_order_line_id)
                    .order_by(PurchaseOrderLandedCostAllocation.created_at,
                              PurchaseOrderLandedCostAllocation.id)).all()
                refs = ";".join(dict.fromkeys(allocation.allocation_ref for allocation, _ in allocations))
                allocation_details = json.dumps([{
                    "allocation_ref": allocation.allocation_ref,
                    "currency": allocation.currency,
                    "allocation_basis": allocation.allocation_basis,
                    "quantity": allocation_line.quantity,
                    "purchase_unit_cost": str(allocation_line.purchase_unit_cost),
                    "allocated_shipping": str(allocation_line.allocated_shipping),
                    "allocated_customs": str(allocation_line.allocated_customs),
                    "allocated_handling": str(allocation_line.allocated_handling),
                    "landed_total": str(allocation_line.landed_total),
                    "landed_unit_cost": str(allocation_line.landed_unit_cost),
                } for allocation, allocation_line in allocations], ensure_ascii=False,
                    sort_keys=True, separators=(",", ":"))
                include_po_line_metrics = bool(
                    po_line is not None and po_line.id not in emitted_po_line_metrics
                )
                if include_po_line_metrics:
                    emitted_po_line_metrics.add(po_line.id)
                rows.append([
                    "procurement_source",
                    plan.plan_no, plan.country, plan.status, plan_line.id,
                    product.sku if product else str(plan_line.product_id),
                    plan_line.quantity, total_mapped, max(plan_line.quantity - total_mapped, 0),
                    *([""] * len(grn_fields)), source.source_ref,
                    order.order_no if order else "", supplier.name if supplier else "",
                    order.currency if order else "", source.quantity,
                    po_line.quantity if include_po_line_metrics else "",
                    po_line.received_quantity if include_po_line_metrics else "",
                    po_line.landed_costed_quantity if include_po_line_metrics else "",
                    max(po_line.received_quantity - po_line.landed_costed_quantity, 0)
                    if include_po_line_metrics else "",
                    refs, include_po_line_metrics,
                    allocation_details if include_po_line_metrics else ""
                ])
    return _csv_download("noon-fbn-procurement-traceability.csv", [
        "row_type", "fbn_plan_no", "country", "fbn_plan_status", "fbn_plan_line_id", "sku",
        "fbn_planned_quantity", "total_procurement_mapped_quantity",
        "unmapped_fbn_planned_quantity", "grn_accepted_quantity", "grn_rejected_quantity",
        "grn_unidentified_quantity", "grn_identified_accepted_quantity",
        "grn_identified_rejected_quantity", "grn_resolution_refs",
        "grn_rejected_returned_quantity", "grn_rejected_quantity_not_yet_returned",
        "grn_rejected_return_refs", "fbn_dispatch_batches_json", "fbn_dispatch_exceptions_json",
        "fbn_grn_batches_json", "fbn_rejected_return_batches_json", "grn_submitted_accepted_quantity",
        "grn_submitted_rejected_quantity", "grn_submitted_unidentified_quantity",
        "source_ref", "purchase_order_no",
        "supplier_name", "purchase_order_currency", "mapped_source_quantity",
        "purchase_order_line_quantity", "purchase_order_received_quantity",
        "purchase_order_landed_costed_quantity", "purchase_order_received_not_landed_costed",
        "landed_cost_allocation_refs", "purchase_order_line_metrics_row",
        "landed_cost_allocations_json"
    ], rows)


@app.get("/api/v1/reports/fbn-inbound-plans.csv", dependencies=[Depends(require_admin)])
def export_fbn_inbound_plans_csv(
    plan_id: int | None = None, country: str | None = None, db: Session = Depends(get_db)
):
    if plan_id is not None and plan_id < 1:
        raise HTTPException(status_code=422, detail="plan_id 必须为正整数")
    if country is not None and country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    query = select(FbnInboundPlan)
    if plan_id is not None:
        plan = db.get(FbnInboundPlan, plan_id)
        if plan is None:
            raise HTTPException(status_code=404, detail="FBN 入仓计划不存在")
        if country is not None and plan.country != country:
            raise HTTPException(status_code=422, detail="plan_id 与 country 不匹配")
        query = query.where(FbnInboundPlan.id == plan_id)
    if country is not None:
        query = query.where(FbnInboundPlan.country == country)
    plans = db.scalars(query.order_by(
        FbnInboundPlan.created_at.desc(), FbnInboundPlan.id.desc()
    )).all()
    rows = []
    for plan in plans:
        lines = db.scalars(select(FbnInboundPlanLine).where(
            FbnInboundPlanLine.plan_id == plan.id
        ).order_by(FbnInboundPlanLine.id)).all()
        readiness = _fbn_readiness_report(db, plan)
        readiness_by_product = {item["product_id"]: item for item in readiness["lines"]}
        for line in lines:
            product = db.get(Product, line.product_id)
            status = readiness_by_product.get(line.product_id, {})
            dimensions_complete = bool(product and product.pbarcode and all(
                value is not None and value > 0 for value in (
                    product.length_cm, product.width_cm, product.height_cm, product.weight_kg
                )
            ))
            rows.append([
                plan.plan_no, plan.country, plan.status, plan.seller_lab_asn_ref or "",
                product.sku if product else str(line.product_id),
                product.name if product else "",
                product.pbarcode if product else "",
                line.quantity,
                str(product.length_cm) if product and product.length_cm is not None else "",
                str(product.width_cm) if product and product.width_cm is not None else "",
                str(product.height_cm) if product and product.height_cm is not None else "",
                str(product.weight_kg) if product and product.weight_kg is not None else "",
                status.get("on_hand", ""),
                status.get("reserved_by_other_plans", ""),
                status.get("available_for_plan", ""),
                status.get("sufficient", False),
                dimensions_complete,
                readiness["ready"],
                plan.created_at,
                plan.notes or ""
            ])
    return _csv_download("noon-fbn-inbound-plans.csv", [
        "plan_no", "country", "internal_status", "seller_lab_asn_ref",
        "partner_sku", "product_name", "pbarcode", "planned_quantity",
        "length_cm", "width_cm", "height_cm", "weight_kg",
        "local_on_hand", "reserved_by_other_plans", "available_for_plan",
        "stock_sufficient", "dimensions_complete", "plan_ready",
        "created_at", "notes"
    ], rows)


@app.get("/api/v1/reports/profit-scenarios.csv", dependencies=[Depends(require_admin)])
def export_profit_scenarios_csv(db: Session = Depends(get_db)):
    scenarios = db.scalars(select(ProfitScenario).order_by(ProfitScenario.created_at.desc())).all()
    rows = []
    for row in scenarios:
        data = ProfitScenarioInput(
            name=row.name, sku=row.sku, country=row.country, selling_price=row.selling_price,
            purchase_cost=row.purchase_cost, inbound_shipping_cost=row.inbound_shipping_cost,
            customs_cost=row.customs_cost, referral_fee_rate=row.referral_fee_rate,
            fulfilment_fee=row.fulfilment_fee, storage_cost=row.storage_cost,
            advertising_cost=row.advertising_cost, return_reserve=row.return_reserve,
            other_cost=row.other_cost, vat_rate=row.vat_rate
        )
        result = _profit_result(data)
        rows.append([row.name, row.sku, row.country, row.currency, result["selling_price_including_vat"],
                     result["estimated_net_revenue"], result["estimated_total_cost"],
                     result["estimated_profit"], result["estimated_margin_percent"],
                     result["estimated_break_even_price"], row.created_at])
    return _csv_download("noon-profit-scenarios.csv", [
        "scenario", "sku", "country", "currency", "selling_price_including_vat",
        "estimated_net_revenue", "estimated_total_cost", "estimated_profit",
        "estimated_margin_percent", "break_even_price", "created_at"
    ], rows)


# Persist a validated original report file and provenance only; never mutate stock.
@app.post("/api/v1/noon/reports/fbn-inventory/stage", status_code=201,
          dependencies=[Depends(require_admin)])
async def stage_noon_fbn_inventory_report(
    country: str,
    close_date: date,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    if country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    content = await file.read(MAX_REPORT_BYTES + 1)
    if len(content) > MAX_REPORT_BYTES:
        raise HTTPException(status_code=413, detail="报表超过 25 MiB 安全限制")
    try:
        parsed = parse_fbn_inventory_detail_csv(
            content, expected_country=country, expected_close_date=close_date
        )
    except FbnInventoryReportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    digest = hashlib.sha256(content).hexdigest()
    existing = db.scalar(select(FbnInventoryReportStage).where(
        FbnInventoryReportStage.source_sha256 == digest
    ))
    if existing is not None:
        same_metadata = (
            existing.country == country and existing.close_date == close_date
            and existing.source_byte_count == len(content)
            and existing.row_count == parsed["row_count"]
        )
        if not same_metadata:
            raise HTTPException(status_code=409, detail={
                "code": "FBN_REPORT_SOURCE_HASH_CONFLICT",
                "message": "相同 SHA-256 已登记为不同报表元数据，拒绝覆盖",
            })
        if not Path(existing.source_path).is_file():
            raise HTTPException(status_code=409, detail={
                "code": "FBN_REPORT_SOURCE_FILE_MISSING",
                "message": "原始文件已登记但暂存文件缺失，需要人工恢复，不能静默重建",
            })
        return {
            "id": existing.id, "report_ref": existing.report_ref,
            "source_sha256": existing.source_sha256, "status": existing.status,
            "already_staged": True, "inventory_mutated": False,
        }

    report_ref = f"FBN-{country.upper()}-{close_date.isoformat()}-{digest[:12]}"
    staging_dir = DATA_DIR / "fbn-inventory-report-staging"
    staging_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(staging_dir, 0o700)
    source_path = staging_dir / f"{digest}.csv"
    temp_path = staging_dir / f".{digest}.{uuid.uuid4().hex}.tmp"
    created_file = False
    if source_path.exists():
        existing_bytes = source_path.read_bytes()
        if hashlib.sha256(existing_bytes).hexdigest() != digest:
            raise HTTPException(status_code=409, detail="暂存路径存在内容冲突，拒绝覆盖")
    else:
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp_path, source_path)
            os.chmod(source_path, 0o600)
            created_file = True
        finally:
            if temp_path.exists():
                temp_path.unlink()

    safe_filename = (file.filename or "fbn-inventory-report.csv").replace("\\", "/").split("/")[-1][:180]
    row = FbnInventoryReportStage(
        report_ref=report_ref, country=country, close_date=close_date,
        source_filename=safe_filename or "fbn-inventory-report.csv",
        source_sha256=digest, source_byte_count=len(content), source_path=str(source_path),
        row_count=parsed["row_count"], sku_count=parsed["sku_count"],
        warehouse_count=parsed["warehouse_count"],
        qty_by_inventory_type_json=json.dumps(
            parsed["qty_by_inventory_type"], ensure_ascii=False, sort_keys=True
        ),
        status="staged",
    )
    db.add(row)
    audit(db, None, "fbn.inventory_report.staged", None, "staged", {
        "report_ref": report_ref, "country": country, "close_date": close_date.isoformat(),
        "source_sha256": digest, "row_count": parsed["row_count"],
    })
    def cleanup_unreferenced_source_file() -> None:
        # A commit exception can be ambiguous (for example, a dropped DB
        # connection after the server committed). Only remove the new file
        # after a successful rollback and a confirmed absence of its digest
        # in the database; otherwise preserve it for recovery.
        if not created_file:
            return
        try:
            db.rollback()
            referenced = db.scalar(select(FbnInventoryReportStage.id).where(
                FbnInventoryReportStage.source_sha256 == digest
            ))
        except Exception:
            return
        if referenced is None:
            source_path.unlink(missing_ok=True)

    try:
        db.commit()
    except IntegrityError:
        cleanup_unreferenced_source_file()
        raise HTTPException(status_code=409, detail={
            "code": "FBN_REPORT_STAGE_CONFLICT",
            "message": "相同报表正在被其他请求暂存，请刷新暂存列表后重试",
        }) from None
    except Exception:
        cleanup_unreferenced_source_file()
        raise
    db.refresh(row)
    return {
        "id": row.id, "report_ref": row.report_ref,
        "country": row.country, "close_date": row.close_date.isoformat(),
        "source_filename": row.source_filename, "source_sha256": row.source_sha256,
        "source_byte_count": row.source_byte_count, "row_count": row.row_count,
        "sku_count": row.sku_count, "warehouse_count": row.warehouse_count,
        "qty_by_inventory_type": parsed["qty_by_inventory_type"],
        "status": row.status, "already_staged": False,
        "inventory_mutated": False,
        "persistence": "original_file_and_provenance_staged_only",
    }


@app.get("/api/v1/noon/reports/fbn-inventory/stages", dependencies=[Depends(require_admin)])
def list_noon_fbn_inventory_report_stages(
    country: str | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
):
    if country is not None and country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    if limit < 1 or limit > 100:
        raise HTTPException(status_code=422, detail="limit 必须在 1 到 100 之间")
    query = select(FbnInventoryReportStage)
    if country:
        query = query.where(FbnInventoryReportStage.country == country)
    rows = db.scalars(query.order_by(
        FbnInventoryReportStage.close_date.desc(),
        FbnInventoryReportStage.id.desc(),
    ).limit(limit)).all()
    return {
        "items": [{
            "id": row.id, "report_ref": row.report_ref, "country": row.country,
            "close_date": row.close_date.isoformat(), "source_filename": row.source_filename,
            "source_sha256": row.source_sha256, "source_byte_count": row.source_byte_count,
            "row_count": row.row_count, "sku_count": row.sku_count,
            "warehouse_count": row.warehouse_count, "status": row.status,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        } for row in rows],
        "count": len(rows), "limit": limit,
    }


@app.get("/api/v1/noon/reports/fbn-inventory/stages/{report_ref}/preview",
         dependencies=[Depends(require_admin)])
def preview_staged_noon_fbn_inventory_report(
    report_ref: str,
    offset: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
):
    """Read a bounded page from an immutable staged report; never writes inventory."""
    if offset < 0 or offset > 250_000:
        raise HTTPException(status_code=422, detail="offset 必须在 0 到 250000 之间")
    if limit < 1 or limit > 200:
        raise HTTPException(status_code=422, detail="limit 必须在 1 到 200 之间")
    stage = db.scalar(select(FbnInventoryReportStage).where(
        FbnInventoryReportStage.report_ref == report_ref
    ))
    if stage is None:
        raise HTTPException(status_code=404, detail="FBN 报表暂存记录不存在")
    staging_dir = (DATA_DIR / "fbn-inventory-report-staging").resolve()
    source_path = Path(stage.source_path).resolve()
    if source_path.parent != staging_dir or source_path.name != f"{stage.source_sha256}.csv":
        raise HTTPException(status_code=409, detail="暂存文件路径与来源记录不一致，拒绝读取")
    if not source_path.is_file():
        raise HTTPException(status_code=409, detail="暂存原始文件缺失，无法预览")
    content = source_path.read_bytes()
    if hashlib.sha256(content).hexdigest() != stage.source_sha256:
        raise HTTPException(status_code=409, detail="暂存原始文件 SHA-256 校验失败")
    try:
        parsed = parse_fbn_inventory_detail_csv(
            content, expected_country=stage.country, expected_close_date=stage.close_date
        )
    except FbnInventoryReportError as exc:
        raise HTTPException(status_code=409, detail=f"暂存文件重新校验失败：{exc}") from None
    rows = parsed["rows"]
    page = rows[offset:offset + limit]
    next_offset = offset + len(page) if offset + len(page) < len(rows) else None
    return {
        "report_ref": stage.report_ref,
        "country": stage.country,
        "close_date": stage.close_date.isoformat(),
        "source_sha256": stage.source_sha256,
        "row_count": parsed["row_count"],
        "sku_count": parsed["sku_count"],
        "warehouse_count": parsed["warehouse_count"],
        "qty_by_inventory_type": parsed["qty_by_inventory_type"],
        "offset": offset,
        "limit": limit,
        "returned": len(page),
        "next_offset": next_offset,
        "has_more": next_offset is not None,
        "preview_rows": page,
        "imported": False,
        "inventory_mutated": False,
        "persistence": "read_only_paged_preview_of_verified_staged_source",
    }


@app.get("/api/v1/noon/reports/fbn-inventory/stages/{report_ref}/reconciliation",
         dependencies=[Depends(require_admin)])
def reconcile_noon_fbn_inventory_report_catalog(
    report_ref: str,
    db: Session = Depends(get_db),
):
    stage = db.scalar(select(FbnInventoryReportStage).where(
        FbnInventoryReportStage.report_ref == report_ref
    ))
    if stage is None:
        raise HTTPException(status_code=404, detail="FBN 报表暂存记录不存在")
    staging_dir = (DATA_DIR / "fbn-inventory-report-staging").resolve()
    source_path = Path(stage.source_path).resolve()
    if source_path.parent != staging_dir or source_path.name != f"{stage.source_sha256}.csv":
        raise HTTPException(status_code=409, detail="暂存文件路径与来源记录不一致，拒绝读取")
    if not source_path.is_file():
        raise HTTPException(status_code=409, detail="暂存原始文件缺失，无法执行对账")
    content = source_path.read_bytes()
    if hashlib.sha256(content).hexdigest() != stage.source_sha256:
        raise HTTPException(status_code=409, detail="暂存原始文件 SHA-256 校验失败")
    try:
        parsed = parse_fbn_inventory_detail_csv(
            content, expected_country=stage.country, expected_close_date=stage.close_date
        )
    except FbnInventoryReportError as exc:
        raise HTTPException(status_code=409, detail=f"暂存文件重新校验失败：{exc}") from None

    products = db.scalars(select(Product)).all()
    # Product.sku and pbarcode are unique with database-native, case-sensitive
    # comparison. Noon identifiers are reconciled case-insensitively, so a
    # case-fold collision in the local catalog must never be resolved by
    # whichever row happened to be returned last by the database.
    by_sku: dict[str, list[Product]] = {}
    by_barcode: dict[str, list[Product]] = {}
    for product in products:
        if product.sku:
            by_sku.setdefault(str(product.sku).strip().casefold(), []).append(product)
        if product.pbarcode:
            by_barcode.setdefault(str(product.pbarcode).strip().casefold(), []).append(product)
    grouped: dict[tuple[Any, ...], dict[str, Any]] = {}
    mapping_counts = {
        "matched_by_psku": 0, "matched_by_pbarcode": 0,
        "identifier_conflict": 0, "ambiguous_local_sku": 0,
        "ambiguous_local_pbarcode": 0, "unmapped": 0,
    }
    # The parser guarantees non-empty canonical identifiers are consistent
    # across all rows for a Noon SKU. Resolve the complete identity once per
    # SKU, including values supplied by another warehouse/inventory row.
    # Leave the parsed source rows unchanged for raw preview and audit.
    identifiers_by_noon_sku: dict[str, dict[str, str]] = {}
    for item in parsed["rows"]:
        identifiers = identifiers_by_noon_sku.setdefault(item["sku"], {})
        for field in ("psku_canonical", "pbarcode_canonical"):
            if item.get(field):
                identifiers.setdefault(field, item[field])

    unique_noon_skus: dict[str, dict[str, Any]] = {}
    mapping_by_noon_sku: dict[str, tuple[str, Product | None]] = {}
    for noon_sku, identifiers in identifiers_by_noon_sku.items():
        psku = identifiers.get("psku_canonical", "").strip().casefold()
        pbarcode = identifiers.get("pbarcode_canonical", "").strip().casefold()
        psku_matches = by_sku.get(psku, []) if psku else []
        barcode_matches = by_barcode.get(pbarcode, []) if pbarcode else []
        psku_product = psku_matches[0] if len(psku_matches) == 1 else None
        barcode_product = barcode_matches[0] if len(barcode_matches) == 1 else None
        if len(psku_matches) > 1:
            mapping_status, product = "ambiguous_local_sku", None
        elif len(barcode_matches) > 1:
            mapping_status, product = "ambiguous_local_pbarcode", None
        elif psku_product and barcode_product and psku_product.id != barcode_product.id:
            mapping_status, product = "identifier_conflict", None
        elif psku_product:
            mapping_status, product = "matched_by_psku", psku_product
        elif barcode_product:
            mapping_status, product = "matched_by_pbarcode", barcode_product
        else:
            mapping_status, product = "unmapped", None
        mapping_by_noon_sku[noon_sku] = (mapping_status, product)
        unique_noon_skus[noon_sku] = {
            "noon_sku": noon_sku,
            "psku_canonical": identifiers.get("psku_canonical"),
            "pbarcode_canonical": identifiers.get("pbarcode_canonical"),
            "product_id": product.id if product else None,
            "local_sku": product.sku if product else None,
            "local_product_name": product.name if product else None,
            "mapping_status": mapping_status,
        }

    for item in parsed["rows"]:
        noon_sku = item["sku"]
        mapping_status, product = mapping_by_noon_sku[noon_sku]
        mapping_counts[mapping_status] += 1
        group_key = (
            product.id if product else None, item["warehouse_code"],
            item["warehouse_type"], item["inventory_type"],
            mapping_status, noon_sku if not product else "",
        )
        aggregate = grouped.setdefault(group_key, {
            "product_id": product.id if product else None,
            "local_sku": product.sku if product else None,
            "local_product_name": product.name if product else None,
            "noon_sku": noon_sku, "warehouse_code": item["warehouse_code"],
            "warehouse_type": item["warehouse_type"],
            "inventory_type": item["inventory_type"], "mapping_status": mapping_status,
            "qty": 0,
        })
        aggregate["qty"] += item["qty"]

    # Compare only with a snapshot whose stored calendar date exactly matches
    # the report close_date. Missing rows remain unknown, never silently zero.
    snapshot_candidates = db.scalars(select(FbnWarehouseSnapshot).where(
        FbnWarehouseSnapshot.country == stage.country
    ).order_by(FbnWarehouseSnapshot.as_of.desc(), FbnWarehouseSnapshot.id.desc())).all()
    matching_snapshots = [
        row for row in snapshot_candidates
        if row.as_of.date() == stage.close_date
    ]
    snapshot_comparison: dict[str, Any] = {
        "status": "no_snapshot_for_close_date",
        "date_match_rule": "stored as_of calendar date must equal report close_date; no implicit timezone conversion",
        "snapshot": None, "comparable_product_count": 0,
        "snapshot_only_product_count": 0, "items": [],
    }
    if matching_snapshots:
        snapshot = matching_snapshots[0]
        snapshot_lines = db.scalars(select(FbnWarehouseSnapshotLine).where(
            FbnWarehouseSnapshotLine.snapshot_id == snapshot.id
        ).order_by(FbnWarehouseSnapshotLine.product_id)).all()
        snapshot_by_product = {line.product_id: line for line in snapshot_lines}
        # Only exact, documented semantic equivalents are compared. Other Noon
        # inventory types (e.g. researching/NDR/CIR) are deliberately not mapped
        # onto the narrower local on-hand/reserved/damaged snapshot fields.
        report_field_by_type = {
            "saleable live": "available",
            "reserved": "reserved",
            "damaged": "damaged",
        }
        report_by_product: dict[int, dict[str, int]] = {}
        report_inventory_types_by_product: dict[int, set[str]] = {}
        report_product_ids: set[int] = set()
        for item in parsed["rows"]:
            # Track product presence independently from comparable inventory
            # types. Noon may report Researching/NDR/CIR rows for a product;
            # those rows are not equivalent to local available/reserved/damaged
            # quantities, but they still prove the product is present in the
            # report and must not be mislabeled as snapshot-only.
            _, product = mapping_by_noon_sku[item["sku"]]
            if product is None:
                continue
            report_product_ids.add(product.id)
            inventory_type = str(item["inventory_type"]).strip().casefold()
            report_inventory_types_by_product.setdefault(product.id, set()).add(inventory_type)
            field = report_field_by_type.get(inventory_type)
            if field is None:
                continue
            report_by_product.setdefault(product.id, {}).setdefault(field, 0)
            report_by_product[product.id][field] += item["qty"]

        comparison_items = []
        comparable_products = set()
        snapshot_only_products = set(snapshot_by_product) - report_product_ids
        for product_id in sorted(report_product_ids | set(snapshot_by_product)):
            report_values = report_by_product.get(product_id, {})
            report_inventory_types = sorted(report_inventory_types_by_product.get(product_id, set()))
            present_in_report = product_id in report_product_ids
            local = snapshot_by_product.get(product_id)
            product = db.get(Product, product_id)
            local_values = ({
                "available": local.on_hand_quantity - local.reserved_quantity - local.damaged_quantity,
                "reserved": local.reserved_quantity,
                "damaged": local.damaged_quantity,
            } if local else {})
            variances = {}
            for field, report_qty in report_values.items():
                local_qty = local_values.get(field)
                variances[field] = {
                    "report_quantity": report_qty,
                    "snapshot_quantity": local_qty,
                    "delta_report_minus_snapshot": report_qty - local_qty if local_qty is not None else None,
                    "status": "compared" if local_qty is not None else "not_listed_in_snapshot",
                }
            if report_values and local:
                comparable_products.add(product_id)
            comparison_items.append({
                "product_id": product_id, "sku": product.sku if product else None,
                "product_name": product.name if product else None,
                "report_inventory_types": report_inventory_types,
                "status": (
                    "compared" if report_values and local else
                    "not_listed_in_snapshot" if report_values else
                    "present_in_report_uncomparable" if present_in_report else
                    "not_listed_in_report"
                ),
                "variances": variances,
            })
        snapshot_comparison = {
            "status": "compared",
            "date_match_rule": "stored as_of calendar date must equal report close_date; no implicit timezone conversion",
            "snapshot": {
                "id": snapshot.id, "snapshot_ref": snapshot.snapshot_ref,
                "as_of": snapshot.as_of.isoformat(), "source_ref": snapshot.source_ref,
            },
            "comparable_product_count": len(comparable_products),
            "snapshot_only_product_count": len(snapshot_only_products),
            "items": comparison_items[:500],
            "items_truncated": len(comparison_items) > 500,
            "comparison_fields": {
                "saleable live": "available = on_hand - reserved - damaged",
                "reserved": "reserved_quantity",
                "damaged": "damaged_quantity",
            },
            "unmapped_inventory_types": sorted({
                str(item["inventory_type"]) for item in parsed["rows"]
                if str(item["inventory_type"]).strip().casefold() not in report_field_by_type
            }),
            "missing_rows_are_unknown_not_zero": True,
        }

    return {
        "report_ref": stage.report_ref, "country": stage.country,
        "close_date": stage.close_date.isoformat(), "source_sha256": stage.source_sha256,
        "source_integrity": "verified", "catalog_mapping_only": True,
        "inventory_mutated": False, "purchase_orders_mutated": False,
        "row_count": parsed["row_count"], "unique_noon_sku_count": len(unique_noon_skus),
        "mapping_counts": mapping_counts,
        "mapping_coverage_percent": round(
            100 * (mapping_counts["matched_by_psku"] + mapping_counts["matched_by_pbarcode"])
            / parsed["row_count"], 2
        ) if parsed["row_count"] else 0,
        "qty_by_inventory_type": parsed["qty_by_inventory_type"],
        "snapshot_comparison": snapshot_comparison,
        "sku_mappings": list(unique_noon_skus.values())[:500],
        "aggregates": list(grouped.values())[:1000],
        "sku_mappings_truncated": len(unique_noon_skus) > 500,
        "aggregates_truncated": len(grouped) > 1000,
        "mapping_rule": "psku_canonical exact-match to local Product.sku; fallback pbarcode_canonical exact-match to local Product.pbarcode; Noon system sku is never treated as local SKU; stable canonical identifiers resolved across rows of the same Noon SKU before mapping",
    }


# FBN Inventory Detail Report preview is local-only: no Noon write or inventory mutation.
@app.post("/api/v1/noon/reports/fbn-inventory/preview", dependencies=[Depends(require_admin)])
async def preview_noon_fbn_inventory_report(
    country: str,
    close_date: date,
    file: UploadFile = File(...),
):
    if country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    content = await file.read(MAX_REPORT_BYTES + 1)
    if len(content) > MAX_REPORT_BYTES:
        raise HTTPException(status_code=413, detail="报表超过 25 MiB 安全限制")
    try:
        parsed = parse_fbn_inventory_detail_csv(
            content, expected_country=country, expected_close_date=close_date
        )
    except FbnInventoryReportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {
        "report_type": parsed["report_type"],
        "country": parsed["country"],
        "close_date": parsed["close_date"],
        "row_count": parsed["row_count"],
        "sku_count": parsed["sku_count"],
        "warehouse_count": parsed["warehouse_count"],
        "qty_by_inventory_type": parsed["qty_by_inventory_type"],
        "source": {
            "filename": (Path(file.filename or "fbn-inventory-report.csv").name[:180]),
            "byte_count": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        },
        "preview_rows": parsed["rows"][:50],
        "preview_limit": 50,
        "truncated": parsed["row_count"] > 50,
        "imported": False,
        "inventory_mutated": False,
        "persistence": "preview_only_no_file_or_inventory_record_created",
    }


# Noon Reports API. Creating an export is a live API write and requires an explicit UI/API confirmation.
@app.get("/api/v1/noon/reports/categories", dependencies=[Depends(require_admin)])
def noon_report_categories():
    try:
        return list_export_categories()
    except NoonApiError as exc:
        status = 503 if exc.code in ("NOT_CONFIGURED", "UPSTREAM_UNAVAILABLE") else 502
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message}) from None


@app.get("/api/v1/noon/reports/exports", dependencies=[Depends(require_admin)])
def list_noon_report_exports(db: Session = Depends(get_db)):
    rows = db.scalars(select(NoonExportJob).order_by(NoonExportJob.id.desc()).limit(200)).all()
    return [{
        "id": row.id, "export_code": row.export_code,
        "export_category_code": row.export_category_code,
        "params": json.loads(row.params_json), "export_status": row.export_status,
        "created_at": row.created_at, "updated_at": row.updated_at
    } for row in rows]


class NoonExportCreateInput(BaseModel):
    export_category_code: str = Field(min_length=1, max_length=128)
    params: dict[str, Any] = Field(default_factory=dict)
    confirm: bool = False


@app.post("/api/v1/noon/reports/exports", status_code=201, dependencies=[Depends(require_admin)])
def create_noon_report_export(body: NoonExportCreateInput, db: Session = Depends(get_db)):
    if not body.confirm:
        raise HTTPException(status_code=409, detail={
            "code": "CONFIRMATION_REQUIRED",
            "message": "创建 Noon 导出任务会调用真实 Reports API，请明确确认后再提交"
        })
    if len(json.dumps(body.params, ensure_ascii=False)) > 12000:
        raise HTTPException(status_code=422, detail="导出参数过大")
    try:
        result = create_export(body.export_category_code, body.params)
    except NoonApiError as exc:
        status = 503 if exc.code in ("NOT_CONFIGURED", "UPSTREAM_UNAVAILABLE") else 502
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message}) from None
    export_code = result["export_code"]
    if db.scalar(select(NoonExportJob).where(NoonExportJob.export_code == export_code)):
        raise HTTPException(status_code=409, detail="Noon 返回的 export_code 已存在")
    row = NoonExportJob(
        export_code=export_code, export_category_code=body.export_category_code,
        params_json=json.dumps(body.params, ensure_ascii=False, separators=(",", ":")),
        export_status=str(result.get("export_status") or "REQUESTED")
    )
    db.add(row)
    audit(db, None, "noon.report_export.created", None, row.export_status, {
        "export_code": export_code, "export_category_code": body.export_category_code
    })
    db.commit()
    db.refresh(row)
    return {"id": row.id, "export_code": row.export_code,
            "export_category_code": row.export_category_code,
            "export_status": row.export_status, "created_at": row.created_at,
            "upstream": result}


@app.post("/api/v1/noon/reports/exports/{export_code}/refresh", dependencies=[Depends(require_admin)])
def refresh_noon_report_export(export_code: str, db: Session = Depends(get_db)):
    row = db.scalar(select(NoonExportJob).where(NoonExportJob.export_code == export_code))
    if row is None:
        raise HTTPException(status_code=404, detail="本地未登记该 Noon 导出任务")
    try:
        result = get_export_status(export_code)
    except NoonApiError as exc:
        status = 503 if exc.code in ("NOT_CONFIGURED", "UPSTREAM_UNAVAILABLE") else 502
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message}) from None
    before = row.export_status
    row.export_status = str(result.get("export_status") or before)
    audit(db, None, "noon.report_export.refreshed", before, row.export_status, {
        "export_code": export_code, "has_download_url": bool(result.get("download_url"))
    })
    db.commit()
    db.refresh(row)
    return {
        "export_code": row.export_code, "export_category_code": row.export_category_code,
        "export_status": row.export_status, "download_url": result.get("download_url"),
        "created_at": result.get("created_at"), "updated_at": result.get("updated_at")
    }


def _resolve_fbn_sku_code_product_id(db: Session, sku: str) -> int | None:
    matches = db.scalars(select(Product.id).where(
        func.lower(Product.sku) == sku.lower()
    ).order_by(Product.id).limit(2)).all()
    if len(matches) > 1:
        raise HTTPException(status_code=409, detail={
            "code": "SKU_CODE_AMBIGUOUS",
            "message": "存在大小写不同但折叠后相同的 SKU 编码，请使用商品 ID 处理或先修正 SKU 主档",
        })
    return matches[0] if matches else None


@app.get("/api/v1/fbn/warehouse-snapshot-exceptions", dependencies=[Depends(require_admin)])
def list_fbn_warehouse_snapshot_exception_queue(
    country: str | None = None, review_status: str = "unreviewed",
    exception_type: str | None = None, product_id: int | None = None,
    sku: str | None = None,
    limit: int = 100, cursor_as_of: datetime | None = None,
    cursor_id: int | None = None, db: Session = Depends(get_db)
):
    """Return a cross-snapshot exception work queue without mutating source snapshots."""
    if country is not None and country not in ("sa", "ae"):
        raise HTTPException(status_code=422, detail="country 仅支持 sa 或 ae")
    if review_status not in ("unreviewed", "reviewed", "open", "resolved", "all"):
        raise HTTPException(status_code=422, detail="review_status 仅支持 unreviewed、reviewed、open、resolved 或 all")
    if product_id is not None and product_id < 1:
        raise HTTPException(status_code=422, detail="product_id 必须为正整数")
    if sku is not None:
        sku = sku.strip()
        if not sku or len(sku) > 128:
            raise HTTPException(status_code=422, detail="sku 必须为 1–128 个字符")
        sku_product_id = _resolve_fbn_sku_code_product_id(db, sku)
        if sku_product_id is None:
            product_id = -1
        elif product_id is not None and product_id != sku_product_id:
            raise HTTPException(status_code=422, detail="sku 与 product_id 不匹配")
        else:
            product_id = sku_product_id
    valid_exception_types = {
        "reserved_plus_damaged_exceeds_on_hand", "on_hand_decreased",
        "damaged_quantity_increased", "reserved_quantity_increased"
    }
    if exception_type is not None and exception_type not in valid_exception_types:
        raise HTTPException(status_code=422, detail="不支持的 FBN 库存异常类型")
    if (cursor_as_of is None) != (cursor_id is None):
        raise HTTPException(status_code=422, detail="cursor_as_of 与 cursor_id 必须同时提供")
    if cursor_id is not None and cursor_id < 1:
        raise HTTPException(status_code=422, detail="cursor_id 必须为正整数")
    if cursor_as_of is not None:
        if cursor_as_of.tzinfo is None or cursor_as_of.utcoffset() is None:
            raise HTTPException(status_code=422, detail="cursor_as_of 必须包含明确的时区偏移")
        cursor_as_of = cursor_as_of.astimezone(timezone.utc)
    page_size = max(1, min(limit, 500))
    query = select(FbnWarehouseSnapshot)
    if country is not None:
        query = query.where(FbnWarehouseSnapshot.country == country)
    if cursor_as_of is not None and cursor_id is not None:
        query = query.where(
            (FbnWarehouseSnapshot.as_of < cursor_as_of)
            | ((FbnWarehouseSnapshot.as_of == cursor_as_of) & (FbnWarehouseSnapshot.id < cursor_id))
        )
    fetched_snapshots = db.scalars(query.order_by(
        FbnWarehouseSnapshot.as_of.desc(), FbnWarehouseSnapshot.id.desc()
    ).limit(page_size + 1)).all()
    has_more = len(fetched_snapshots) > page_size
    snapshots = fetched_snapshots[:page_size]
    next_cursor = None
    if has_more and snapshots:
        last_snapshot = snapshots[-1]
        cursor_as_of_value = last_snapshot.as_of
        if cursor_as_of_value.tzinfo is None or cursor_as_of_value.utcoffset() is None:
            cursor_as_of_value = cursor_as_of_value.replace(tzinfo=timezone.utc)
        else:
            cursor_as_of_value = cursor_as_of_value.astimezone(timezone.utc)
        next_cursor = {
            "snapshot_as_of": cursor_as_of_value.isoformat().replace("+00:00", "Z"),
            "snapshot_id": last_snapshot.id,
        }

    items: list[dict[str, Any]] = []
    for snapshot in snapshots:
        flags = _fbn_snapshot_exception_flags(db, snapshot)
        if not flags:
            continue
        events = db.scalars(select(FbnWarehouseSnapshotExceptionEvent).where(
            FbnWarehouseSnapshotExceptionEvent.snapshot_id == snapshot.id
        ).order_by(
            FbnWarehouseSnapshotExceptionEvent.created_at,
            FbnWarehouseSnapshotExceptionEvent.id
        )).all()
        latest_by_key: dict[tuple[int, str], FbnWarehouseSnapshotExceptionEvent] = {}
        history_by_key: dict[tuple[int, str], list[dict[str, Any]]] = {}
        for event in events:
            key = (event.product_id, event.exception_type)
            latest_by_key[key] = event
            history_by_key.setdefault(key, []).append({
                "event_id": event.id,
                "resolution_ref": event.resolution_ref,
                "outcome": event.outcome,
                "notes": event.notes,
                "evidence_ref": event.evidence_ref,
                "actor": event.actor,
                "created_at": event.created_at,
            })
        for flagged_product_id, exception_types in sorted(flags.items()):
            if product_id is not None and product_id != flagged_product_id:
                continue
            product = db.get(Product, flagged_product_id)
            for exception_name in exception_types:
                if exception_type is not None and exception_type != exception_name:
                    continue
                latest = latest_by_key.get((flagged_product_id, exception_name))
                state = "reviewed" if latest is not None else "unreviewed"
                # A review entry is not necessarily a resolution. Keep the
                # historical review_status contract and expose actionable state.
                resolved_outcomes = {"corrected_at_source", "accepted_variance", "false_positive"}
                work_status = (
                    "resolved" if latest is not None and latest.outcome in resolved_outcomes
                    else "open"
                )
                if review_status not in ("all", state, work_status):
                    continue
                items.append({
                    "snapshot_id": snapshot.id,
                    "snapshot_ref": snapshot.snapshot_ref,
                    "country": snapshot.country,
                    "snapshot_as_of": snapshot.as_of,
                    "product_id": flagged_product_id,
                    "sku": product.sku if product else None,
                    "exception_type": exception_name,
                    "review_status": state,
                    "work_status": work_status,
                    "latest_outcome": latest.outcome if latest else None,
                    "resolution_ref": latest.resolution_ref if latest else None,
                    "evidence_ref": latest.evidence_ref if latest else None,
                    "notes": latest.notes if latest else None,
                    "reviewed_at": latest.created_at if latest else None,
                    "review_event_count": len(history_by_key.get((flagged_product_id, exception_name), [])),
                    "review_history": history_by_key.get((flagged_product_id, exception_name), []),
                })
    items.sort(key=lambda item: (
        item["snapshot_as_of"], item["snapshot_id"], item["sku"] or "",
        item["exception_type"]
    ), reverse=True)
    counts = {"unreviewed": 0, "reviewed": 0, "open": 0, "resolved": 0}
    by_market: dict[str, int] = {}
    by_type: dict[str, int] = {}
    for item in items:
        counts[item["review_status"]] += 1
        counts[item["work_status"]] += 1
        by_market[item["country"]] = by_market.get(item["country"], 0) + 1
        by_type[item["exception_type"]] = by_type.get(item["exception_type"], 0) + 1
    return {
        "items": items,
        "summary": {
            "total": len(items), "unreviewed": counts["unreviewed"],
            "reviewed": counts["reviewed"], "open": counts["open"],
            "resolved": counts["resolved"], "by_market": by_market,
            "by_exception_type": by_type
        },
        "source_snapshots_are_immutable": True,
        "next_cursor": next_cursor,
        "has_more": has_more,
        "page_size": page_size,
        "summary_scope": "page",
    }
