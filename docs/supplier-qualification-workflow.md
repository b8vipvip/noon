# 供应商尽调与采购准入工作流

## 状态语义

- `status`: 供应商档案是否启用（active/inactive），不代表采购资格。
- `qualification_status`: 独立采购资格状态：
  - `lead_only`: 仅线索，默认值；可登记、询价和比较报价，但不能审批采购单。
  - `under_review`: 资料审核中；不能审批采购单。
  - `approved`: 必需证据齐备并经管理员明确提交审核结果；允许采购单进入审批流程。
  - `rejected`: 审核未通过；不能审批采购单。

## 采购准入证据

将供应商资格更新为 `approved` 时，必须提供以下非空证据引用（文档 ID、受控文件引用或内部审计编号，不要把身份证件、银行信息或密钥直接写入备注）：

1. `business_registration_ref`：营业主体/商业登记证明。
2. `vat_or_tax_registration_ref`：VAT/税务登记证明。
3. `formal_quote_ref`：正式报价文件。
4. `sample_approval_ref`：样品验收记录。
5. `product_spec_ref`：已确认商品规格书。
6. `origin_evidence_ref`：原产地/来源证明。

证据缺失时 API 返回 422，并列出缺少的资料；通过后记录 `qualified_at` 和审计事件。将状态改回其他状态会清除当前 `qualified_at`，历史变更保留在审计日志。

### 证据引用格式校验

批准时不再接受任意非空文本。每项证据必须是以下受控引用之一：
- `LIBRARY:<id>`、`DOC:<id>`、`FILE:<id>` 或 `AUDIT:<id>`；
- 指向受控文档的 HTTPS URL（必须包含有效主机名，不能包含 URL 内嵌用户名/密码）。

常见占位符（如 `pending`、`unknown`、`to be provided`、`待补充`）视为缺失；格式不符合要求的引用会在 422 响应的 `invalid_evidence` 中列出。该校验验证引用格式，不代替管理员核验文件真实性、签发主体、有效期及其是否对应当前供应商/SKU。

## API

`POST /api/v1/suppliers/{supplier_id}/qualification`

请求示例：

```json
{
  "qualification_status": "approved",
  "evidence": {
    "business_registration_ref": "LIBRARY:DOC-001",
    "vat_or_tax_registration_ref": "LIBRARY:DOC-002",
    "formal_quote_ref": "LIBRARY:QUOTE-001",
    "sample_approval_ref": "LIBRARY:SAMPLE-001",
    "product_spec_ref": "LIBRARY:SPEC-001",
    "origin_evidence_ref": "LIBRARY:ORIGIN-001"
  },
  "notes": "Reviewed by procurement"
}
```

所有供应商状态由管理员认证的 API 更新；新供应商和旧数据库迁移记录均默认为 `lead_only`。正式采购单草稿仍可提前准备，但 `POST /api/v1/purchase-orders/{id}/approve` 会再次检查供应商资格；未通过时返回 409，阻止收货链路开始。

## 生产迁移

新增字段为 SQLite/PostgreSQL 兼容的增量迁移：
- `qualification_status` 默认 `lead_only`；
- `qualification_evidence_json` 默认空对象；
- `qualified_at` 可空。
迁移不会将既有 `active` 供应商自动视为采购合格，也不会修改采购、库存或 FBN 业务记录。
