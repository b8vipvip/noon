# Noon KSA 头巾采购准备度审计（生产数据库只读）

> 核验日期：2026-12-31  
> 数据源：生产 Noon Ops SQLite 数据库，只读连接。  
> 目的：区分“供应商线索已登记”与“已完成供应商审核/采购”，避免把草稿误认为可下单资料。

## 1. 数据库完整性与业务记录数量

- SQLite `PRAGMA quick_check`: `ok`
- 用户运营数据库表：33 张
- Suppliers：15 条
- Products：2 条
- Purchase Orders：0 条
- Purchase Order Lines：0 条
- Inventory Movements：0 条
- FBN Inbound Plans / Lines：0 / 0
- GRN Batches：0
- FBN Warehouse Snapshots：0
- Noon Content Submission Claims：0

这说明目前已有供应商线索与 SKU 草稿，但尚无真实采购、收货、库存、入仓或 Noon 商品提交记录。

## 2. 供应商登记状态语义审计

数据库中 15 家供应商的 `status` 均为 `active`，但其 `notes` 均明确标记为 `LEAD_ONLY`、未批准采购且未收到正式报价。因此：

- `active` 仅代表供应商记录当前有效/可使用，不等于尽调通过。
- 15 家均应按“线索”处理，不能直接用于采购批准。
- 没有正式报价、样品验收、营业主体/CR、VAT 发票和来源证明前，不得转为可采购供应商。

### 中国候选（5）

1. Wujiang Yashmagh Textile Co., Ltd. — 公开目录线索；需重新确认历史联系人、80s/2 与 100s/2 样品和报价。
2. Wujiang Youbang Textile Co., Ltd. — Made-in-China 目录线索；核实工厂主体、纤维成分和成品规格。
3. Yiwu Lanna Trading Co., Ltd. — 目录中不同产品规格报价差异明显；页面展示的第三方现场审核报告已过期，需更新证明。
4. Yiwu Jingmi Scarf Co., Ltd. — 公开 Shemagh 产品线索；需核实传统款式、棉含量、克重、织法和 MOQ。
5. Nanjing Kango Outdoor Products Co., Ltd. — 目录价格线索；需先确认是传统 Saudi Shemagh 而非户外/战术头巾。

### 沙特候选（10）

1. Saudi Shemagh Factory — Riyadh 工业区目录线索；核实法人、CR、VAT、产地和小批量批发能力。
2. Mohammed Saad Al Ajlan Sons Co. — 传统男装/头巾渠道线索；核实批发部门、品牌授权和 VAT 发票。
3. Al-Thagar Arabia / Al-Taj — 官网有 Shemagh/纺织品目录；核实批发 MOQ、VAT 发票和 Saudi origin。
4. Alam Al-Hadf Trading Company — Riyadh 本地批发线索；核实主体、发票和库存。
5. Al-Munaiei Store — 官网邀请批发合作；核实 10/30 件转售价、品牌、产地和送仓。
6. KHAIT — 高端 Ghutra/Shemagh 定制线索；核实是否接受 10 件批发。
7. Link Borders Company — 声称向企业及批量项目供货；核实规格、MOQ、VAT 发票和 FBN 配送。
8. Noble.sau / Al-Maraseem United Company Ltd. — 自述专注头巾和长绒棉；B2B 批发能力待确认。
9. Al Ruwais Ghutra Wholesale（Haraj classified）— 未验证分类广告；旧报价与卖家身份均待复核。
10. Royal Shemagh Wholesale（Haraj classified）— 未验证分类广告；广告声称的棉含量和批发价不是正式报价。

具体来源链接、历史报价和核验备注保留在生产供应商登记记录中；本文不把未经验证的广告信息当作有效报价。

## 3. 当前 SKU 草稿状态

| SKU | 名称 | 类目 | 状态 | 已知字段 | 关键缺失 |
|---|---|---|---|---|---|
| `SHEMAGH-RW-CAND-001` | Red/White Shemagh Candidate | Shemagh | draft | 红白格纹（暂定） | 材质、尺寸、净重、包装尺寸/重量、PBarcode、供应商样品 |
| `GHUTRAH-WH-CAND-001` | White Ghutrah Candidate | Ghutrah | draft | 白色（暂定） | 材质、尺寸、净重、包装尺寸/重量、PBarcode、供应商样品 |

当前材质和尺寸字段均为空。不得以供应商宣传文案自动填充 SKU 主档。

## 4. 下一阶段工作顺序

1. 将 15 条记录的“有效线索”与“尽调通过/可采购”状态分离，避免 active 被误解为批准。
2. 优先从中国候选中取得红白 Shemagh 与白色 Ghutrah 样品报价；沙特本地候选并行询问 10/30 件小批量价。
3. 取得书面报价后记录报价币种、有效期、MOQ、材质、尺寸、包装、交期和贸易条款。
4. 样品通过纤维成分、尺寸、缩水、色牢度、做工、包装验收后，才补齐产品主档。
5. KSA FBN 的 Seller ID 资格、仓库分配、IOR/VAT 责任未书面确认前，不批准采购单或 FBN 发货。
6. 每款首批约 10 件仅为预算/试销假设，不是已批准采购数量。

## 5. 本次未执行

- 未更改生产数据库。
- 未把任何供应商从线索状态改为审核通过。
- 未创建采购单、付款、收货、库存或 FBN 入仓计划。
- 未向供应商发送询价或向 Noon 提交商品。
