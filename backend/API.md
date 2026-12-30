# Noon AI Operations API

- Admin auth: Bearer token.
- Task lifecycle: pending -> approved -> running -> succeeded | failed | cancelled. This release implements creation, approval and cancellation; worker execution is not yet enabled.
- POST /api/v1/tasks accepts optional Idempotency-Key (max 128 chars) to prevent duplicate task creation.
- GET /api/v1/audit-events returns append-only task lifecycle events.
- Approval/cancellation are atomic status-guarded transitions; illegal repeats return 409.
- Existing SQLite database is upgraded additively at startup with a nullable unique idempotency_key. Audit events use a new table; existing task records remain intact.
- No Noon store write action is executed by this service yet.


## Noon API integration (read-only first)

- `GET /api/v1/noon/credentials`: returns only configured state, a masked key-id hint and project code; never returns private_key.
- `PUT /api/v1/noon/credentials`: accepts the Noon service-account JSON fields `key_id`, `project_code`, `private_key` over HTTPS. Requires admin Bearer authentication.
- Credentials are encrypted with Fernet and stored under `/var/lib/noon-ops/noon-credentials.enc`; the encryption key is generated on first save and stored separately at `/var/lib/noon-ops/noon-credentials.fernet`. Both files use mode 0600 and are owned by the API service account.
- `POST /api/v1/noon/test-connection`: signs an RS256 JWT using the documented `sub=key_id`, current Unix-second `iat`, and unique `jti` claims, then checks the authenticated `/identity/v1/whoami` endpoint. Noon rejects `iat` values more than five minutes ahead of or behind its API clock; keep server time synchronized. Follow Noon’s documented claim set rather than adding an unsupported `exp` claim. The response confirms `identity_verified` and returns the project code only; raw whoami account/person fields are not exposed.
- `POST /api/v1/noon/warehouses/list`: read-only Warehouse Platform listing with a maximum of 10 pages per request. Optional body fields are `fulfillment_system_code` and `next_token`; the response returns `warehouses`, `pages`, `has_more` and the continuation `next_token`. Submit that cursor in the next request to continue pagination.
- Warehouse listing is informational only. It does not prove that a listed warehouse accepts FBN inbound inventory or expose an FBN appointment/ASN workflow; continue to use Seller Lab for actual FBN fulfillment-center selection and inbound operations.
- Product catalog creation is enabled only through the explicit Noon Content API submit endpoint; price, stock, order and shipment writes remain disabled.

- `POST /api/v1/noon/pricing/get`: read-only BatchGetPricing for 1–100 partner SKU + country pairs (`sa`, `ae`, `eg`); each item status must be checked independently.


## FBN-specific operating boundary

The seller's fulfillment model is FBN (Fulfilled by noon), not FBPI. Do not use the Warehouse Platform ListWarehouses endpoint or Stock API as an FBN inbound workflow: those warehouse/stock APIs are designed around partner-managed warehouses and FBPI. FBN inventory is managed by noon after the seller sends stock to a noon fulfillment center.

The FBN inbound flow remains Seller Lab-driven:
1. Create an ASN from the FBN section using catalog selection or the official CSV template.
2. Check product maximum accepted quantity and complete dimensions/weight.
3. Keep storage classifications separate as required; request extra storage if needed.
4. Seal the ASN, then schedule an available fulfillment-center slot.
5. Print transfer documents and ship to the selected center.
6. Track Handed Over -> Receiving -> Putaway in Progress -> GRN Completed; reconcile accepted/rejected/unidentified quantities from the GRN.

This application may prepare draft SKU/quantity and costing data, but must not claim to create, seal, schedule, cancel or amend an FBN ASN through the current public API integration. The current documented API domains do not expose an FBN ASN creation endpoint. Keep all such actions manual in Seller Lab until Noon publishes and grants an applicable API.

Read-only endpoints implemented:
- POST /api/v1/noon/pricing/get — current price, MSRP and active state for KSA/UAE.
- POST /api/v1/noon/offers/get — offer details for a Partner SKU across countries.
- GET /api/v1/noon/credentials — masked credential status only.

The POST /api/v1/noon/warehouses/list endpoint is retained only as an explicitly FBPI-oriented diagnostic and is not part of the FBN workflow. The Stock API write operation remains unimplemented and disabled.

- `POST /api/v1/products` and `PUT /api/v1/products/{id}/dimensions`: maintain local FBN preparation metadata (PBarcode, length/width/height in cm, weight in kg); this does not create or modify a Noon listing.
- Existing `products` tables are migrated additively with nullable FBN dimension columns and a unique PBarcode index.

- `POST /api/v1/fbn/asn-readiness`: local-only FBN inbound preflight for up to 100 SKU/quantity lines; checks PBarcode, dimensions, weight and local stock. It explicitly never creates or submits a Noon ASN.


## Noon Content API — new product catalog submission

- POST /api/v1/noon/content/categories/list: retrieve Noon catalog category codes.
- POST /api/v1/noon/content/category-attributes: retrieve the mandatory/optional attribute contract for one valid category.
- POST /api/v1/noon/content/products/upsert: submit one new product or product group using a unique partner_sku, brand, official category, public HTTPS product images and category attributes. The API sends the required X-Project header. A reused partner_sku is an update, not a new listing; the console requires explicit confirmation before submission.
- POST /api/v1/noon/content/products/status: retrieve content completeness, image review and QC state by sku_parent.
- The live Shemagh category discovered from Noon is apparel-traditional_wear-shemagh (51 attributes; mandatory fields: product_title, department). Do not copy another seller's brand, images or unverified specifications.
- A successful UpsertProduct response does not mean the product is live. Noon requires 100% mandatory content completeness, at least one image that passes review and is visible, and QC approval. status_id: 3 means the product was stored with content issues; keep the returned sku_parent and inspect GetContent.
- The seller must provide a unique Partner SKU, valid brand/no-brand value, bilingual titles and original/authorized public product image. Material, size, origin and other facts must match the actual sourced item.
- The Content API write endpoint is for catalog listing creation/update only. It does not create a price offer, set price, update stock or create an FBN ASN.


- POST /api/v1/noon/product-images: authenticated supplier-image upload (JPEG/PNG/WebP only, 8 MB maximum); random server-side filename, image bytes checked by signature, audit event recorded. Public image serving is restricted to /product-images/ only; the credentials and database directories are not exposed.


