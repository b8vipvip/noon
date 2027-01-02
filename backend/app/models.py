from datetime import date, datetime, timezone
from decimal import Decimal
from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base


def utcnow():
    return datetime.now(timezone.utc)


class Task(Base):
    __tablename__ = "tasks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    task_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False, index=True)
    payload_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claim_token: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    __table_args__ = (Index("ix_tasks_status_claimed_at", "status", "claimed_at"),)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    detail_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class NoonContentSubmissionClaim(Base):
    """Durable per-SKU claim preventing duplicate Noon product creation after timeouts."""
    __tablename__ = "noon_content_submission_claims"
    partner_sku: Mapped[str] = mapped_column(String(128), primary_key=True)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending", index=True)
    sku_parent: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class TaskLog(Base):
    __tablename__ = "task_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    task_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    worker_id: Mapped[str] = mapped_column(String(128), nullable=False)
    event_code: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(String(500), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Supplier(Base):
    __tablename__ = "suppliers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(180), nullable=False, unique=True)
    country: Mapped[str] = mapped_column(String(80), nullable=False, default="China")
    website: Mapped[str | None] = mapped_column(String(300), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    qualification_status: Mapped[str] = mapped_column(String(24), nullable=False, default="lead_only")
    qualification_evidence_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    qualified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SupplierQuote(Base):
    __tablename__ = "supplier_quotes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    quote_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    supplier_id: Mapped[int] = mapped_column(Integer, ForeignKey("suppliers.id"), nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    rfq_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("supplier_rfqs.id"), nullable=True, index=True)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="CNY")
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    moq: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    lead_time_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", index=True)
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    fiber_composition: Mapped[str | None] = mapped_column(String(180), nullable=True)
    gsm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    yarn_count: Mapped[str | None] = mapped_column(String(80), nullable=True)
    weave_finish: Mapped[str | None] = mapped_column(String(180), nullable=True)
    dimensions: Mapped[str | None] = mapped_column(String(180), nullable=True)
    packed_length_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    packed_width_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    packed_height_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    packed_weight_kg: Mapped[Decimal | None] = mapped_column(Numeric(10, 3), nullable=True)
    country_of_origin: Mapped[str | None] = mapped_column(String(2), nullable=True)
    test_report_refs_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        CheckConstraint("unit_cost >= 0"),
        CheckConstraint("gsm IS NULL OR gsm > 0"),
        CheckConstraint("packed_length_cm IS NULL OR packed_length_cm > 0"),
        CheckConstraint("packed_width_cm IS NULL OR packed_width_cm > 0"),
        CheckConstraint("packed_height_cm IS NULL OR packed_height_cm > 0"),
        CheckConstraint("packed_weight_kg IS NULL OR packed_weight_kg > 0"),
        CheckConstraint("moq > 0"),
        CheckConstraint("lead_time_days >= 0"),
    )


class SupplierRFQ(Base):
    __tablename__ = "supplier_rfqs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    rfq_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    supplier_id: Mapped[int] = mapped_column(Integer, ForeignKey("suppliers.id"), nullable=False, index=True)
    product_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("products.id"), nullable=True, index=True)
    channel: Mapped[str] = mapped_column(String(24), nullable=False, default="email")
    contact_name: Mapped[str | None] = mapped_column(String(180), nullable=True)
    recipient: Mapped[str | None] = mapped_column(String(300), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(240), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft", index=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    external_message_id: Mapped[str | None] = mapped_column(String(180), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    attachment_refs_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    last_followup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    __table_args__ = (
        CheckConstraint("channel IN ('email','alibaba','made_in_china','whatsapp','phone','other')"),
        CheckConstraint("status IN ('draft','sent','delivery_failed','replied','awaiting_documents','sample_requested','sample_received','sample_approved','closed')"),
    )


