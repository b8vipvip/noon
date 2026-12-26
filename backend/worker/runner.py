import json
import logging
import os
import signal
import threading
import time
from typing import Any

import httpx

from .handlers import execute_task


logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("noon-ops-worker")
STOP = threading.Event()


def stop_handler(signum, frame):
    STOP.set()


def main():
    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)
    api_url = os.getenv("NOON_OPS_API_URL", "http://127.0.0.1:18082").rstrip("/")
    token = os.getenv("WORKER_TOKEN", "")
    worker_id = os.getenv("WORKER_ID", "noon-worker-01")
    poll_seconds = max(2, min(int(os.getenv("WORKER_POLL_SECONDS", "5")), 60))
    lease_seconds = max(60, min(int(os.getenv("WORKER_LEASE_SECONDS", "600")), 3600))
    if not token:
        raise SystemExit("WORKER_TOKEN is required")
    headers = {"X-Worker-Token": token}
    client = httpx.Client(base_url=api_url, headers=headers, timeout=httpx.Timeout(15.0))
    log.info("worker started id=%s api=%s", worker_id, api_url)

    while not STOP.is_set():
        try:
            response = client.post("/api/v1/worker/claim", json={"worker_id": worker_id})
            if response.status_code == 503:
                log.error("worker API disabled: WORKER_TOKEN is not configured on API")
                STOP.wait(30)
                continue
            if response.status_code == 401:
                log.error("worker authentication rejected; check server-side credential configuration")
                STOP.wait(30)
                continue
            response.raise_for_status()
            task = response.json().get("task")
            if not task:
                STOP.wait(poll_seconds)
                continue
            task_id = int(task["id"])
            claim_token = str(task.get("claim_token") or "")
            if len(claim_token) != 32:
                log.error("claim response missing fencing token task_id=%s", task_id)
                STOP.wait(poll_seconds)
                continue
            task_type = str(task["task_type"])
            payload = task.get("payload") or {}
            try:
                client.post(f"/api/v1/worker/tasks/{task_id}/logs",
                            json={"worker_id": worker_id, "claim_token": claim_token, "event_code": "TASK_STARTED",
                                  "message": "Worker 已领取并开始处理任务"})
            except httpx.HTTPError:
                log.warning("could not append start log task_id=%s", task_id)
            heartbeat_stop = threading.Event()

            def heartbeat():
                interval = max(20, min(lease_seconds // 3, 120))
                while not heartbeat_stop.wait(interval) and not STOP.is_set():
                    try:
                        r = client.post(f"/api/v1/worker/tasks/{task_id}/heartbeat", json={"worker_id": worker_id, "claim_token": claim_token})
                        if r.status_code != 200:
                            log.error("lease lost task_id=%s status=%s", task_id, r.status_code)
                            return
                    except httpx.HTTPError as exc:
                        log.warning("heartbeat request failed task_id=%s error=%s", task_id, type(exc).__name__)

            thread = threading.Thread(target=heartbeat, daemon=True)
            thread.start()
            try:
                result = execute_task(task_type, payload)
                try:
                    client.post(f"/api/v1/worker/tasks/{task_id}/logs",
                                json={"worker_id": worker_id, "claim_token": claim_token, "event_code": "TASK_HANDLER_COMPLETED",
                                      "message": "本地任务处理器执行完成，等待状态回执"})
                except httpx.HTTPError:
                    log.warning("could not append completion log task_id=%s", task_id)
                heartbeat_stop.set()
                thread.join(timeout=2)
                r = client.post(f"/api/v1/worker/tasks/{task_id}/complete",
                                json={"worker_id": worker_id, "claim_token": claim_token, "result": result})
                r.raise_for_status()
                log.info("task completed id=%s type=%s", task_id, task_type)
            except Exception as exc:
                heartbeat_stop.set()
                thread.join(timeout=2)
                code = str(exc) if isinstance(exc, ValueError) else "HANDLER_ERROR"
                try:
                    client.post(f"/api/v1/worker/tasks/{task_id}/logs",
                                json={"worker_id": worker_id, "claim_token": claim_token, "event_code": "TASK_HANDLER_FAILED",
                                      "message": "任务处理器失败，错误码：" + code[:64]})
                except httpx.HTTPError:
                    log.warning("could not append failure log task_id=%s", task_id)
                message = "任务参数或处理器执行失败" if code != "UNSUPPORTED_TASK_TYPE" else "任务类型不在允许列表中"
                try:
                    r = client.post(f"/api/v1/worker/tasks/{task_id}/fail",
                                    json={"worker_id": worker_id, "claim_token": claim_token, "error_code": code[:64], "message": message})
                    r.raise_for_status()
                except httpx.HTTPError:
                    log.exception("could not report task failure id=%s", task_id)
                log.warning("task failed id=%s type=%s code=%s", task_id, task_type, code)
        except httpx.HTTPError as exc:
            log.warning("API request failed error=%s", type(exc).__name__)
            STOP.wait(poll_seconds)
        except Exception:
            log.exception("worker loop error")
            STOP.wait(poll_seconds)

    client.close()
    log.info("worker stopped")


if __name__ == "__main__":
    main()