## Profitability and FBN inbound planning
- POST /api/v1/profit/calculate — calculate one scenario without saving; accepts KSA (SAR) or UAE (AED), explicit editable VAT assumption, referral/fulfilment/storage/advertising/return and logistics costs.
- POST /api/v1/profit/scenarios — save a scenario and append an audit event.
- GET /api/v1/profit/scenarios — list saved scenarios.
- GET /api/v1/dashboard/summary — authenticated local operational counters; explicitly reports live_order_sync=false until a documented Noon order API adapter is implemented.
- POST /api/v1/fbn/inbound-plans — create an internal plan with 1–100 SKU lines; this does not create a Noon ASN.
- POST /api/v1/fbn/inbound-plans/{plan_id}/procurement-sources — immutably map planned SKU quantities to received purchase-order lines using a source reference. SKU must match; mapped quantity cannot exceed either the FBN plan line or the PO line's received quantity. Exact retries return already_recorded=true; changed retries conflict. On PostgreSQL the plan-line locks are acquired before the source-reference lookup so simultaneous identical retries replay the committed batch and changed payloads (even disjoint PO lines) cannot append to it.
- GET /api/v1/fbn/inbound-plans/{plan_id}/procurement-sources — list linked supplier, purchase order, receipt and landed-cost coverage.
- GET /api/v1/reports/fbn-procurement-traceability.csv — export plan-to-PO source mappings, unmapped plan quantities, received and landed-costed PO quantities, and landed-cost allocation references; optional plan_id, country and purchase_order_id filters.
- The traceability CSV is grain-safe: `row_type=plan_line_summary` emits each plan/SKU's planned, mapped, unmapped and GRN quantities exactly once; `row_type=procurement_source` emits one row per PO source mapping with GRN columns blank. Aggregate GRN totals only from summary rows and procurement quantities only from source rows.
- The traceability export also joins per-SKU GRN accepted/rejected/unidentified quantities, later identified-accepted/identified-rejected resolutions and physically recorded rejected returns. It shows unresolved GRN and rejected-return quantities separately; blank fields mean no GRN has been recorded, not zero.


- GET /api/v1/fbn/inbound-plans and GET /api/v1/fbn/inbound-plans/{id} — retrieve internal plans.
- Each inbound plan detail line also includes procurement mapping status, mapped/unmapped quantities, and source PO/supplier/receipt/landed-cost coverage. Source mapping transactions lock the affected plan and purchase-order lines in deterministic ID order before checking cumulative limits, preventing concurrent requests from oversubscribing the same rows on databases that support row-level locks.

- POST /api/v1/fbn/inbound-plans/{id}/transition — enforce the local plan state machine and require a real Seller Lab ASN reference before recording seller_lab_created.
- Allowed internal plan lifecycle: draft -> ready_for_seller_lab -> seller_lab_created -> handed_over -> receiving -> grn_completed; draft/ready_for_seller_lab may be cancelled.
- The app does not claim to create, seal, schedule, amend or cancel an official FBN ASN. Official ASN creation and appointment remain in Noon Seller Lab until Noon exposes a documented, authorized API.
- Profit results are management estimates only. Actual VAT status, fee rates, import VAT recovery and customs liability must be confirmed for the seller's actual structure.


## Operational CSV reports
- GET /api/v1/reports/products.csv — export local SKU and FBN product metadata.
- GET /api/v1/reports/purchase-orders.csv — export purchase order lines, supplier, quantities and unit costs.
- GET /api/v1/reports/fbn-inbound-plans.csv — export internal FBN preparation plan lines and real Seller Lab ASN references.\n
- `GET /api/v1/reports/fbn-inbound-plans.csv?plan_id={id}&country={sa|ae}` also exports PBarcode, product name, dimensions, weight, current local stock, reservations held by other active plans, available stock, per-SKU sufficiency, and overall plan readiness. Filters are optional and combinable; unknown plan IDs return 404 and invalid/mismatched filters return 422.
- This enriched CSV is an internal Seller Lab preparation worksheet, not an official Noon ASN template or ASN submission. It does not reserve Noon warehouse capacity or alter stock.
- GET /api/v1/reports/profit-scenarios.csv — export scenario inputs and calculated contribution results.
- All exports require admin authentication, are read-only, and return UTF-8 BOM CSV for spreadsheet compatibility. They contain local operations data only; they do not represent a Noon settlement or live orders export.


## Noon official Reports API integration
- GET /api/v1/noon/reports/categories — read the export categories actually enabled for the connected Noon Service Account via GET /impex/v1/export/category/list.
- GET /api/v1/noon/reports/exports — list locally tracked export requests.
- POST /api/v1/noon/reports/exports — create an official Noon export using POST /impex/v1/export/create. Requires explicit `confirm: true`; request parameters are bounded and the export code is audited/persisted.
- POST /api/v1/noon/reports/exports/{export_code}/refresh — query POST /impex/v1/export/status, persist the status and return the current download URL to the authenticated admin.
- The export category list is authoritative for the connected project. Do not assume a sales/orders category exists until the API returns it. Official report export creation is a live Noon write that creates a report job; it does not alter listings, price, stock or orders.


Noon Reports parameter shape: the category response's `params.fields` object is a field schema. The `CreateExport` request's `params` value itself must be a flat object keyed by those field names, e.g. `{"from_date":"2026-12-23","to_date":"2026-12-23"}`; do not wrap request values in another `fields` object. A live one-day FBN order export completed successfully with this flat shape.


## Inventory adjustment approval
- `POST /api/v1/inventory/adjustments` creates an auditable draft adjustment; it does not change stock.
- `GET /api/v1/inventory/adjustments` lists adjustment requests.
- `POST /api/v1/inventory/adjustments/{id}/approve` performs the explicit approval, rejects negative resulting stock, and writes one immutable inventory movement with a stable per-adjustment idempotency key.
- Repeated approval is rejected with HTTP 409; the stock ledger is the only source of on-hand quantity.


## Inventory ledger history and draft cancellation
- `GET /api/v1/inventory/movements` returns authenticated newest-first ledger history with optional `product_id`, bounded `limit` and `before_id` cursor pagination.
- `POST /api/v1/inventory/adjustments/{id}/cancel` cancels a draft adjustment only. Approved or already-cancelled requests return HTTP 409; cancellation never writes an inventory movement.


## FBN GRN reconciliation
- `POST /api/v1/fbn/inbound-plans/{id}/grn-reconciliation` records the Seller Lab GRN quantities for every planned SKU: accepted, rejected and unidentified. The three quantities must sum exactly to the planned quantity for each SKU; duplicate or partial submissions are rejected.
- `GET /api/v1/fbn/inbound-plans/{id}/grn-reconciliation` returns the persisted per-SKU and aggregate reconciliation.
- Transitioning an inbound plan to `grn_completed` is blocked until a complete reconciliation exists. This is a local record of Seller Lab results only; it does not create an ASN or alter local inventory automatically.


## Purchase order cancellation and receipt reconciliation
- `POST /api/v1/purchase-orders/{id}/cancel` cancels draft purchase orders only. Approved, partially received, received or already-cancelled orders return HTTP 409. Cancellation is audited and never writes inventory movements.
- Purchase order creation rejects duplicate product lines; combine quantities for the same SKU into one line.
- `GET /api/v1/reports/purchase-orders.csv` now includes remaining quantity, received value and remaining value per SKU line. Values use the purchase order currency and do not convert FX.


