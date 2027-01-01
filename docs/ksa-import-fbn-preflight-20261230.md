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


## 9. SABER 纺织品技术法规新发现：头巾 HS 候选编码（2026-12-30）

本轮核对 SABER 官方 HS Code 查询结果，发现以下重要预警：

- SABER 对 HS 621490130000（阿拉伯语品名：مناديل رأس / headscarves）显示适用《纺织品技术法规》（Technical Regulation for Textile Products）。
- 页面列出的证书要求为 Product Conformity Certificate（COC）或 Quality Mark（QM）。
- 这意味着若海关最终将本项目 Shemagh/Ghutrah 归入该编码，不能只准备普通商业发票和装箱单；还必须提前确认 SABER 产品注册、相应合格评定证书以及 Shipment Certificate 的实际办理路径。
- 不能仅因产品在商业上称为 Shemagh/Ghutrah 就直接采用 621490130000。必须让沙特 customs broker 根据实物、纤维成分、织造方式、用途和产品结构确认 12 位 HS code，并在 SABER 以最终编码再次查询适用法规和证书要求。

官方来源：
- SABER HS Code 查询结果（621490130000 / headscarves）：https://saber.sa/Home/HSCodes?query=QNDi9mucYgACBNg3LWH0%2Fy9U+c7nq+AIa9x%2FW3Nq1FauEi2E7qtP3UvZEkwD%2Fv4H
- SABER 平台服务说明：产品注册、商业产品 Product Conformity Certificate、进口商自我声明、Shipment Certificate；页面当前列示 Product Conformity Certificate SAR 500（未含 VAT）、Shipment Certificate SAR 350（未含 VAT），具体是否适用于本 SKU 及实际收费需以申请页面/认证机构报价为准：https://saber.sa/Home/Index?culture=en-US
- SABER 证书办理说明：https://saber.sa/Home/ModalAboutSaber?culture=en-US
- ZATCA 进口指引：发票、提单、原产地文件及视商品性质所需合规证明；须通过 Fasah 完成清关：https://zatca.gov.sa/en/RulesRegulations/Taxes/Pages/customs-bussiness/import-pages/Import-Instructions.aspx

### 本项目新增合规 Gate G3A：SABER 纺织品证书

| 核验项 | 必须取得的证据 | 当前状态 |
|---|---|---|
| 最终 HS 编码 | 清关代理按实物出具书面 12 位编码与归类理由 | 未确认 |
| SABER 适用法规 | 按最终 HS 编码查询并保存官方结果 | 621490130000 候选命中纺织品法规，尚非最终归类 |
| COC / QM | 确认产品应申请 COC 还是可用 QM；取得认证机构书面报价、测试项目、样品要求和周期 | 未申请 |
| 产品注册 | 确认 SABER 产品记录、型号、品牌、制造商和进口商主体字段 | 未创建 |
| Shipment Certificate | 确认商业发票、数量、型号、原产地、装运信息及申请主体 | 未申请 |
| 标签/阿拉伯语信息 | 让认证机构/清关代理按最终法规核对成分、原产地、护理标签和包装标识 | 未确认 |

### 对供应商询价与样品的新增要求

中国供应商与沙特本地供应商均需提供：
1. 产品准确材质成分（百分比）、纱线/织物结构、梭织或针织说明。
2. 适用的检测报告或可供认证机构复测的样品；不得把供应商自行声明当作 COC。
3. 制造商法律名称、工厂地址、原产地和型号/SKU；品牌方与制造商不同时分别说明。
4. 现有 COC、QM、纺织品测试报告的证书号、签发机构、有效期和适用型号；证书不覆盖本型号时不得声称已认证。
5. 可提供的洗涤护理标签、纤维成分标签、原产地标签和包装稿。

**成本控制：** SABER 页面公开列示的 SAR 500 / SAR 350 是平台所示费用项目，不等于完整认证总成本；实验室检测、认证机构服务、样品物流、产品注册、证书更新等费用可能另计。取得最终 HS 编码及 COC/QM 路径之前，不把这些费用或关税设成确定值，也不批准首批进口。

## 10. IOR / VAT 核验补充（官方规则）

- ZATCA Customs Journey 的新进口商/出口商注册服务要求提供 Commercial Registration Number 与 ID，并通过 Fasah 注册及激活账户：https://www.zatca.gov.sa/en/HelpCenter/CustomerJourney/Pages/customs-journey.aspx
- ZATCA Import Instructions 要求进口商准备商业发票、提单、原产地证明（适用时）及商品所需额外文件；通过 Fasah 提交清关申报，页面说明应至少在货物抵港前 48 小时完成相关申报数据：https://zatca.gov.sa/en/RulesRegulations/Taxes/Pages/customs-bussiness/import-pages/Import-Instructions.aspx
- ZATCA VAT 指引说明，进口商须具备在 KSA 进口的资格/许可；海关记录上的 IOR 对进口 VAT 负有责任。货代或清关代理可以代表进口商办理手续，但不因此自动成为 IOR：https://zatca.gov.sa/en/HelpCenter/guidelines/Documents/Guideline-For-the-Digital-Economy-Sector-under-VAT-Provisions.pdf
- ZATCA 对非居民 VAT 纳税人要求指定 Tax Representative；代表可能对税款承担连带责任，不能仅以货代或报关行身份替代税务代表：https://zatca.gov.sa/en/RulesRegulations/VAT/Pages/tax-agentsrepresentatives.aspx