class SupplierQuoteTier(Base):
    __tablename__ = "supplier_quote_tiers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    quote_id: Mapped[int] = mapped_column(Integer, ForeignKey("supplier_quotes.id"), nullable=False, index=True)
    min_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    incoterm: Mapped[str | None] = mapped_column(String(12), nullable=True)
    named_place: Mapped[str | None] = mapped_column(String(180), nullable=True)
    sample_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    shipping_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    packaging_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    lead_time_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    payment_terms: Mapped[str | None] = mapped_column(String(240), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    __table_args__ = (
        UniqueConstraint("quote_id", "min_quantity", name="uq_supplier_quote_tier_quantity"),
        CheckConstraint("min_quantity > 0"),
        CheckConstraint("unit_cost >= 0"),
        CheckConstraint("sample_cost IS NULL OR sample_cost >= 0"),
        CheckConstraint("shipping_cost IS NULL OR shipping_cost >= 0"),
        CheckConstraint("packaging_cost IS NULL OR packaging_cost >= 0"),
        CheckConstraint("lead_time_days IS NULL OR lead_time_days >= 0"),
    )


class Product(Base):
    __tablename__ = "products"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    sku: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(180), nullable=False)
    category: Mapped[str] = mapped_column(String(80), nullable=False, default="Shemagh")
    material: Mapped[str | None] = mapped_column(String(120), nullable=True)
    size: Mapped[str | None] = mapped_column(String(80), nullable=True)
    color_or_pattern: Mapped[str | None] = mapped_column(String(100), nullable=True)
    pbarcode: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    length_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    width_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    height_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    weight_kg: Mapped[Decimal | None] = mapped_column(Numeric(10, 3), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProductLocalizedContent(Base):
    """Human-reviewed locale copy kept separate from the canonical product master."""
    __tablename__ = "product_localized_contents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    language: Mapped[str] = mapped_column(String(2), nullable=False)
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    bullet_points_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    __table_args__ = (
        UniqueConstraint("product_id", "country", "language", name="uq_product_locale"),
        CheckConstraint("country IN ('sa', 'ae')"),
        CheckConstraint("language IN ('en', 'ar')"),
        CheckConstraint("status IN ('draft', 'reviewed')"),
    )


class ProductImageAsset(Base):
    """Manually registered product image URL; this service does not fetch remote URLs."""
    __tablename__ = "product_image_assets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    asset_ref: Mapped[str] = mapped_column(String(96), nullable=False)
    image_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    alt_text: Mapped[str] = mapped_column(String(300), nullable=False)
    country: Mapped[str] = mapped_column(String(3), nullable=False, default="all")
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="gallery")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    __table_args__ = (
        UniqueConstraint("product_id", "asset_ref", name="uq_product_image_asset_ref"),
        CheckConstraint("country IN ('all', 'sa', 'ae')"),
        CheckConstraint("role IN ('primary', 'gallery')"),
        CheckConstraint("status IN ('active', 'inactive')"),
        CheckConstraint("sort_order >= 0"),
    )


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    order_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    supplier_id: Mapped[int] = mapped_column(Integer, ForeignKey("suppliers.id"), nullable=False, index=True)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="CNY")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft", index=True)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PurchaseOrderLine(Base):
    __tablename__ = "purchase_order_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    purchase_order_id: Mapped[int] = mapped_column(Integer, ForeignKey("purchase_orders.id"), nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    received_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    landed_costed_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    __table_args__ = (CheckConstraint("quantity > 0"), CheckConstraint("received_quantity >= 0"))


class PurchaseOrderLandedCostAllocation(Base):
    __tablename__ = "purchase_order_landed_cost_allocations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    purchase_order_id: Mapped[int] = mapped_column(Integer, ForeignKey("purchase_orders.id"), nullable=False, index=True)
    allocation_ref: Mapped[str] = mapped_column(String(96), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    allocation_basis: Mapped[str] = mapped_column(String(16), nullable=False)
    shipping_cost: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False, default=Decimal("0"))
    customs_cost: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False, default=Decimal("0"))
    handling_cost: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False, default=Decimal("0"))
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("purchase_order_id", "allocation_ref", name="uq_po_landed_cost_ref"),)