## FBN local readiness preflight
- `GET /api/v1/fbn/inbound-plans/{id}/readiness` returns a read-only per-SKU readiness report including dimensions/PBarcode, on-hand quantity, quantities committed by other active local FBN plans and available quantity for this plan.
- Transitioning a plan to `ready_for_seller_lab` acquires the same deterministic SKU-row locks as handover before recalculating availability; concurrent plans cannot both reserve the same available stock on PostgreSQL. Active local plans in `ready_for_seller_lab` or `seller_lab_created` are counted as commitments; after handover, stock is already deducted from the ledger and is not reserved again.
- This is a local planning guard, not a reservation in Noon Seller Lab and not a guarantee of physical warehouse stock. Concurrent plan approvals still require transactional serialization before production use.


## FBN handover inventory ledger
- Confirming `handed_over` rechecks on-hand stock against other plans still awaiting handover, then writes one negative inventory movement per SKU using the idempotency key `fbn-handover:{plan_id}:{product_id}` in the same database transaction as the status transition.
- Plans in `handed_over` or `receiving` are no longer counted as local reservations because their units have been deducted from local stock. This prevents double counting.
- If stock changed after readiness approval, handover is rejected with `FBN_HANDOVER_STOCK_CHANGED`; the operator must reconcile stock and retry.
- The movement records transfer out of local stock only. GRN accepted/rejected/unidentified quantities remain a separate reconciliation record and do not automatically alter local inventory again.


## SKU-level stock concurrency
- FBN handover locks all affected product rows in ascending product ID order before reading stock and posting outbound movements. Manual inventory-adjustment approval acquires the same product-row lock before validating the resulting stock.
- On PostgreSQL, these `SELECT ... FOR UPDATE` locks serialize competing local stock mutations for the same SKU and reduce cross-plan over-allocation/deadlock risk. All stock-changing workflows must follow this lock order to preserve the guarantee.
- SQLite does not implement row-level `FOR UPDATE`; SQLite tests cover sequential business invariants only. Production concurrency guarantees require PostgreSQL and the shared lock discipline.


## FBN warehouse snapshot exception review export
- `GET /api/v1/fbn/warehouse-snapshots/{snapshot_id}/exceptions` returns current exception rows, append-only review history, and a summary grouped by latest review outcome, exception type, and actionable work status. Each row exposes `work_status` (`open` or `resolved`); only `corrected_at_source`, `accepted_variance`, and `false_positive` are terminal resolution outcomes. `investigating`, `confirmed`, and unreviewed exceptions remain open. The summary keeps legacy `reviewed`/`unreviewed` counts and adds `open`, `resolved`, and `by_work_status`; an unmatched SKU is reported separately and is never treated as zero stock.
- `GET /api/v1/reports/fbn-warehouse-snapshot-exception-reviews.csv` exports the immutable review-event history with snapshot, market, SKU, exception type, outcome, resolution/evidence references, notes, actor and timestamp.
- Optional `country` (`sa` or `ae`) and `snapshot_id` filters may be combined. Unknown snapshots return 404; a market/snapshot mismatch or invalid market returns 422. The export is admin-only and read-only; it does not change warehouse snapshots or local inventory.

## FBN GRN reconciliation export
- `GET /api/v1/reports/fbn-grn-reconciliation.csv` exports one row per planned SKU across inbound plans, including country, internal status, Seller Lab ASN reference, planned quantity and GRN accepted/rejected/unidentified quantities.
- Both FBN GRN reconciliation and procurement traceability CSVs retain immutable `submitted_*` quantities from the original GRN submission alongside current accepted/rejected/unidentified balances after later resolution events. The `submitted_*` fields are plan/SKU summary values and are not repeated on procurement-source detail rows.

- Optional `plan_id` and `country` filters can be combined. The report also includes unidentified-quantity resolution outcomes/references, rejected goods physically returned, rejected quantity not yet returned, and unidentified quantity remaining.
- Resolution and return columns are sourced from local resolution and rejected-return records. They do not imply Noon warehouse stock has been adjusted or that an external return was accepted by Noon.
- Rows for plans that have not yet recorded GRN are retained with blank reconciliation fields, making the export useful as an outstanding-receipt checklist.
- Optional `plan_id` filters to one inbound plan; an unknown plan returns 404. The export is read-only and does not change inventory or GRN records.


## Purchase landed-cost allocation
- `POST /api/v1/procurement/landed-cost/allocate` calculates per-SKU landed costs without posting inventory or creating a purchase receipt.
- Inputs include currency (SAR/AED/CNY), SKU quantities, purchase unit cost and shared shipping/customs/handling costs. Shared costs may be allocated by purchase value, quantity or total SKU weight.
- Every shared-cost component is allocated in cents using the largest-remainder method, so per-SKU allocations exactly reconcile to the submitted total even when fractional shares occur. Weight allocation requires a positive unit weight for every SKU; value allocation requires a positive aggregate purchase value.
- The result includes per-SKU allocated components, landed total and landed unit cost. VAT recoverability, insurance and tax/accounting treatment remain explicit assumptions and are not inferred.


## FBN rejected-goods physical return
- `POST /api/v1/fbn/inbound-plans/{plan_id}/rejected-returns` records rejected units only after a GRN reconciliation exists and the goods have physically returned to the seller.
- Each request has a unique `return_ref` and one or more unique plan SKUs. Returned quantities across all references cannot exceed the SKU's GRN rejected quantity.
- The endpoint locks product rows in ascending ID order, writes positive inventory movements with deterministic idempotency keys and audits the receipt. Replaying the same return reference and exact SKU quantities returns `already_recorded=true` without double-crediting stock; reusing a reference with different content returns 409.
- Merely recording GRN rejection does not increase local inventory. This endpoint is the explicit physical-return confirmation boundary.


## Supplier quotes and comparison
- `POST /api/v1/supplier-quotes` records a supplier's SKU quote, currency, unit price, MOQ, lead time, validity date and notes. Quote numbers are unique; inactive suppliers and unknown products are rejected.
- `GET /api/v1/supplier-quotes` supports product, supplier and currency filters.
- `GET /api/v1/supplier-quotes/compare?product_id={id}` excludes expired and withdrawn quotes and ranks active quotes separately within each currency by unit cost, then MOQ, then lead time. It never converts currencies or presents unlike currencies as a single ranking.
- `POST /api/v1/supplier-quotes/{quote_id}/withdraw` withdraws an active quote and audits the action. Withdrawal is one-way.
- Quote comparison is informational only; freight, duties, VAT, samples and other landed costs must be evaluated separately. It does not approve a supplier or create a purchase order.


- `POST /api/v1/supplier-quotes/{quote_id}/purchase-order-draft` creates a draft purchase order using the quote's supplier, SKU, currency and unit price. Quantity must meet MOQ and the quote must remain active and unexpired. The created order remains `draft`; this action does not approve the purchase, receive stock or contact the supplier.


