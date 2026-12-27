# Worker lease protocol (v0.3)

The worker protocol is deliberately a transport/state protocol only. It does not execute arbitrary shell commands, browse arbitrary URLs, or perform Noon seller mutations.

## Authentication
- Separate `WORKER_TOKEN` from the administrator `ADMIN_TOKEN`.
- Send it in `X-Worker-Token`.
- If unset, worker routes return HTTP 503 (fail closed).
- Worker IDs are 1–128 characters from `A-Z a-z 0-9 . _ : -`.

## Flow
1. An administrator creates a task (pending).
2. An administrator explicitly approves it (approved).
3. Worker calls `POST /api/v1/worker/claim` with its worker_id. Only approved tasks can be claimed.
4. A successful claim atomically changes approved -> running, binds worker_id and claimed_at, increments attempt_count, and writes an audit event.
5. Worker calls complete or fail. Only the currently assigned worker can finish the task.
6. Expired running leases can be reclaimed after `WORKER_LEASE_SECONDS` (default 600; clamped to 60–3600).

## Endpoints
- `POST /api/v1/worker/claim` body: `{"worker_id":"ops-worker-01"}`
- `POST /api/v1/worker/tasks/{id}/complete` body: `{"worker_id":"ops-worker-01","result":{}}`
- `POST /api/v1/worker/tasks/{id}/fail` body: `{"worker_id":"ops-worker-01","error_code":"UPSTREAM_TIMEOUT","message":"..." }`

## Safety
- Worker token is separate from admin token.
- Claim is only possible after admin approval.
- A worker cannot complete or fail another worker's task.
- State transitions are conditional SQL updates to prevent duplicate claims/finishes.
- A lease recovery increments attempt_count and reassigns the worker.
- Actual Noon API operations must be implemented as narrowly scoped task handlers with per-handler schemas and explicit approval requirements before enabling any write action.


## Claim-generation fencing (v0.4)
- Every successful claim response includes a fresh 32-character lowercase hexadecimal `claim_token`. The token is a per-claim fencing value, not a worker identity.
- Worker heartbeat, logs, complete, and fail requests must include both `worker_id` and the returned `claim_token`.
- The API validates the token in both the ownership check and conditional SQL mutation. A reclaimed task receives a new token, including when the same worker_id reclaims it. Old executions therefore cannot renew the lease, append logs, complete, or fail the new attempt.
- Existing task rows are upgraded additively with a nullable `claim_token` column. New claims always create a token. Upgrade API and worker runner together; pre-v0.4 worker clients do not satisfy the new request contract.

## PostgreSQL queue concurrency (v0.5)
- The queue is stored in the relational database; Redis is not required for the current task lifecycle.
- On PostgreSQL, claim candidate selection uses FOR UPDATE SKIP LOCKED so concurrent workers skip rows already locked by another claimant and can process different tasks in parallel.
- The (status, claimed_at) index supports approved-task and expired-lease scans. Claim state changes remain conditional SQL updates and every attempt is protected by its own fencing token.
- SQLite ignores row-lock clauses and remains a single-node transition backend. Deploy PostgreSQL before relying on multi-worker row-level locking. Redis may be reconsidered only for a separately justified broker/cache/event workload.

## Queue and Redis deployment decision
- PostgreSQL is the durable source of truth for task state, audit events, claim leases and worker fencing tokens.
- Concurrent PostgreSQL workers use `FOR UPDATE SKIP LOCKED`; this is sufficient for the current queue and avoids split-brain state between Redis and SQL.
- Redis is not part of the claim/acknowledgement path. It remains an optional cache/event component and is disabled by default in Compose (`--profile cache`) until a measured workload justifies it.
- Do not move task state to Redis or introduce dual-write. Any future broker must preserve database-backed approvals, idempotency, audit and fencing semantics.
