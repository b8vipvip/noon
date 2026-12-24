# Noon AI Operations API

- Admin auth: Bearer token.
- Task lifecycle: pending -> approved -> running -> succeeded | failed | cancelled. This release implements creation, approval and cancellation; worker execution is not yet enabled.
- POST /api/v1/tasks accepts optional Idempotency-Key (max 128 chars) to prevent duplicate task creation.
- GET /api/v1/audit-events returns append-only task lifecycle events.
- Approval/cancellation are atomic status-guarded transitions; illegal repeats return 409.
- Existing SQLite database is upgraded additively at startup with a nullable unique idempotency_key. Audit events use a new table; existing task records remain intact.
- No Noon store write action is executed by this service yet.