## FBN GRN unidentified-unit resolution
- `POST /api/v1/fbn/inbound-plans/{plan_id}/grn-unidentified-resolutions` records a later evidence-backed classification of previously unidentified GRN units as `identified_accepted` or `identified_rejected`.
- The endpoint locks the plan and SKU GRN row, reduces the unresolved quantity, and increases the corresponding accepted/rejected quantity while preserving the planned-quantity equation. The resolution reference is idempotent; exact retries do not apply twice and changed content returns 409.
- The operation is audited and does not create local inventory movements. Accepted units are already at Noon; rejected units only become eligible for local stock restoration after a separate physical-return confirmation through the rejected-return endpoint.


- `POST /api/v1/supplier-quotes/{quote_id}/profit-preview` computes a KSA (SAR) or UAE (AED) contribution estimate using the saved quote's unit cost and an explicitly supplied exchange rate. It returns the converted purchase cost and records the user's FX note in the response assumptions. The rate is not fetched live and must be refreshed before decisions. The endpoint is calculation-only and does not approve a quote or create a purchase order.


## Noon FBN warehouse stock snapshots
- `POST /api/v1/fbn/warehouse-snapshots` records an immutable, manually sourced KSA/UAE warehouse snapshot with timezone-aware `as_of`, source reference, and per-SKU on-hand, reserved, damaged and inbound quantities. Snapshot references are unique; SKUs cannot repeat; all quantities are non-negative and reserved/damaged cannot exceed on-hand.
- `GET /api/v1/fbn/warehouse-snapshots?country=sa|ae&limit=100` lists snapshots newest first. `GET /api/v1/fbn/warehouse-snapshots/{snapshot_id}/delta` compares with the previous snapshot in the same market.
- Snapshots are append-only. A new snapshot must be newer than the latest snapshot for that market. Backdated corrections require a separate correction workflow; do not overwrite source history.
- Deltas are calculated only for SKUs present in both snapshots. SKUs present in only one snapshot are reported as unmatched and are never silently treated as zero. This is not a live Noon API integration and does not change local inventory or FBN inbound/GRN records.
- `GET /api/v1/fbn/warehouse-snapshots/{snapshot_id}/exceptions` lists detected SKU exceptions and append-only review history. `POST /api/v1/fbn/warehouse-snapshots/{snapshot_id}/exceptions` records a manual review event (`confirmed`, `investigating`, `corrected_at_source`, `accepted_variance`, `false_positive`) with unique `resolution_ref`, mandatory notes and optional evidence reference. Exact retries are idempotent; conflicting reference reuse returns 409. Events are also written to the audit log. Reviews never mutate the original snapshot or local inventory. Unmatched SKUs are never inferred as zero. The snapshot-delta CSV also exports `exception_review_status`, latest outcomes for detected flags, and the full JSON review-event history (including evidence references) for each SKU row.


## Worker claim fencing
- Each successful `POST /api/v1/worker/claim` response includes a fresh 32-character lowercase hexadecimal `claim_token`.
- Heartbeat, log, complete, and fail request bodies must include `worker_id` and the exact claim token returned for that execution attempt. A stale token returns HTTP 409 even when the same worker_id has reclaimed the task.
- The token rotates on every successful claim/reclaim. The existing tasks table receives an additive nullable column; historical rows are unchanged. Deploy the API and matching worker runner together.


## SQLite -> PostgreSQL migration safety
- The migration helper creates a collision-safe online SQLite backup and runs `PRAGMA quick_check` before reading it.
- Preflight rejects a target containing tables or views (and materialized views where the dialect exposes them).
- Target schema creation, batched inserts, PostgreSQL sequence alignment, and row-count/SHA-256 verification run in one transaction. A verification mismatch rolls back target DDL and rows, leaving the target safe to retry.
- `--dry-run` writes no target data. Production cutover, application URL change, maintenance window, and rollback remain separate operator-approved steps.

## FBN warehouse snapshot idempotency
- Reposting the same `snapshot_ref` with identical market, UTC instant, source reference, notes and per-SKU quantities returns HTTP 200 with `already_recorded=true`; no duplicate snapshot or audit event is created.
- Reusing a snapshot reference with changed content returns HTTP 409 (`FBN_SNAPSHOT_REFERENCE_CONFLICT`). Snapshots remain immutable; corrections require a new, later snapshot or a separately approved correction workflow.
- Concurrent exact retries are reconciled after the unique constraint chooses one committed record. Other uniqueness conflicts remain HTTP 409.
## PostgreSQL migration integration coverage
- CI uses a disposable PostgreSQL 16 service and isolated per-test schemas to exercise the real PostgreSQL dialect, not only SQL compilation or SQLite transaction simulation.
- Acceptance covers a full SQLite-to-PostgreSQL migration, row checksum verification, preservation of the source SQLite file, post-copy auto-increment sequence behavior, and transactional DDL rollback after checksum mismatch.
## Multi-line purchase receipts
- `POST /api/v1/purchase-orders/{id}/receive` accepts one or more distinct purchase-order line IDs in a single receipt batch. Each quantity is applied atomically; if any line exceeds its remaining ordered quantity, the entire batch rolls back.
- The `Idempotency-Key` identifies the whole receipt batch. Replaying the same key returns the current purchase-order state without applying stock movements again. Use a new key for a genuinely new receipt batch.
- The operations console collects a quantity for every still-open line (zero skips that SKU), confirms the batch, and requires a stable batch reference so a network retry can reuse the same idempotency key.
## FBN GRN submission idempotency
- A GRN submission is stored as an immutable canonical payload per inbound plan. Replaying the same per-SKU quantities and notes (line order does not matter) returns HTTP 200 with `already_recorded=true`.
- Reusing the plan's GRN submission with changed quantities or notes returns HTTP 409 (`FBN_GRN_SUBMISSION_CONFLICT`); the original submission cannot be overwritten.
- The immutable submitted payload is retained separately from the live reconciliation rows, so retries remain verifiable even after unidentified quantities are subsequently resolved.
## FBN warehouse snapshot CSV
- `GET /api/v1/reports/fbn-warehouse-snapshots.csv` exports warehouse snapshots in chronological order, with optional `country=sa|ae` filtering.
- Each snapshot/SKU row includes the current snapshot quantities and deltas against the immediately preceding snapshot for that market.
- `comparison_status=compared` means the SKU exists in both snapshots. `new_in_snapshot_or_no_prior_row` means it has no matching prior row. `not_listed_in_current_snapshot` means it existed in the prior snapshot but is absent now; current quantities and deltas remain blank rather than being inferred as zero.
## FBN rejected-return batch idempotency
- `POST /api/v1/fbn/inbound-plans/{plan_id}/rejected-returns` treats `return_ref` as one immutable batch identity scoped to the inbound plan.
- The canonical batch payload contains the complete set of SKU IDs and physically returned quantities; SKU line order is ignored. An exact replay returns `already_recorded=true` without creating inventory movements.
- Reusing the same return reference with a subset, additional SKU, or changed quantity returns HTTP 409 (`FBN_REJECTED_RETURN_BATCH_CONFLICT`). A genuinely separate physical return must use a new reference.
- Batch identity and inventory movements are committed in the same transaction. Existing pre-upgrade per-SKU movement records are checked as a complete legacy batch before a submission header is backfilled.
## FBN rejected-return audit
- `GET /api/v1/fbn/inbound-plans/{plan_id}/rejected-returns` lists immutable rejected-return batches for one inbound plan, including the original return reference, market, timestamp, complete SKU set, quantities and total units.
- `GET /api/v1/reports/fbn-rejected-returns.csv` exports one row per batch/SKU line. Optional `country=sa|ae` and `plan_id` filters can be combined.
- The audit reads the immutable batch submission payload, not a reconstructed aggregate of inventory movements, so a retry cannot hide the original batch boundaries.

