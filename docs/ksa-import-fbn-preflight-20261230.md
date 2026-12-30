# KSA 进口与 Noon FBN 入仓前置核验（2026-12-30）

## 1. 适用范围与决策边界

- 卖家主体：中国大陆公司。
- 首发市场：沙特阿拉伯（KSA）。
- 商品：Shemagh / Ghutrah / Keffiyeh（纺织头巾）。
- 目标履约：FBN；中国供货与沙特本地采购并行比较。
- 试销假设：每个 SKU 约 10 件，尚未授权采购或发货。

本文只定义合规核验和运营准备，不构成沙特海关归类、税务或法律意见。HS 编码、关税税率、进口许可、Importer of Record（IOR）及 VAT 责任，必须由有资质的沙特 customs broker / tax adviser 和 Noon 书面确认。

## 2. ZATCA 官方进口文件与流程

截至 2026-12-30，ZATCA Import Instructions 页面列出进口前通常需要：
1. Commercial Invoice（商业发票）。
2. Bill of Lading（提单）。
3. Certificate of Origin（原产地证；若原产地已清楚确定，页面注明存在例外）。
4. 视商品性质需要的其他文件/产品登记或合规证明。

进口商需在 Fasah 完成清关程序并提交海关申报；ZATCA 页面要求在货物抵达入境口岸前至少 48 小时提交相关数据/申报。具体货物是否有额外条件，应按 Customs Tariff 对应商品编码核查，或由清关代理确认。

官方来源：
- https://zatca.gov.sa/en/RulesRegulations/Taxes/Pages/customs-bussiness/import-pages/Import-Instructions.aspx
- https://zatca.gov.sa/en/eServices/Pages/eServices-234.aspx （Fasah 进口商/出口商注册）
- https://www.zatca.gov.sa/en/eServices/Pages/Product-Identification.aspx （Product Identification 服务）

### 纺织头巾的海关归类控制

- 不要直接把 Shemagh/Ghutrah 统一指定某个 HS 编码；纤维成分、针织/梭织、产品形态和海关解释可能影响归类。
- 供应商必须提供准确纤维成分、织造方式、产品用途、产品照片、尺寸及样品。
- 让沙特清关代理依据实物和最新 Saudi Customs Tariff 确认 HS code、关税税率、是否需要产品注册/标签或额外许可，并提供书面依据。
- 归类未确认前，利润模型的关税项目必须标记为“待报价/待核验”，不能用猜测税率当作实际成本。

## 3. Importer of Record 与 VAT 责任矩阵

ZATCA VAT 指引说明：从 GCC 以外进口至 KSA 的货物通常适用 15% import VAT；海关进口商负责在进口环节缴纳。进口 VAT 的抵扣资格与海关记录上的进口商身份及其应税经营用途相关。若第三方仅代为进口、并非为其自身应税经营活动进口，卖方不应假定自己可以抵扣该笔进口 VAT。

官方 VAT 指引：
- https://zatca.gov.sa/en/HelpCenter/guidelines/Documents/Guideline-on-Input-Tax-Deduction-under-VAT-Provisions.pdf （第 4.4 节 VAT Paid on Imports）

| 事项 | 必须确认的问题 | 当前状态 |
|---|---|---|
| IOR | 中国大陆公司是否可直接作为 KSA IOR？是否必须由当地进口商/代理承担？ | 未获 Noon 书面答复 |
| 进口 VAT | 谁在 Fasah/海关申报并缴纳 15% import VAT？ | 未确认 |
| 抵扣权 | 海关进口商是否为有权抵扣的 VAT 纳税人，货物是否用于其应税活动？ | 未确认 |
| 关税 | 最终 HS code、税率、计税基础、优惠原产地文件要求 | 待实物与代理核验 |
| 当地销售 VAT | 中国非居民卖家是否须 KSA VAT 注册、指定税务代表？谁向买家开票/申报？ | 未获书面税务意见 |
| FBN 合同 | Noon 的 FBN 服务附件如何分配进口、清关、VAT、货损及退货责任？ | 待取得适用合同/附件 |

**重要：** 15% 是进口 VAT 的一般税率信息，不等于已确认本项目应由谁承担、谁可抵扣或是否存在特殊安排。平台开户时 VAT 文件显示 Not Required 也不等于后续经营的 VAT 豁免。

