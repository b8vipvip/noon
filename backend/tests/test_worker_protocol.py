from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
import pytest

from app.db import Base, get_db
from app.main import app


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(engine)

    def override_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    from app import main
    monkeypatch.setattr(main.settings, "environment", "test")
    monkeypatch.setattr(main.settings, "admin_token", "admin-test")
    monkeypatch.setattr(main.settings, "worker_token", "worker-test")
    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def admin():
    return {"Authorization": "Bearer admin-test"}


def worker():
    return {"X-Worker-Token": "worker-test"}


def create_approved(client):
    created = client.post("/api/v1/tasks", json={
        "title": "生成商品资料草稿", "task_type": "product_draft"
    }, headers=admin()).json()
    approved = client.post(f"/api/v1/tasks/{created['id']}/approve", headers=admin())
    assert approved.status_code == 200
    return created["id"]


def test_worker_authentication_and_claim_only_approved(client):
    pending = client.post("/api/v1/tasks", json={
        "title": "未审批", "task_type": "research"
    }, headers=admin()).json()
    assert client.post("/api/v1/worker/claim", json={"worker_id": "worker-a"}).status_code == 401
    assert client.post("/api/v1/worker/claim", json={"worker_id": "worker-a"},
                       headers=worker()).json() == {"task": None}
    approved_id = create_approved(client)
    claimed = client.post("/api/v1/worker/claim", json={"worker_id": "worker-a"},
                          headers=worker()).json()["task"]
    assert claimed["id"] == approved_id
    assert claimed["status"] == "running"
    assert claimed["attempt_count"] == 1
    assert claimed["worker_id"] == "worker-a"


def test_worker_cannot_finish_another_workers_task(client):
    task_id = create_approved(client)
    claimed = client.post("/api/v1/worker/claim", json={"worker_id": "worker-a"},
                          headers=worker()).json()["task"]
    assert claimed["id"] == task_id
    denied = client.post(f"/api/v1/worker/tasks/{task_id}/complete",
                         json={"worker_id": "worker-b", "result": {"ok": True}},
                         headers=worker())
    assert denied.status_code == 409
    assert client.get(f"/api/v1/tasks/{task_id}", headers=admin()).json()["status"] == "running"


def test_worker_completion_is_terminal_and_audited(client):
    task_id = create_approved(client)
    client.post("/api/v1/worker/claim", json={"worker_id": "worker-a"}, headers=worker())
    completed = client.post(f"/api/v1/worker/tasks/{task_id}/complete",
                            json={"worker_id": "worker-a", "result": {"draft_id": "local-123"}},
                            headers=worker())
    assert completed.status_code == 200
    assert completed.json()["status"] == "succeeded"
    assert completed.json()["result"] == {"draft_id": "local-123"}
    duplicate = client.post(f"/api/v1/worker/tasks/{task_id}/complete",
                            json={"worker_id": "worker-a", "result": {}}, headers=worker())
    assert duplicate.status_code == 409
    events = client.get("/api/v1/audit-events", params={"task_id": task_id}, headers=admin()).json()
    assert {e["action"] for e in events} >= {"task.created", "task.approved", "task.claimed", "task.succeeded"}
    assert all(e["actor"] == "admin" for e in events if e["action"] in {"task.created", "task.approved"})
    assert all(e["actor"] == "worker:worker-a" for e in events if e["action"] in {"task.claimed", "task.succeeded"})


def test_worker_failure_records_sanitized_code(client):
    task_id = create_approved(client)
    client.post("/api/v1/worker/claim", json={"worker_id": "worker-a"}, headers=worker())
    failed = client.post(f"/api/v1/worker/tasks/{task_id}/fail",
                         json={"worker_id": "worker-a", "error_code": "UPSTREAM_TIMEOUT",
                               "message": "Noon adapter timed out"},
                         headers=worker())
    assert failed.status_code == 200
    assert failed.json()["status"] == "failed"
    assert failed.json()["result"]["error_code"] == "UPSTREAM_TIMEOUT"


def test_worker_heartbeat_requires_current_owner(client):
    task_id = create_approved(client)
    client.post("/api/v1/worker/claim", json={"worker_id": "worker-a"}, headers=worker())
    wrong = client.post(f"/api/v1/worker/tasks/{task_id}/heartbeat",
                        json={"worker_id": "worker-b"}, headers=worker())
    assert wrong.status_code == 409
    renewed = client.post(f"/api/v1/worker/tasks/{task_id}/heartbeat",
                          json={"worker_id": "worker-a"}, headers=worker())
    assert renewed.status_code == 200
    assert renewed.json()["status"] == "running"
    assert renewed.json()["lease_seconds"] >= 60


def test_worker_logs_are_owner_scoped_and_secrets_redacted(client):
    task_id = create_approved(client)
    client.post("/api/v1/worker/claim", json={"worker_id": "worker-a"}, headers=worker())
    wrong = client.post(f"/api/v1/worker/tasks/{task_id}/logs",
                        json={"worker_id": "worker-b", "event_code": "TASK_STARTED",
                              "message": "started"}, headers=worker())
    assert wrong.status_code == 409
    logged = client.post(f"/api/v1/worker/tasks/{task_id}/logs",
                         json={"worker_id": "worker-a", "event_code": "TASK_STARTED",
                               "message": "Bearer abc123 token=secret-value password:secret2\ncontinued"},
                         headers=worker())
    assert logged.status_code == 201
    message = logged.json()["message"]
    assert "abc123" not in message
    assert "secret-value" not in message
    assert "secret2" not in message
    assert "\n" not in message
    rows = client.get(f"/api/v1/tasks/{task_id}/logs", headers=admin()).json()
    assert len(rows["items"]) == 1
    assert rows["items"][0]["worker_id"] == "worker-a"


def test_admin_task_logs_require_authentication(client):
    assert client.get("/api/v1/tasks/1/logs").status_code == 401


def test_task_logs_use_stable_cursor_pagination(client):
    task_id = create_approved(client)
    client.post("/api/v1/worker/claim", json={"worker_id": "worker-a"}, headers=worker())
    for index in range(3):
        response = client.post(f"/api/v1/worker/tasks/{task_id}/logs",
                               json={"worker_id": "worker-a", "event_code": "PROGRESS",
                                     "message": f"step {index}"}, headers=worker())
        assert response.status_code == 201
    first = client.get(f"/api/v1/tasks/{task_id}/logs?limit=2", headers=admin()).json()
    assert len(first["items"]) == 2
    assert first["next_before_id"] is not None
    second = client.get(f"/api/v1/tasks/{task_id}/logs?limit=2&before_id={first['next_before_id']}",
                        headers=admin()).json()
    assert len(second["items"]) == 1
    assert second["next_before_id"] is None
    assert first["items"][-1]["id"] > second["items"][0]["id"]