## Purchase-order landed-cost allocations
- `POST /api/v1/purchase-orders/{order_id}/landed-cost-allocations` persists an immutable allocation batch against quantities already received on an approved purchase order. Currency is inherited from the purchase order; shipping, customs and handling costs are allocated in that currency.
- Allocation basis can be purchase value, quantity or weight. Weight basis requires a positive `unit_weight_kg` for every submitted purchase-order line. Largest-remainder cent rounding preserves each component total exactly.
- Each batch uses `(purchase_order_id, allocation_ref)` as its idempotency identity. Exact payload replay returns HTTP 200; changed fees, quantities or basis return HTTP 409.
- A received purchase-order line can only be costed up to its received quantity across all batches. `landed_costed_quantity` is reserved with a conditional database update in the same transaction as the allocation header and line records; additive startup migration adds the field to existing SQLite databases.
- `GET /api/v1/purchase-orders/{order_id}/landed-cost-allocations` lists immutable allocation batches and per-SKU landed unit costs. This is a cost ledger only; it does not change inventory or write to Noon.

## Purchase-order landed-cost CSV report
- `GET /api/v1/reports/purchase-order-landed-costs.csv` exports one row per immutable landed-cost allocation SKU line, including PO number, allocation reference, source currency, allocation basis, original purchase unit cost, each shared-cost component and landed unit cost.
- Optional `purchase_order_id` and `product_id` filters can be combined. Unknown IDs return 404 and non-positive IDs return 422.
- The report is read-only and does not change purchase orders, inventory or Noon.


## FBN warehouse snapshot delta CSV
- `GET /api/v1/reports/fbn-warehouse-snapshot-delta.csv` exports each selected snapshot against the immediately preceding snapshot for the same market, including current and previous quantities and SKU deltas.
- The export also classifies on-hand decreases, reservation increases, damaged-stock increases, and the local arithmetic conflict where reserved plus damaged quantity exceeds on-hand. It reports estimated unreserved/undamaged quantity without assuming unmatched SKUs are zero; first snapshots are explicitly marked not comparable. These are review flags, not automatic Noon stock adjustments.
- Optional `country` and `snapshot_id` filters can be combined. Unknown snapshots return 404; invalid market values, non-positive IDs, or mismatched market filters return 422.
- Missing SKUs are explicitly marked `not_listed_in_current_snapshot`; their quantities and deltas remain blank and are never interpreted as zero. This is a read-only reconciliation aid, not a live Noon balance.

## Purchase-order landed-cost readiness
- `GET /api/v1/purchase-orders/{order_id}/landed-cost-readiness` reconciles ordered, received, and landed-costed quantities for each purchase-order line.
- Reports unreceived and received-but-uncosted units separately, lists immutable allocation references, weighted landed unit cost, and overall landed-cost coverage.
- The endpoint is read-only; it does not create or modify allocations, receipts, inventory, or profit scenarios. Unknown purchase orders return 404.

## Purchase-order landed-cost profit preview
- `POST /api/v1/purchase-order-lines/{line_id}/landed-profit-preview` calculates a non-persisted contribution estimate using the weighted unit cost from immutable landed-cost allocation rows for that purchase-order line.
- Requires at least one costed unit and verifies the allocation-row quantity matches the purchase line's landed-costed quantity; missing allocations return 409 and ledger mismatches return 409.
- The request supplies an explicit market, exchange rate, and FX note. The exchange rate is an operator-entered assumption, not a live quote.
- Uncosted received units are excluded. Since allocated landed unit cost already includes purchase and allocated freight/customs/handling, those components are not charged a second time by this preview. Other marketplace and operating costs remain editable assumptions.
- This is calculation-only: it does not persist a scenario, change procurement/inventory, approve a purchase, or place an order.


## FBN warehouse snapshot exception queue — work status

The `GET /api/v1/fbn/warehouse-snapshot-exceptions` endpoint retains the
historical `review_status` values (`unreviewed`, `reviewed`, `all`) and also
accepts `open` and `resolved` as actionable filters.

Each item includes:
- `review_status`: whether any review event has ever been recorded.
- `work_status`: `open` until the latest outcome is terminal; `resolved`
  only for `corrected_at_source`, `accepted_variance`, or `false_positive`.
- `latest_outcome` and append-only `review_history`: the latest disposition
  and the immutable audit trail.

The response summary includes page-scoped `open` and `resolved` counts.
An `investigating` or `confirmed` review remains open and is not a completed
reconciliation. Source warehouse snapshots remain immutable.

Optional filters:
- `product_id` narrows the queue to a single SKU by database ID; `sku` performs an exact case-insensitive match against the operator-facing SKU code. Unknown SKU codes return an empty result. If two distinct product IDs collide after case folding, the API returns HTTP 409 `SKU_CODE_AMBIGUOUS` rather than selecting an arbitrary product. Both filters retain snapshot provenance and append-only review history.
- `GET /api/v1/reports/fbn-warehouse-snapshot-exception-reviews.csv` accepts `product_id` or exact `sku` in addition to `country` and `snapshot_id` for a SKU-scoped audit export. Non-positive IDs and blank/overlong SKU codes return HTTP 422; ambiguous case-folded codes return HTTP 409.


## Procurement-to-GRN reconciliation status

`GET /api/v1/fbn/inbound-plans/{plan_id}/procurement-grn-trace` now adds
per-line `grn_reconciliation_status`, `reconciliation_status`, and
`risk_flags`, plus a plan-line-scoped `reconciliation_summary`.

GRN quantity status is calculated from the effective accepted + rejected +
unidentified balance versus the inbound plan quantity. It is deliberately
separate from the original GRN submission and append-only unidentified
resolution history, which must not be counted twice.

Line statuses are `awaiting_grn`, `in_progress`, `attention`, `blocked`,
or `reconciled`. Procurement received and landed-costed quantities remain
cumulative PO-line metrics and are not interpreted as quantities exclusively
owned by an individual inbound plan. The endpoint remains read-only.


### Noon 商品创建幂等保护