## 4. Noon FBN 仓库、ASN 与包装

Noon 官方帮助中心说明：
- Seller Lab 的 FBN → My ASN & Storage 可查看 Shipments、Storage、Requests、Product Dimensions 等。
- 创建 ASN 时可从 Catalog 选择商品，或上传 CSV；需提供 SKU、数量、尺寸和重量。
- ASN 创建后可编辑或取消；Sealed 后不可编辑，但仍可取消或预约。
- 预约时从 Seller Lab 显示的有可用空间的仓库中选择仓库和时间槽。不得自行选用未显示的仓库地址。
- 服装/纺织品需使用密封 Polybag；每箱/托盘应遵守 ASN 与 SKU 分隔、标识和包装规则。
- 交仓时按要求携带打印的 ASN 文件；收货后关注 GRN 的 Accepted / Rejected / Unidentified 数量。

官方来源：
- https://supportagent.noon.partners/portal/en/kb/articles/fbn-storage-and-inventory-transfers
- https://supportagent.noon.partners/portal/en/kb/articles/fbn-packing-and-delivery-policy

### 当前生产账号 API 只读核验（2026-12-30）

通过生产 Service Account 只读调用 Warehouse API：
- 不带过滤条件：成功返回 1 页，warehouses 数量 0，has_more=false。
- 使用 fulfillment_system_code=FBN 过滤：成功返回 1 页，warehouses 数量 0，has_more=false。
- 这说明当前 API 身份在该端点未返回仓库记录；不能据此断言 Seller Lab UI 也没有仓库，也不能推断账号完全没有 FBN 权限。

在 Seller Lab 中由账号持有人/授权运营人员核对：
1. FBN → My ASN & Storage 是否可见。
2. Storage 是否显示标准/超大件等库存空间。
3. Create ASN 页面是否显示 KSA 可用仓库。
4. Product Dimensions 是否能读取目标 SKU 的尺寸与重量。
5. 将 Seller Lab 页面显示的仓库/市场信息与 Service Account Project / API 权限交叉核对。

**未看到 KSA 可用仓库之前，不创建、封存或预约 ASN；不得把猜测的仓库地址写入发货单。**

## 5. 首批 Shemagh 的 FBN 入仓准备清单

### 供应商/商品资料
- [ ] 供应商法律主体与商业登记已核验。
- [ ] 商品纤维成分、织造方式、尺寸、GSM、颜色、原产地有书面资料。
- [ ] 每个 SKU 的 GTIN/barcode 与 Noon Catalog 对应关系确认。
- [ ] 英文/阿拉伯语商品内容和平台审核状态确认。
- [ ] 供应商正式报价、Incoterm、交期、付款条件、质量承诺与退货责任留档。

### 实物样品与包装
- [ ] 样品实物验收通过：尺寸、重量、GSM、色牢度、缩水、起球、缝边。
- [ ] 单件使用密封 Polybag；条码/标签清晰且不遮挡。
- [ ] 实测每件包装后的长、宽、高和重量；不能用裸品尺寸替代。
- [ ] 以实际包装数据核对 Noon VMS size tier 和 chargeable weight。
- [ ] 按 SKU 分箱；箱数、件数、ASN 标识、托盘要求与 Noon 指引一致。
- [ ] 保留装箱照片、抽检记录和供应商批次信息。

### 进口与发货
- [ ] 清关代理书面确认 HS code、关税、产品注册/标签/许可要求。
- [ ] IOR、Fasah 账号、海关申报、进口 VAT 缴款和抵扣责任已书面确定。
- [ ] 商业发票、装箱单、提单、原产地文件及其他适用文件准备完毕。
- [ ] Fasah 申报时间满足抵港前至少 48 小时要求。
- [ ] Noon Seller Lab 已显示 KSA 可用 FBN 仓库及可预约容量。
- [ ] ASN 数量、SKU、尺寸/重量与实货一致；尚未确认货物与仓库前不 Seal。
- [ ] 已取得 Noon 预约时段、仓库地址和打印转仓文件。

## 6. 向 Noon 提交的书面问题（英文）