### Noon 运营侧规则补充

Noon 官方 Seller Onboarding FAQ 说明：已注册卖家可在 FBN / FBP 模式中选择履约；FBN 库存需创建 ASN 并发送至相关 Noon 仓库；结算收款须使用添加到 legal entity 的公司银行账户，个人银行账户不接受。该 FAQ 也说明卖家可在 KSA、UAE、Egypt 等市场经营，但跨注册国销售需按相应流程办理。此页面没有回答中国大陆公司在本项目的具体 IOR / VAT / SABER 责任，因此仍须取得 Noon 对该卖家账号及 FBN 进口模型的书面确认：
https://help.noon.com/portal/en/kb/articles/seller-onboarding-faq

### 更新后的硬性放行条件

在以下事项均有书面证据前，维持“不得采购/进口/发货/创建 ASN”的状态：
1. 最终 HS 编码和关税。
2. SABER 纺织品法规适用性及 COC/QM 证书路径。
3. 中国大陆公司是否能成为 IOR；否则替代 IOR 的身份、合同和进口 VAT 凭证安排。
4. 非居民 VAT 注册与 Tax Representative 义务。
5. Noon Seller Lab 的 KSA FBN 仓库可见性、库存容量和合同/进口流程。
6. 样品的实际纤维成分、标签、包装、重量和尺寸。


## 11. 纺织品标签规则与 2026-10-01 SABER 通告的范围澄清（2026-12-30）

本轮进一步核对 SASO 官方《Technical Regulation for Textile Products》标签条款，明确：

- 纺织品标签应包含纤维种类名称及各纤维质量百分比。
- 按产品性质标示重量、尺码或尺寸。
- **外包装必须标示供应商名称及其 Commercial Registration（CR）号码。**
- 标示原产国；如有适用的处理工艺，还需标示处理信息。
- 提供纺织品洗涤、清洁及护理说明/符号；标识应清晰、真实、牢固固定，并按法规要求使用阿拉伯语或阿拉伯语+英语。
- 纤维名称必须采用法规认可的纤维名称；不得在没有证据时标注 100% cotton。多纤维产品须按质量百分比准确标示。

官方依据：
- SASO Textile Products Technical Regulation — Labelling：https://www.saso.gov.sa/en/Laws-And-Regulations/technical_regulations/Documents/TR-for-Textile-Products.pdf#page=8
- SASO Textile Products Technical Regulation — Labels content：https://www.saso.gov.sa/en/Laws-And-Regulations/technical_regulations/Documents/TR-for-Textile-Products.pdf#page=10
- SASO Textile Products Technical Regulation — supplier name and CR on external packaging：https://www.saso.gov.sa/en/Laws-And-Regulations/technical_regulations/Documents/TR-for-Textile-Products.pdf#page=11

**重要范围澄清：** SABER 另有自 2026-10-01 起生效的“供应商名称 + CR 号码”专项通告，但该通告列出的 10 项技术法规包括 LPG 罐车、水上船舶、罐体、拖车、电动平衡车、简单压力容器、儿童约束系统/婴儿车、部分建筑材料、太阳能光伏系统、电梯；**清单没有列出纺织品技术法规**。因此不能声称该专项通告将纺织品纳入其新增范围。纺织品外包装的供应商名称与 CR 要求仍由《纺织品技术法规》本身规定，二者法律来源要分开记录。

专项通告原文：
https://saber.sa/Assets/Home/Circular_Supplier_Name_and_CR_on_Product.pdf

### 对本项目的执行影响

1. 供应商必须提供制造商、出口商、品牌方与 KSA 供应商/进口商的准确法律名称；不能在外包装印一个未经确认的主体。
2. 如果 Global China 模式下由 Noon 或第三方担任进口商/供应商，必须先向 Noon 确认纺织品外包装应显示哪个供应商名称及 CR；不得自行把中国卖家或 Noon 的 CR 印在产品上。
3. 样品和量产包装稿必须经 SABER 合规机构/沙特进口责任方确认后再印刷。
4. 纤维成分、尺寸/重量、原产国、护理标签应在供应商报价和样品验收阶段收集，不能等到发货时补做。


## 16. 生产 Noon Warehouse API 再核验（2026-12-31）