- `POST /api/v1/noon/content/products/upsert` 会先为每个 Partner SKU 写入唯一持久化预占记录，再调用 Noon Content API；提交成功后记录 `sku_parent` 和 `submitted` 状态。
- `INVALID_*`、`NOT_CONFIGURED` 和 Noon 明确返回的 `CONTENT_SUBMISSION_REJECTED` 属于确定失败，会释放预占，允许修正后重试。
- `UPSTREAM_UNAVAILABLE`、其他上游错误及进程中断可能发生在 Noon 已创建商品之后；此时预占保留为 `unknown`，相同 SKU 后续请求返回 409，禁止盲目重复创建。必须先在 Noon 卖家后台或 Content API 按 SKU 对账，再由管理员执行明确的恢复流程。
- 预占在外部请求前独立提交；即使外部创建成功后本地审计提交失败，预占仍存在，可防止重复创建。此机制是本地防重复保护，不代表 Noon API 提供了原生幂等键。

- `GET /api/v1/noon/content/products/submission-claims`（管理员）列出 SKU 预占状态、Noon `sku_parent`、请求摘要和最近错误，供超时后的人工对账使用；该接口不提供自动释放未知预占的操作。

- 商品创建会先读取 Noon 官方类目属性 schema，并在调用商品创建接口前校验所有 `is_mandatory` 属性及其非空值。类目 schema 读取失败时 fail closed，不发送商品创建请求；该预检错误可安全重试。缺少必填属性时返回 `INVALID_PRODUCT`，释放本地 SKU 预占供修正后重试。

- `POST /api/v1/fbn/asn-readiness` is a new-plan preflight: it subtracts quantities reserved by other plans in `ready_for_seller_lab` or `seller_lab_created` from local on-hand stock and returns `reserved_by_active_plans` plus `available_for_new_plan`. It remains a local preflight only and never creates a Noon ASN or warehouse reservation.

- `GET /api/v1/fbn/inbound-plans/{plan_id}/procurement-grn-trace` now includes `procurement_summary`: complete/partial/unmapped/over-mapped SKU counts, planned/mapped/unmapped units, and a clear `complete` / `incomplete` / `blocked` status. This is an internal PO-to-FBN traceability view only; it is not proof of supplier payment, export clearance, carrier handover, or Noon warehouse receipt.

- `GET /api/v1/fbn/inbound-plans/{plan_id}/procurement-grn-trace` now includes `landed_cost_allocations` for each procurement source. These immutable allocation records are explicitly scoped to the purchase-order line (not an individual FBN source batch), and include allocation reference, currency, basis, quantity, purchase unit cost, shipping/customs/handling allocations, landed total and landed unit cost. This avoids falsely assigning a shared PO-line allocation to one FBN batch.

- `GET /api/v1/reports/fbn-procurement-traceability.csv` adds `landed_cost_allocations_json` on the single row carrying PO-line metrics. It contains immutable allocation references, currency, basis, quantity, purchase unit cost, allocated shipping/customs/handling, landed total and landed unit cost. The field is blank on repeated PO-line rows to prevent spreadsheet SUM/count duplication across FBN plans.


### FBN dispatch handover evidence
- `POST /api/v1/fbn/inbound-plans/{plan_id}/dispatch-handover` records one immutable consolidated carrier handover per plan. Required fields: `handover_ref`, `carrier_name`, `tracking_number`, timezone-aware `handed_over_at`, and `evidence_ref` (an external file/document reference; this endpoint does not upload or verify the referenced file). The server snapshots the plan's SKU quantities into the handover manifest.
- Replaying the same reference and payload returns the existing record; a different payload or reference for the same plan returns HTTP 409. `GET /api/v1/fbn/inbound-plans/{plan_id}/dispatch-handover` reads the recorded evidence.
- Transitioning a plan to `handed_over` now requires this evidence before local inventory is decremented. Stock availability is still rechecked transactionally. This is local carrier-handover evidence only; it is not proof of Noon warehouse receipt or a live Noon API confirmation.


### FBN carrier exceptions and GRN variance
- `POST /api/v1/fbn/inbound-plans/{plan_id}/dispatch-exceptions` appends a carrier exception event after the plan has been handed over. Supported types: `short_shipment`, `damaged_in_transit`, `lost_in_transit`, and `delivery_delay`. Quantity events require positive quantities; delivery-delay events require quantity zero. All events require a timezone-aware occurrence timestamp and an external evidence reference.
- Exception references are idempotent only for an identical payload; conflicting reuse returns HTTP 409. Cumulative quantity-type exceptions for one SKU cannot exceed its handover manifest quantity. Events are append-only.
- `GET /api/v1/fbn/inbound-plans/{plan_id}/dispatch-exceptions` returns the exception ledger. `GET /api/v1/fbn/inbound-plans/{plan_id}/dispatch-reconciliation` compares the handover manifest, recorded transport exception quantities and SKU-level GRN accounted quantities.
- These are operator-entered references, not carrier-verified events. They do not mutate local inventory or rewrite the immutable GRN submission; differences require manual evidence review and a separately approved correction workflow.


### Seller Lab ASN evidence reference
- Transitioning an FBN plan to `seller_lab_created` requires both the actual Seller Lab ASN reference and an external evidence reference (for example, a screenshot archive or document ID).
- The transition stores an immutable SKU/quantity manifest snapshot and the evidence reference in `fbn_seller_lab_asn_evidence`; `GET /api/v1/fbn/inbound-plans/{plan_id}/seller-lab-asn` reads it.
- The evidence reference is operator-entered and the underlying file is not uploaded or independently verified. This is not a live Noon API confirmation.


### Incremental FBN GRN batches
- `POST /api/v1/fbn/inbound-plans/{plan_id}/grn-batches` appends one immutable GRN batch. Each batch has a unique `batch_ref` within the plan and may include a subset of planned SKUs.
- Per-SKU accepted + rejected + unidentified quantities must be positive for each included SKU and cumulative totals across all batches cannot exceed the original inbound-plan quantity. Exact replays are idempotent; reusing a batch reference with different content returns HTTP 409.
- `GET /api/v1/fbn/inbound-plans/{plan_id}/grn-batches` returns append-only batch history, cumulative per-SKU quantities and remaining quantities.
- When every planned SKU reaches its exact planned quantity, the server atomically creates the legacy GRN submission/reconciliation projection. Existing GRN read APIs and the `grn_completed` gate continue to work against this final projection.
- Once a plan has started incremental GRN, the one-shot `grn-reconciliation` endpoint cannot be mixed into the same plan. Existing plans may continue using the one-shot endpoint when no batch ledger exists.
- Batch records are operator-entered records and do not independently verify Noon warehouse events or mutate inventory.