class PurchaseOrderLandedCostLine(Base):
    __tablename__ = "purchase_order_landed_cost_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    allocation_id: Mapped[int] = mapped_column(Integer, ForeignKey("purchase_order_landed_cost_allocations.id"), nullable=False, index=True)
    purchase_order_line_id: Mapped[int] = mapped_column(Integer, ForeignKey("purchase_order_lines.id"), nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    purchase_unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    allocated_shipping: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    allocated_customs: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    allocated_handling: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    landed_total: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    landed_unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    __table_args__ = (UniqueConstraint("allocation_id", "purchase_order_line_id", name="uq_po_landed_cost_line"), CheckConstraint("quantity > 0"))

class InventoryMovement(Base):
    __tablename__ = "inventory_movements"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    quantity_delta: Mapped[int] = mapped_column(Integer, nullable=False)
    movement_type: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_type: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProfitScenario(Base):
    __tablename__ = "profit_scenarios"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    sku: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    country: Mapped[str] = mapped_column(String(2), nullable=False, default="sa")
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="SAR")
    selling_price: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    purchase_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    inbound_shipping_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    customs_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    referral_fee_rate: Mapped[Decimal] = mapped_column(Numeric(8, 6), nullable=False, default=Decimal("0"))
    fulfilment_fee: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    storage_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    advertising_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    return_reserve: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    other_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    vat_rate: Mapped[Decimal] = mapped_column(Numeric(8, 6), nullable=False, default=Decimal("0.15"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FbnInboundPlan(Base):
    __tablename__ = "fbn_inbound_plans"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    country: Mapped[str] = mapped_column(String(2), nullable=False, default="sa")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft", index=True)
    seller_lab_asn_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class FbnInboundPlanLine(Base):
    __tablename__ = "fbn_inbound_plan_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_inbound_plans.id"), nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (CheckConstraint("quantity > 0"),)


class FbnSellerLabAsnEvidence(Base):
    __tablename__ = "fbn_seller_lab_asn_evidence"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_inbound_plans.id"), nullable=False, unique=True, index=True)
    seller_lab_asn_ref: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    evidence_ref: Mapped[str] = mapped_column(String(500), nullable=False)
    manifest_json: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FbnDispatchBatch(Base):
    __tablename__ = "fbn_dispatch_batches"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_inbound_plans.id"), nullable=False, index=True)
    batch_ref: Mapped[str] = mapped_column(String(96), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    manifest_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("plan_id", "batch_ref", name="uq_fbn_dispatch_batch_ref"),)


class FbnDispatchHandover(Base):
    __tablename__ = "fbn_dispatch_handovers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_inbound_plans.id"), nullable=False, unique=True, index=True)
    handover_ref: Mapped[str] = mapped_column(String(96), nullable=False, unique=True, index=True)
    carrier_name: Mapped[str] = mapped_column(String(160), nullable=False)
    tracking_number: Mapped[str] = mapped_column(String(160), nullable=False)
    handed_over_at: Mapped[str] = mapped_column(String(40), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(500), nullable=False)
    manifest_json: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("plan_id", "handover_ref", name="uq_fbn_dispatch_handover_ref"),)


class FbnDispatchExceptionEvent(Base):
    __tablename__ = "fbn_dispatch_exception_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_inbound_plans.id"), nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    exception_ref: Mapped[str] = mapped_column(String(96), nullable=False)
    dispatch_batch_ref: Mapped[str | None] = mapped_column(String(96), nullable=True, index=True)
    exception_type: Mapped[str] = mapped_column(String(32), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    occurred_at: Mapped[str] = mapped_column(String(40), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(500), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        UniqueConstraint("plan_id", "exception_ref", name="uq_fbn_dispatch_exception_ref"),
        CheckConstraint("quantity >= 0"),
        CheckConstraint("exception_type IN ('short_shipment', 'damaged_in_transit', 'lost_in_transit', 'delivery_delay')"),
    )


class FbnInboundPlanProcurementSource(Base):
    __tablename__ = "fbn_inbound_plan_procurement_sources"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_inbound_plans.id"), nullable=False, index=True)
    plan_line_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_inbound_plan_lines.id"), nullable=False, index=True)
    purchase_order_id: Mapped[int] = mapped_column(Integer, ForeignKey("purchase_orders.id"), nullable=False, index=True)
    purchase_order_line_id: Mapped[int] = mapped_column(Integer, ForeignKey("purchase_order_lines.id"), nullable=False, index=True)
    source_ref: Mapped[str] = mapped_column(String(96), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        UniqueConstraint("plan_id", "source_ref", "purchase_order_line_id", name="uq_fbn_procurement_source_ref_line"),
        CheckConstraint("quantity > 0"),
    )


class NoonExportJob(Base):
    __tablename__ = "noon_export_jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    export_code: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    export_category_code: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    params_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    export_status: Mapped[str] = mapped_column(String(48), nullable=False, default="REQUESTED", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class FbnInventoryReportStage(Base):
    """Immutable provenance for a validated Noon FBN inventory report file."""
    __tablename__ = "fbn_inventory_report_stages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    report_ref: Mapped[str] = mapped_column(String(96), nullable=False, unique=True, index=True)
    country: Mapped[str] = mapped_column(String(2), nullable=False, index=True)
    close_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    export_code: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    source_filename: Mapped[str] = mapped_column(String(180), nullable=False)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    source_byte_count: Mapped[int] = mapped_column(Integer, nullable=False)
    source_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    sku_count: Mapped[int] = mapped_column(Integer, nullable=False)
    warehouse_count: Mapped[int] = mapped_column(Integer, nullable=False)
    qty_by_inventory_type_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="staged", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class InventoryAdjustment(Base):
    __tablename__ = "inventory_adjustments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    adjustment_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    quantity_delta: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (CheckConstraint("quantity_delta != 0"),)


class FbnGrnUnidentifiedResolution(Base):
    __tablename__ = "fbn_grn_unidentified_resolutions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_inbound_plans.id"), nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    resolution_ref: Mapped[str] = mapped_column(String(96), nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        UniqueConstraint("plan_id", "product_id", "resolution_ref", name="uq_fbn_grn_resolution_ref"),
        CheckConstraint("outcome IN ('identified_accepted', 'identified_rejected')"),
        CheckConstraint("quantity > 0"),
    )