通过已部署 Noon Ops 管理 API 对当前生产 Service Account 执行只读查询：

| 查询 | HTTP | 返回 warehouses | 分页 |
|---|---:|---:|---|
| 不带过滤条件 | 200 | 0 | pages=1, has_more=false |
| fulfillment_system_code=FBN | 200 | 0 | pages=1, has_more=false |

这再次确认：当前生产 API 凭据在 Warehouse List 端点没有返回仓库记录。它不能单独证明 Seller Lab UI 不存在 KSA 仓库，也不能断言卖家账号完全没有 FBN 权限；仍需 Noon Support / Seller Lab 对 Seller ID、Project Code、Service Account 权限和市场仓库可见性进行书面确认。

### 决策

- [x] 2026-12-31 生产只读复核：两种查询均 HTTP 200、0 仓库、无下一页。
- [ ] 获取 Noon 对当前 Seller ID / Service Account 的 KSA FBN 仓库权限和项目配置的书面答复。
- [ ] 在 Seller Lab 页面确认 KSA 仓库、可用容量、ASN 权限及预约入口。
- [ ] 在以上证据齐备前，不创建/封存/预约 ASN，不向 FBN 发货，不写入 Noon 库存。

查询为只读操作，没有创建 ASN、Offer、价格、库存或其他 Noon 业务数据。


## 2027-01-01 Shemagh/Ghutrah 关税与 SABER 细分 HS 核验

本轮直接查阅 ZATCA 官方 Chapter 65 Customs Tariff 与 SABER HS 目录，新增以下高相关候选编码：

| 候选码 | 官方描述 | ZATCA 页面公开税率 | SABER 目录 |
|---|---|---:|---|
| 650500100000 | 刺绣 shimagh / embroidered headgear | 15% | 纺织品技术法规；COC 或 QM |
| 650500200000 | 未刺绣、印花成 shimagh 形态的 ghutra | 5% | 纺织品技术法规；COC 或 QM |
| 650500300000 | ordinary ghutrahs (foil) | 5% | 纺织品技术法规；COC 或 QM |
| 650500800000 | ghutra shawl, embroidered or not | 需按 ZATCA 税则另核 | 纺织品技术法规；COC 或 QM |
| 650500900000 | other | 需按 ZATCA 税则另核 | 纺织品技术法规；COC 或 QM |

**归类边界：**
- 以上不是对任何在售 SKU 的最终归类意见；应按实物是否刺绣、印花、foil、成品形态和用途由沙特报关行/海关书面确认。
- 之前 621490110000（shawls）、621490130000（head kerchiefs）等 6214 目录候选，不应默认作为 shemagh/ghutra 的统一编码；ZATCA 已有 6505 专门细分。
- 对每个 SKU 建立 HS evidence：实物照片、纤维成分、织法、是否刺绣/印花、尺寸、用途、供应商规格书、报关行书面归类理由。
- SABER COC/QM 路径要按最终 6505 子目在官方 HS 目录确认，不能把供应商提供的其他型号证书视为覆盖本型号。

### 进口商 / VAT 的实务边界

ZATCA 2026-05 Digital Economy VAT Guide Issue 2 说明：
- Customs entry 上的 IOR 承担进口 VAT。
- 清关代理只是代表 IOR 办理手续，不会自动成为 IOR。
- VAT 注册企业进口时须提供 TIN，才具备按规则获取进口 VAT 凭证并评估进项抵扣的基础。
- 若非居民卖家无法担任 IOR，货代/物流公司可能以 IOR 身份进口并向卖家或客户追偿 VAT；此时 VAT 可能成为不可抵扣成本，除非进口代表 VAT 注册主体并提供其 TIN。
- 退货/拒收/无法交付的进口 VAT 调整仍须按具体流程确认。

官方依据：
- ZATCA Customs Tariff Search：https://eservices.zatca.gov.sa/sites/sc/en/SCTariffs/Pages/Pages/SearchTariffsPage%20.aspx?SearchFor=65
- SABER HS Code Directory：https://saber.sa/Home/HSCodes
- ZATCA Digital Economy VAT Guide (Issue 2, May 2026)：https://zatca.gov.sa/en/HelpCenter/guidelines/Documents/Guideline-For-the-Digital-Economy-Sector-under-VAT-Provisions.pdf
- ZATCA Tax Representatives：https://zatca.gov.sa/en/RulesRegulations/VAT/Pages/tax-agentsrepresentatives.aspx

### 更新后的样品/供应商资料要求

供应商需对每个 SKU 明确：刺绣/印花/普通 ghutra 类型、织法、纤维成分、GSM、尺寸、原产地、制造主体、标签稿、现有 COC/QM 证书覆盖型号。样品未验收及 HS/SABER 路径未书面确认前，不采购、不进口、不创建 ASN。