### Incremental carrier dispatch batches
- `POST /api/v1/fbn/inbound-plans/{plan_id}/dispatch-batches` appends one immutable carrier handover batch. Each batch carries its own carrier, tracking number, timezone-aware handover timestamp, external evidence reference and per-SKU quantities.
- A batch may contain a subset of planned SKUs. Cumulative quantities per SKU cannot exceed the inbound plan quantity. Exact replay is idempotent; reusing a batch reference with different content returns HTTP 409.
- `GET /api/v1/fbn/inbound-plans/{plan_id}/dispatch-batches` returns append-only batch history and per-SKU remaining quantities.
- When every planned SKU is fully handed over, the service creates the existing dispatch-handover projection from the immutable batch ledger. The existing `handed_over` plan transition then rechecks stock and deducts the full plan exactly once. Partial batch records do not mutate inventory.
- A plan cannot mix legacy one-shot handover with incremental dispatch batches. Existing plans with a legacy handover remain readable and supported.
- Dispatch evidence is operator-entered and not independently verified against the carrier or Noon.


### Dispatch-batch-linked transport exceptions
- `dispatch_batch_ref` is an optional field on `POST /api/v1/fbn/inbound-plans/{plan_id}/dispatch-exceptions`.
- When supplied, the event must reference an existing immutable dispatch batch and its SKU must be present in that batch. This permits exception reporting while the plan is still `seller_lab_created` and other dispatch batches remain outstanding.
- Quantity exceptions (short shipment, damage, loss) are bounded both by the selected batch's SKU quantity and by the plan-wide SKU quantity across all batch-linked and legacy exception events. Delivery-delay events remain quantity zero.
- When no batch reference is supplied, the existing full-plan handover gate and plan-wide quantity ceiling remain in force.
- The `dispatch_batch_ref` column is added through an idempotent startup migration for existing SQLite/PostgreSQL databases and indexed for lookup. Events remain append-only and do not mutate inventory or GRN.


### Dispatch-linked incremental GRN
- `FbnGrnBatchCreate` accepts optional `dispatch_batch_ref`. When a plan uses incremental carrier dispatch batches, every GRN batch must link to one existing dispatch batch; legacy plans without dispatch batches continue to use unlinked GRN batches.
- A linked GRN batch may contain only SKUs present in the selected dispatch batch. Cumulative accepted + rejected + unidentified quantities for each SKU cannot exceed that dispatch batch's handed-over quantity; the existing plan-wide quantity ceiling remains active as a second guard.
- A plan cannot mix linked and unlinked GRN batches. Exact replay preserves the original canonical payload; historical unlinked GRN batches remain idempotent.
- `GET /api/v1/fbn/inbound-plans/{plan_id}/grn-batches` includes the associated `dispatch_batch_ref` for each receipt batch, enabling batch-level carrier-to-warehouse traceability.
- Existing `fbn_grn_batches` tables receive an additive startup migration for the nullable dispatch batch reference and lookup index.


### Per-dispatch-batch exception and GRN reconciliation
- `GET /api/v1/fbn/inbound-plans/{plan_id}/dispatch-reconciliation` now returns `batch_reconciliation` for every immutable dispatch batch, including before the full plan has transitioned to `handed_over`.
- Each batch/SKU row compares dispatched quantity, linked short-shipment/loss/damage events, expected delivery quantity, linked GRN accepted/rejected/unidentified quantities, and the resulting variance/status.
- Damage remains visible but is not subtracted from expected delivery; only short shipment and loss reduce expected delivery. Delay events are counted separately.
- Exception events without a `dispatch_batch_ref` remain visible as unallocated plan-level events and are not silently assigned to a batch.
- The comparison is read-only and does not alter inventory or GRN; mismatches require operator evidence review.

### Dispatch-to-GRN reconciliation CSV
- `GET /api/v1/reports/fbn-dispatch-grn-reconciliation.csv` exports one row per dispatch-batch/SKU reconciliation, with dispatched, short-shipment, lost, damaged, expected-delivery and GRN accepted/rejected/unidentified quantities plus the resulting delta/status.
- Optional filters: `plan_id`, `country=sa|ae`, `product_id`, or exact case-insensitive `sku` code. Non-positive IDs and blank/overlong SKU codes return HTTP 422; ambiguous case-folded SKU codes return HTTP 409; an unknown plan returns HTTP 404; a country/plan mismatch returns HTTP 422.
- Legacy one-time handovers are exported at plan/SKU grain. Unallocated exception events are emitted as a separate `unallocated_exception_summary` row; when `product_id` is supplied, that summary is filtered to the same SKU.
- Batch rows are never combined with aggregate handover rows, preventing duplicate quantity totals. The export is read-only and does not mutate dispatch, inventory, GRN or Noon account data.


### GRN-batch-linked rejected-goods returns
- `POST /api/v1/fbn/inbound-plans/{plan_id}/rejected-returns` accepts optional `grn_batch_ref`. When a plan uses incremental GRN batches, every new return batch must reference the actual GRN receipt batch; legacy plans without GRN batch records continue using the original unlinked workflow.
- Returned SKUs must exist in the selected GRN batch. Cumulative returned quantity per SKU cannot exceed that batch's rejected quantity and remains bounded by the plan-wide GRN rejected quantity.
- A plan with historical unlinked return submissions cannot silently mix them with GRN-batch-linked returns because their batch attribution cannot be inferred; the API returns a conflict requiring manual reconciliation.
- Rejected-return readback and CSV export include `grn_batch_ref`. Existing historical canonical payloads and idempotent replay remain compatible.
- Existing `fbn_rejected_return_submissions` tables receive an additive startup migration for the nullable GRN batch reference and index.
- The operation is permitted only after the rejected goods have physically returned; successful registration creates the local inventory return movement. The UI asks for explicit confirmation before recording it.


### End-to-end FBN procurement and batch provenance
- `GET /api/v1/fbn/inbound-plans/{plan_id}/procurement-grn-trace` now includes SKU-level `fbn_dispatch_batches`, `fbn_grn_batches`, and `fbn_rejected_return_batches` arrays alongside the existing plan/SKU aggregate balances.
- Dispatch batch entries retain carrier, tracking number, handover time, quantity and evidence reference. GRN batch entries retain their dispatch-batch link and accepted/rejected/unidentified quantities. Rejected-return entries retain their GRN-batch link, return reference and returned quantity.
- `GET /api/v1/reports/fbn-procurement-traceability.csv` adds JSON columns for these three batch ledgers on the `plan_line_summary` row only. Procurement-source rows leave plan/SKU-grain quantities and provenance blank to avoid multiplying values when spreadsheet users aggregate source rows.
- These are read-only provenance links between locally recorded ledgers; they do not assert Noon/carrier API verification or mutate stock.


### Dispatch exception provenance in procurement trace
- The SKU-level procurement trace and its CSV export also include append-only carrier exception events, including exception reference, optional dispatch-batch link, type, quantity, occurrence time, evidence reference and notes.
- Plan-level exception events without a dispatch-batch reference remain visible as unallocated events; they are not assigned to a carrier batch by inference.
- CSV stores the exception JSON only on the plan-line summary row, preserving the one-row-per-source grain and avoiding duplicated quantities in spreadsheet aggregates.