class FbnWarehouseSnapshot(Base):
    __tablename__ = "fbn_warehouse_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    snapshot_ref: Mapped[str] = mapped_column(String(96), nullable=False, unique=True, index=True)
    country: Mapped[str] = mapped_column(String(2), nullable=False, index=True)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    source_ref: Mapped[str] = mapped_column(String(500), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        UniqueConstraint("country", "as_of", name="uq_fbn_snapshot_country_as_of"),
    )


class FbnWarehouseSnapshotLine(Base):
    __tablename__ = "fbn_warehouse_snapshot_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    snapshot_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_warehouse_snapshots.id"), nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    on_hand_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    reserved_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    damaged_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inbound_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    __table_args__ = (
        UniqueConstraint("snapshot_id", "product_id", name="uq_fbn_snapshot_product"),
        CheckConstraint("on_hand_quantity >= 0 AND reserved_quantity >= 0 AND damaged_quantity >= 0 AND inbound_quantity >= 0"),
        CheckConstraint("reserved_quantity <= on_hand_quantity"),
        CheckConstraint("damaged_quantity <= on_hand_quantity"),
    )


class FbnWarehouseSnapshotExceptionEvent(Base):
    __tablename__ = "fbn_warehouse_snapshot_exception_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    snapshot_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_warehouse_snapshots.id"), nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    exception_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    resolution_ref: Mapped[str] = mapped_column(String(96), nullable=False, unique=True, index=True)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    notes: Mapped[str] = mapped_column(String(1000), nullable=False)
    evidence_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)
    actor: Mapped[str] = mapped_column(String(128), nullable=False, default="admin")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    __table_args__ = (UniqueConstraint("snapshot_id", "product_id", "exception_type", "resolution_ref",
                                       name="uq_fbn_snapshot_exception_resolution_ref"),)


class FbnRejectedReturnSubmission(Base):
    __tablename__ = "fbn_rejected_return_submissions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_inbound_plans.id"), nullable=False, index=True)
    return_ref: Mapped[str] = mapped_column(String(96), nullable=False)
    grn_batch_ref: Mapped[str | None] = mapped_column(String(96), nullable=True, index=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("plan_id", "return_ref", name="uq_fbn_rejected_return_batch"),)

class FbnGrnBatch(Base):
    __tablename__ = "fbn_grn_batches"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_inbound_plans.id"), nullable=False, index=True)
    batch_ref: Mapped[str] = mapped_column(String(96), nullable=False)
    dispatch_batch_ref: Mapped[str | None] = mapped_column(String(96), nullable=True, index=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("plan_id", "batch_ref", name="uq_fbn_grn_batch_ref"),)


class FbnGrnSubmission(Base):
    __tablename__ = "fbn_grn_submissions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_inbound_plans.id"), nullable=False, unique=True, index=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

class FbnGrnReconciliationLine(Base):
    __tablename__ = "fbn_grn_reconciliation_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("fbn_inbound_plans.id"), nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    planned_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    accepted_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejected_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unidentified_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        UniqueConstraint("plan_id", "product_id", name="uq_fbn_grn_plan_product"),
        CheckConstraint("planned_quantity > 0"),
        CheckConstraint("accepted_quantity >= 0 AND rejected_quantity >= 0 AND unidentified_quantity >= 0"),
        CheckConstraint("accepted_quantity + rejected_quantity + unidentified_quantity = planned_quantity"),
    )
