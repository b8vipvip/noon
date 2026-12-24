import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.main import app


@pytest.fixture()
def client(monkeypatch):
    test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    TestingSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(test_engine)

    def override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    from app import main
    monkeypatch.setattr(main.settings, "environment", "test")
    monkeypatch.setattr(main.settings, "admin_token", "test-token")
    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    Base.metadata.drop_all(test_engine)
    test_engine.dispose()


def headers():
    return {"Authorization": "Bearer test-token"}


def test_admin_auth_required(client):
    assert client.get("/api/v1/tasks").status_code == 401
    assert client.get("/api/v1/tasks", headers=headers()).status_code == 200


def test_create_is_idempotent(client):
    body = {"title": "首批头巾选品研究", "task_type": "research", "payload": {"market": "KSA"}}
    first = client.post("/api/v1/tasks", json=body, headers={**headers(), "Idempotency-Key": "research-001"})
    second = client.post("/api/v1/tasks", json=body, headers={**headers(), "Idempotency-Key": "research-001"})
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert len(client.get("/api/v1/tasks", headers=headers()).json()) == 1


def test_approval_transition_and_audit(client):
    created = client.post("/api/v1/tasks", json={"title": "商品草稿", "task_type": "product_draft"}, headers=headers()).json()
    task_id = created["id"]
    approved = client.post(f"/api/v1/tasks/{task_id}/approve", headers=headers())
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert client.post(f"/api/v1/tasks/{task_id}/approve", headers=headers()).status_code == 409
    events = client.get("/api/v1/audit-events", params={"task_id": task_id}, headers=headers()).json()
    assert [e["action"] for e in reversed(events)] == ["task.created", "task.approved"]


def test_cancel_pending_and_approved_only(client):
    pending = client.post("/api/v1/tasks", json={"title": "待取消", "task_type": "research"}, headers=headers()).json()
    assert client.post(f"/api/v1/tasks/{pending['id']}/cancel", headers=headers()).json()["status"] == "cancelled"
    approved = client.post("/api/v1/tasks", json={"title": "审批后取消", "task_type": "research"}, headers=headers()).json()
    client.post(f"/api/v1/tasks/{approved['id']}/approve", headers=headers())
    assert client.post(f"/api/v1/tasks/{approved['id']}/cancel", headers=headers()).json()["status"] == "cancelled"
    assert client.post(f"/api/v1/tasks/{approved['id']}/cancel", headers=headers()).status_code == 409