Subject: Written confirmation required — Mainland China International Seller, KSA FBN import and VAT responsibilities

Hello noon Seller Support,

We are a company registered in Mainland China and are onboarding/operating as an International Seller for the KSA marketplace. Our intended products are men's woven textile Shemagh and Ghutrah. We are evaluating KSA Fulfilled by noon (FBN), with goods sourced either from China or from Saudi local suppliers.

Before purchasing or shipping inventory, please confirm in writing:

1. Can our Mainland China legal entity be the importer of record for goods imported into Saudi Arabia for KSA FBN? If not, which party is the importer of record under the applicable FBN import model?
2. Who files the customs declaration in Fasah and pays import customs duty and 15% import VAT?
3. If a third-party importer or noon-appointed party is used, whose name appears on the customs declaration and import VAT evidence? Can the Mainland China seller claim any input VAT deduction, and on what legal basis?
4. Does our Mainland China entity need KSA VAT registration and/or a ZATCA-approved tax representative for this FBN model? Who issues the customer tax invoice and reports local sales VAT?
5. Does sourcing goods from a Saudi local supplier and delivering them to an FBN warehouse change the VAT, invoicing or seller-of-record treatment?
6. Please provide the KSA FBN Service Annex, applicable import/clearance process, fee schedule, and sample settlement/tax invoice documents for an International Seller.
7. Our production Warehouse API Service Account currently returns an empty warehouse list (one page, no next token). Please confirm whether this account/project has KSA FBN warehouse visibility and which permission or project configuration is required.
8. Please confirm the exact Seller Lab workflow for KSA FBN ASN creation, available warehouses, product dimensions, appointment booking and required packaging for textile scarves.

We will not create or seal an ASN or dispatch stock until the importer, VAT, warehouse and appointment requirements are confirmed.

Kind regards,
[Company legal name]
[Seller ID / Project code — submit only through the official support ticket]

## 7. 采购与发货决策门

| Gate | 通过标准 | 不通过时 |
|---|---|---|
| G1 供应商 | 主体、正式报价、原产地、样品来源可追溯 | 只保留候选，不下单 |
| G2 样品 | 质量、包装、尺寸/重量实测通过 | 返样或换供应商 |
| G3 关税归类 | 清关代理给出书面 HS code 和成本 | 不锁定到岸成本 |
| G4 IOR/VAT | Noon + 专业税务意见明确责任人和抵扣/开票路径 | 不安排进口 |
| G5 FBN 仓库 | Seller Lab 显示可用 KSA 仓库和容量 | 不创建/封存 ASN |
| G6 单件经济 | 加入采购、头程、关税、进口 VAT 现金流、Noon 费率、退货、广告、汇兑和资金成本后仍满足目标毛利 | 重定价/换采购路径 |
| G7 发货 | 文件、Fasah 申报、ASN、预约、包装全部一致 | 不交货 |

## 8. 当前结论

当前可继续做竞品、供应商询价、样品和利润敏感性分析；但由于 IOR/VAT 尚无书面结论，且生产 API 尚未返回 KSA FBN 仓库，不批准商业批量采购、国际发货、ASN 创建/封存/预约或 Noon 库存/价格写入。


### Noon KSA 包装档位与计费重量（补充）

Noon 的 KSA FBN outbound 计算指南明确要求：
- 先用完整包装后的最长边、中间边、最短边确定 Small / Standard / Large Envelope、Standard Parcel、Oversize、Extra Oversize 或 Bulky。
- 将商品实重与对应包装材料重量相加，再按最近的 50g 取整。
- 包装材料重量：Small Envelope 20g；Standard/Large Envelope 40g；Standard Parcel 100g；Oversize/Extra Oversize 240g；Bulky 400g。
- 各档位另有最大计费重量；超过上限需升级档位。
- 费率按 ASP < SAR 25 与 > SAR 25 区分；恰好 SAR 25 的边界需要在 Seller Lab 核对。

官方计算指南：
https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/how-to-calculate-the-fbn-outbound-fee-and-the-inventory-removal-fee-in-ksa

运营要求：样品称重必须分别记录裸品实重、包装材料实重和最终包装后三边尺寸；利润估算器会自动分类，但最终以 Seller Lab/VMS 的实测档位和计费重量为准。
