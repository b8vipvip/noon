# Noon KSA Shemagh / Ghutrah 类目与上架资料映射

> 数据来源：已连接 Noon Seller API 的只读类目接口，查询时间 2026-12-31。  
> 市场：KSA。  
> 当前状态：类目已确认；商品资料尚未齐备；未创建商品草稿或提交 Listing。

## 1. 类目定位

Noon Content API 返回的精确类目代码：

`apparel-traditional_wear-shemagh`

该类目名称为 Shemagh，适用于当前评估的传统头巾商品。当前接口未返回独立 Ghutrah 类目，因此白色 Ghutrah 暂按该类目作为候选映射；正式提交前仍应在 Seller Lab 确认类目适配，不应把类目候选当作 Noon 审核通过。

已通过认证的 Noon Seller API 查询到该类目有 51 个属性字段。必填字段仅有：

| Attribute | Type | Required | 填写原则 |
|---|---|---:|---|
| `product_title` | TEXT | Yes | 真实、准确、英文商品标题；不得虚构品牌、材质或认证 |
| `department` | SELECT | Yes | 选择 `men` 或经确认的 `unisex`；不能默认选择 |

## 2. 已发现的关键可选属性

| Attribute | API options / units | 录入规则 |
|---|---|---|
| `material` | SELECT；包含 `cotton`、`cotton_blend` 等 | 以供应商材质声明/检测资料为准；没有证据不填写纯棉 |
| `colour_family` | SELECT；包含 `red`、`white` 等 | 按实物主色填写 |
| `pattern` | SELECT；包含 `checkered`、`woven_design`、`solid` 等 | 红白格纹与白色纯色分别按实际样品选择 |
| `weave_type` | SELECT；`handloom`、`machine_weave`、`powerloom`、`woven` 等 | 供应商确认织造方式后填写 |
| `country_of_origin` | SELECT | 以原产地证明/供应商文件为准 |
| `product_weight` | METRIC；gram/kilogram 等 | 记录商品本体净重 |
| `product_length`, `product_width_depth` | METRIC；cm/inch 等 | 按实物测量 |
| `shipping_length`, `shipping_width_depth`, `shipping_height`, `shipping_weight` | METRIC | 按最终零售包装/履约包装实测，不能以商品本体尺寸代替 |
| `gtin` | TEXT | 仅在确有有效 GTIN 时填写；不得生成伪造条码 |
| `vat_rate_sa` | SELECT；`std` 等 | 由税务/类目配置核实，不擅自判断 |

属性列表由 API 动态返回，提交时必须重新拉取最新类目属性，不要把本文档当成永久静态 schema。

## 3. 当前候选 SKU 与证据状态

| Internal SKU | Candidate | Required evidence before listing |
|---|---|---|
| KSA-SHM-RW-01 | 红白经典 Shemagh | 实物样品、材质成分、织法、尺寸、重量、产地、包装资料 |
| KSA-GHT-WH-01 | 白色 Ghutrah | 实物样品、材质成分、织法、尺寸、重量、产地、包装资料 |
| KSA-SHM-WH-01 | 白色 Shemagh 备选 | 实物样品、材质成分、织法、尺寸、重量、产地、包装资料 |

供应商报价/询价模板：[`docs/supplier-rfq-zh-en.md`](./supplier-rfq-zh-en.md)。

## 4. 上架前校验清单

- [ ] 供应商和制造商身份已核实。
- [ ] 每款实物样品已收到并通过外观/尺寸/质量检查。
- [ ] 材质和棉含量有可核验证据。
- [ ] 颜色、格纹/纯色、织法与实物一致。
- [ ] 产品本体重量/尺寸与完整包装重量/尺寸分别记录。
- [ ] GTIN（如有）已验证；无 GTIN 时按 Seller Lab 规则处理，不编造。
- [ ] KSA VAT 归类与商品类目已由合适人员确认。
- [ ] FBN 尺寸等级已在 Seller Lab 确认，使用官方费率计算器核算。
- [ ] 供应商报价、头程、关税、VAT、Noon 费用、退货和仓储情景已核算。
- [ ] 运营人员确认后，才允许创建商品草稿或提交内容审核。

## 5. 当前只读实测结果

- Noon API 登录认证：成功。
- `whoami` 身份校验：成功（响应中的个人/账号信息未输出到日志）。
- 仓库列表：1 页，0 个仓库返回；目前没有可据此选择的 FBN 仓库。
- Content Category 列表：6,815 个类目；命中 `apparel-traditional_wear-shemagh`。
- Shemagh 属性列表：51 个属性；已解析必填字段与关键属性选项。
- 未调用商品创建、Offer 定价、库存、ASN 或发货写接口。

**结论：** 目前可推进商品资料准备和成本测算，但不能创建或提交真实商品 Listing：样品/供应商证据尚未收到，且 Noon API 暂未返回任何可用仓库。不要用演示值填充生产商品资料。