### Product listing-local-data and internal-review readiness
- `GET /api/v1/products/listing-readiness?country=sa|ae` is an authenticated, read-only local readiness audit. Optional `product_id` and `limit` narrow the result.
- Required local fields checked: category, material, size/specification, color/pattern, PBarcode, length, width, height and weight. The response includes missing field keys/labels and aggregate complete/incomplete counts.
- `local_data_status=complete` means only that these local fields are populated. It is not Noon listing approval or platform compliance certification.
- `localized_content_coverage` separates `missing_languages` from `review_required_languages`, and returns `reviewed_languages`, `internal_review_complete`, and `platform_approval_status=not_verified`. Aggregate summary fields include locale-copy coverage, internal-review-complete products and products with pending internal review.
- Image asset counts are reported separately; `image_assets_verified=false` remains explicit because the service does not fetch or inspect the actual image. Official category mapping and platform compliance remain manual/not verified.
- The endpoint creates no draft listing and performs no Noon API write.


### Localized product copy and manual-review workflow
- `GET /api/v1/products/{product_id}/localized-content` lists locally maintained market/language copy for a product.
- `PUT /api/v1/products/{product_id}/localized-content` creates or revises a draft for KSA/UAE and English/Arabic. Each locale pair is unique per SKU; updates increment a revision and return to `draft`.
- Request fields: `country` (`sa|ae`), `language` (`en|ar`), `title` (2–180 characters), `description` (10–5000 characters), and up to five distinct `bullet_points` (each 1–300 characters).
- `POST /api/v1/products/{product_id}/localized-content/{content_id}/review` records an explicit admin-authenticated internal human review of the exact locale record belonging to that product. It is idempotent and append-audited; the response status becomes `reviewed`.
- Any subsequent `PUT` update increments the revision and resets the locale to `draft`, requiring another human review.
- The response field `platform_submission_status` remains `not_submitted`. Internal review is not Noon approval, compliance clearance, Arabic linguistic verification or listing publication. These endpoints never submit content to Noon.
- The localized-content table is additive and is created by the existing SQLAlchemy metadata initialization; no existing product rows are rewritten.


### Product image asset registry
- `GET /api/v1/products/{product_id}/image-assets?country=sa|ae` lists active image references for a product, including shared (`all`) assets and market-specific assets.
- `PUT /api/v1/products/{product_id}/image-assets` creates or revises an asset by stable `asset_ref`. Each record stores an HTTPS URL, human-written alt text, market scope, role and sort order. Updates increment the revision and are audited.
- One active primary image is allowed per product and market scope. Product-row locking serializes primary-image selection on databases supporting row locks.
- URL validation rejects non-HTTPS URLs, credentials, localhost/local hostnames, non-public IP literals and fragments. The service does not fetch remote URLs; no claim is made that a URL is reachable, contains an image, or meets Noon image policy.
- Listing-readiness reports registered image counts for the selected market and keeps `image_assets_verified=false`. Image registration is metadata only; actual image review and platform requirements remain manual.
 
## FBN Inventory Detail Report ingestion preflight
- `backend/app/fbn_inventory_report.py` provides a side-effect-free parser for a supplied Noon FBN Inventory Detail Report CSV. It accepts UTF-8/UTF-8 BOM/UTF-16, normalizes Noon’s historical `pbarocde_canonical` typo, validates market/date/required columns, integer quantities, optional measurements, duplicate inventory identity and bounded file/row counts.
- The parser returns normalized rows and summaries by inventory type. It does not download a report, call Noon, create an export, or write inventory. A subsequent import workflow must stage the original bytes with SHA-256/report provenance and require explicit review before any local stock mutation.
- Official source for the report columns and inventory-type meanings: [Noon FBN Inventory Detail Report](https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/fbn-inventory-detail-report). Noon says close_date is a T-1 snapshot and the report includes saleable and non-saleable stock; do not collapse inventory types into one sellable quantity.

- `POST /api/v1/noon/reports/fbn-inventory/preview?country=sa|ae&close_date=YYYY-MM-DD` accepts an admin-authenticated multipart CSV upload and returns a read-only preview (first 50 rows), row/SKU/warehouse counts, inventory-type quantity summary, byte count and SHA-256. Uploads over 25 MiB, wrong market/date, invalid columns/quantities and duplicate inventory rows are rejected. The endpoint does not persist the file, create a Noon export, or mutate local inventory.

- `POST /api/v1/noon/reports/fbn-inventory/stage?country=sa|ae&close_date=YYYY-MM-DD` accepts a validated FBN Inventory Detail CSV and stores the original bytes under a private 0700 directory with a 0600 file, plus immutable source SHA-256/report metadata in `fbn_inventory_report_stages`. Exact same-file retries are idempotent; a hash reused with conflicting metadata is rejected. This is a local evidence-staging operation only: it does not import or adjust inventory.

- `GET /api/v1/noon/reports/fbn-inventory/stages?country=sa|ae&limit=1..100` lists staged report provenance.
- `GET /api/v1/noon/reports/fbn-inventory/stages/{report_ref}/reconciliation` verifies the staged source path and SHA-256, re-parses the original CSV, and performs read-only catalog mapping. It matches `psku_canonical` exactly to local `Product.sku`, falling back to `pbarcode_canonical` exactly to `Product.pbarcode`; Noon-generated `sku` is never assumed to be a local seller SKU. It reports mapping coverage, conflicts, unmapped SKUs and warehouse/inventory-type quantity aggregates without changing inventory or purchase orders.

- `GET /api/v1/noon/reports/fbn-inventory/stages/{report_ref}/reconciliation` additionally compares the staged report with the latest local FBN snapshot whose stored calendar date exactly equals the report close date. It compares only exact semantic mappings: Saleable live to available (on-hand minus reserved and damaged), Reserved to reserved, and Damaged to damaged. Other inventory types remain unmapped; missing SKU rows are unknown rather than zero. The comparison is read-only and reports the snapshot reference/date and SKU-level deltas.


## Noon Global China Directship transfer-price calculator

- `POST /api/v1/profit/global-china-transfer-price/calculate` — authenticated, non-persistent internal calculation for the Global China Directship channel.
- Inputs: SKU, product cost CNY, target profit CNY, domestic shipping to Noon China/HK hub CNY, optional explicit other-cost reserve CNY, operator-supplied CNY-per-USD rate, actual packaged weight and complete packaged dimensions.
- Formula: product cost + target profit + domestic shipping to Noon hub + explicitly entered other-cost reserve; output includes CNY equivalent and USD transfer price.
- Weight check: volumetric weight = L×W×H/5000; chargeable weight = max(actual, volumetric); rejects chargeable weight >2kg.
- This endpoint does not reuse FBN referral/storage/outbound fees or ordinary FBP Directship outbound fee. It does not write Noon prices, stock, offers, catalog or shipments, and does not persist scenarios.
- USD Transfer Price is the seller's net payout amount, not the consumer-facing retail price. Exchange rate is an operator-entered assumption.
- Source: https://helpcenter.noon.partners/en/category/global-selling/overview-of-noon-global-china-selling-and-step-by-step-setup-guide
