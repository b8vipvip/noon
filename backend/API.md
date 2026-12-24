# Noon AI Operations API

- Admin auth: Bearer token.
- Task lifecycle: pending -> approved -> running -> succeeded | failed | cancelled. This release implements creation, approval and cancellation; worker execution is not yet enabled.
- POST /api/v1/tasks accepts optional Idempotency-Key (max 128 chars) to prevent duplicate task creation.
- GET /api/v1/audit-events returns append-only task lifecycle events.
- Approval/cancellation are atomic status-guarded transitions; illegal repeats return 409.
- Existing SQLite database is upgraded additively at startup with a nullable unique idempotency_key. Audit events use a new table; existing task records remain intact.
- No Noon store write action is executed by this service yet.

- `POST /api/v1/worker/tasks/{id}/logs`: worker-owned, running-task-only lifecycle log append. Event code and message are bounded; bearer/token/password/API-key patterns are redacted before storage.
- `GET /api/v1/tasks/{id}/logs`: admin-only, newest-first bounded task log query (max 500) and cursor pagination using `before_id`/`next_before_id`.


## 供应商、商品、采购与库存（管理员鉴权）
- `POST/GET /api/v1/suppliers`：供应商资料创建与列表。
- `POST/GET /api/v1/products`：SKU 商品主档创建与列表。
- `POST/GET /api/v1/purchase-orders`：创建采购草稿及查询采购单；创建时核验供应商和 SKU，按行计算总金额。
- `POST /api/v1/purchase-orders/{id}/approve`：仅 draft 状态可审批。
- `POST /api/v1/purchase-orders/{id}/receive`：仅审批后的采购单可收货；必须提供 `Idempotency-Key`，支持分批收货，禁止超量，收货入库写入不可变库存流水。
- `GET /api/v1/inventory`：按 SKU 汇总库存流水得到当前库存。库存不直接覆盖写入，后续调整必须通过新增流水实现。

当前模块只记录采购和库存，不连接供应商付款、Noon 商品发布或 FBN 外部 API。
