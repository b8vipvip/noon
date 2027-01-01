# Noon KSA：Global China Directship 与本地 FBN 路线比较

**研究日期：2027-01-01**  
**主体背景：** 中国大陆公司；首发市场 KSA，UAE 后续。  
**范围：** 只依据 Noon Seller Help Center 与 ZATCA 官方公开资料作路线筛选，不构成税务/海关法律意见，不代表当前 Seller Lab 账户已获准。

## 执行结论

不要把中国主体的第一批试销预设为必须先进口到 KSA FBN 仓。Noon 官方已公开一条面向中国卖家的 **Global China Directship** 路线：卖家将订单商品交到 Noon 中国/香港集运点，Noon 负责国际空运、清关和末端派送。该路线的公开说明称中国卖家无需当地商业登记、当地营业执照或当地 VAT setup。

对于 Shemagh/Ghutra 这种轻小商品，该渠道可能适合先验证转化、退货率与真实净回款；本地 KSA FBN 仍可作为第二阶段（在 Seller Lab 仓库权限、进口商责任、VAT 和成本都书面确认后）提高配送体验与库存周转。

**但目前只确认官方帮助中心公开了该方案，尚未确认用户当前 Seller Lab 账号是否已开通该项目、具体计费、退货费、实际转账价及 KSA 适用条款。不得据此直接上架或发货。**

## 1. Noon Global China Directship 已公开要求

来源：  
https://helpcenter.noon.partners/en/category/global-selling/overview-of-noon-global-china-selling-and-step-by-step-setup-guide

官方指南当前列明：

1. **主体与税务说明**：中国卖家可面向 KSA/UAE 销售，指南称不需要当地商业登记、当地营业执照或当地 VAT setup；但需先完成 Cross-Border Invoicing Profile，并通过 Seller Lab 对应流程。
2. **履约分工**：卖家负责商品资料、库存准备、订单商品包装及国内送到 Noon 中国/香港 hub；Noon 负责国际空运、清关和末端派送。
3. **价格限制**：最终售价必须低于 SAR/AED 1,000。
4. **重量限制**：指南说明单件重量阈值为 2kg；计费重量按实际重量与体积重量较高者，体积重量公式为长×宽×高/5000。
5. **条码**：每个 SKU/尺码/颜色变体必须有唯一、可扫描的 1D barcode；条码绑定后不能删除。
6. **商品属性**：上传实际重量、包装尺寸、原产地（CN/HK）及 HS Code；留空 HS Code 时 Noon 可能预测，但卖家填写值会覆盖预测。
7. **仓库与配送模型**：Seller Lab 创建中国或香港 Directship Warehouse；配送模型选 International Logistics | UAE Marketplace | Non-Bulky Items；KSA 另重复添加 KSA Marketplace。
8. **交接**：正向履约仅能选择 drop-off；逆向退货仅能选择 pick。
9. **库存/价格**：Global Price Update 填写 partner_sku、country_code（ae/sa）和 price_usd（指南称为净回款价）；库存更新使用 FBP Stock，需分别有 ae 与 sa 行。
10. **促销限制**：可使用 Noon Ads，但不能参加 deal/discount promotions。
11. **中国集运点**：指南列出东莞和香港 hub 地址、收货时段及联络方式；正式发货前必须在 Seller Lab 实际订单/Shipment 页面确认当前地址与预约规则，不可仅依赖静态网页。

## 2. 与 KSA FBN 的路线比较

| 维度 | Global China Directship | KSA 本地 FBN |
|---|---|---|
| 库存位置 | 中国/香港国内 hub 与卖家备货 | Noon KSA fulfillment warehouse |
| 国际物流/清关 | 官方指南称 Noon 负责 | 需确认卖家/进口商安排及仓库入仓流程 |
| 本地商业登记/VAT | Global China 指南称不需本地 setup；仍需核实账户具体适用资格 | 需先确认卖家实体、IOR、VAT/税务代表及进口安排 |
| 订单履约 | 订单生成后卖家打包并送国内 hub，跨境运输由 Noon 承担 | 预先备货入仓，Noon 处理客户订单 |
| 单件重量 | 官方指南标注 2kg 阈值；按实际/体积重较高者计费 | 按 FBN size tier、shipping weight 和 fee schedule 计费 |
| 促销能力 | 指南称可投 Ads，但不可参加 deal/discount promotions | 依据 KSA FBN 及 Seller Lab 适用促销政策 |
| 退货 | 需核验 reverse pick、退货运费/损耗/处理费用 | 需核验 FBN 退货、移除及不可回收费用 |
| 更适合 | 低风险、低库存的市场验证 | 销量稳定后提高本地配送体验和补货效率 |

## 3. KSA FBN 成本核算不可省略

Noon KSA FBN 费用页：
https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/fulfilled-by-noon-fbn-fees-in-ksa

官方页面说明 FBN 费用按商品尺寸/重量计费，且表中费用不含 VAT；当前公开费率自 2026-09-10 生效。Fashion > Apparel 的默认 referral fee 页面列为 27%，但有 PST/品牌例外，必须以 Seller Lab 对应商品实际费率为准。

KSA FBN outbound fee 页面：
https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/how-to-calculate-the-fbn-outbound-fee-and-the-inventory-removal-fee-in-ksa

应按实际零售包装后的长宽高、实重、售价计算 size tier 与 shipping weight；不能用裸产品重量代替包装重量。

FBN 包装与交付规则：
https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/fbn-packing-and-delivery-policy

官方规则要求正确 palletize/wrap、每个托盘清晰标记 Pallet ID/ASN；每箱只装一个 SKU，且同箱商品必须来自同一 ASN。待真实入仓时按最新 Seller Lab ASN 指引复核。

## 4. KSA VAT 与税务代表：必须区分渠道及实体

ZATCA 官方 Tax Representatives 页面：
https://zatca.gov.sa/en/RulesRegulations/VAT/Pages/tax-agentsrepresentatives.aspx

ZATCA 对非居民应税人列有指定 Tax Representative 的要求；代表在停止任职并获 ZATCA 确认前，对相关税款承担连带责任。不能把该要求机械套用到 Noon Global China Directship，因为 Noon Global China 指南另有渠道安排；必须先确认具体销售模式、开票主体、供应地点和平台代征/申报方式。

ZATCA Digital Economy VAT Guide：
https://zatca.gov.sa/en/HelpCenter/guidelines/Documents/Guideline-For-the-Digital-Economy-Sector-under-VAT-Provisions.pdf

该指南对非居民供应商在 KSA 发生应税供应、登记与税务代表有具体规定。需要结合具体交易结构、平台条款和进口安排判断。

Noon KSA Seller Terms：
https://helpcenter.noon.partners/en/category/program-policies/ksa-seller-terms-and-conditions-tandcs

页面列出自 2026-01-01 起某些 KSA resident seller 在 Noon 未持有有效已验证 VAT 注册号时适用 deemed supplier 机制；该规则不应与中国非居民卖家或 Global China Directship 的规则混为一谈。

## 5. Shemagh/Ghutra 适配检查

每个首发 SKU 在决定 Global China Directship 之前，必须收齐：

- 实际包装后长、宽、高及实重；计算体积重 L×W×H/5000，并与实重比较。
- 唯一 Partner SKU 与唯一 1D barcode；每个尺码/颜色变体单独条码。
- 真实原产地（CN/HK）与可支持该申报的供应商文件。
- HS Code 由合格报关/税务顾问确认；不能将 Noon 自动预测结果视为正式海关分类意见。
- 官方 Global China 账户中 KSA Marketplace delivery model 是否可添加。
- KSA transfer price / net payout 的实际计价规则、平台扣费、退货、不可交付和赔付规则。
- 中国国内送到东莞/香港 hub 的实际费用与可接受的 drop-off 流程。
- 供应商是否能按订单及时逐件包装、贴条码和交货；若不能，应评估国内第三方履约成本。

## 6. 下一步只读核验清单

- [ ] 在现有 Seller Lab 账号查看是否出现 Global China / Cross-Border Invoicing Profile 入口。
- [ ] 查看能否创建 China Directship Warehouse；不点击最终创建/提交。
- [ ] 查看是否可添加 KSA Marketplace 的 International Logistics delivery model；不保存未经确认的配置。
- [ ] 读取实际可用的 Global Price Update、FBP Stock 模板及当前费用/结算说明。
- [ ] 书面确认 Global China 的 KSA 退货、取消、不可交付、VAT/清关、损坏与丢件责任。
- [ ] 取得首批 Shemagh/Ghutra 样品后测量包装尺寸/重量，计算 Global China 与 KSA FBN 两条路线的真实单件利润。
- [ ] 若 Global China 路线在账户可用、质量通过、净回款为正且退货责任清晰后，先用极少 SKU/小库存做受控试点；否则继续推进本地 FBN，但不得在 IOR/VAT/仓库权限未明确时发货。

## 7. 不得越过的操作边界

本研究没有创建 Seller Lab 仓库、Global China invoicing profile、商品、条码、价格、库存或 Shipment；没有向 Noon 提交任何资料，也没有发货。任何实际配置/上架/库存/发货动作必须在确认账户权限、SKU 规格、税务/退货责任和单位经济模型后单独审批。


## 8. 2027-01-01 官方 noon Global Shipping 原文补充：准入、结算与退货

本轮打开并核对 Noon 官方独立的 **noon Global Shipping (NGS)** 文章：
https://supportagent.noon.partners/portal/en/kb/articles/noon-global-shipping-program

该页面说明：
- 资格：卖家须在中国注册，并持有有效的 Chinese Commercial Registration。
- 市场：UAE、KSA、Bahrain、Qatar、Kuwait、Oman（六个市场）。
- 履约：订单产生后，卖家将包裹送至 Noon 中国集运点；Noon 负责从集运点到消费者的跨境物流。
- Transfer Price：卖家在系统中以 USD 填写；排除跨境物流、目的国关税、税费及清关费用，这些由 Noon 管理并向客户收取。
- VAT：该项目说明 Noon 计算并向目的国税务机关缴纳适用 VAT，卖家无需在目的国注册/管理 VAT（仅限该项目适用订单及其合同）。
- 结算：消费者成功妥投后，Noon 向卖家支付所设置的 Transfer Price；该页面明确称该 Transfer Price 不再扣除额外费用，具体 payout 周期仍依 Payment Processing Policy。
- 收款：列出银行账户、Payoneer、LianLian、WorldFirst、PingPong 等方式；必须通过 Noon 审核才能开始收款。
- 退货：可售退货商品会转为 KSA/UAE 当地 FBN 库存，后续适用对应市场 FBN rate card，且仓储费最多豁免 60 天；不可售退货商品可由 Noon 在当地清算（卖家不获销售收入且不收 inventory removal/disposal fee），或卖家选择退回本地仓库（RTV）。

**重要：** Global China Directship 帮助页与 noon Global Shipping 页面使用的项目名称、集货点和流程步骤并非完全一致。Global Shipping 页面说明的六国范围、有效中国商业登记资格、妥投后 Transfer Price 全额支付及退货转 FBN 规则，不能自动套用到 Seller Lab 中名称不同的项目/旧合同。必须先确认当前 Seller ID 实际签署的项目及服务附件，再决定模型参数。

### 与普通 KSA FBP DirectShip fee 的区别

Noon 另有《How to calculate the DirectShip fee in KSA》：
https://supportagent.noon.partners/portal/en/kb/articles/how-to-calculate-the-directship-fee-in-ksa

该表是 KSA **Fulfilled By Partner (FBP)** 订单的普通 DirectShip 出库费，按标准/超大包裹及计费重量收取。例如标准包裹 0.25kg 以下 Drop-off 为 SAR 17，0.25–0.50kg 为 SAR 17.5。它不是 Global Shipping/NGS Transfer Price 的额外扣款，不能重复计入 NGS 模型。

### 业务模型影响

1. Global Shipping 的基础 Transfer Price 模型继续独立于 FBN referral/storage/outbound 与普通 FBP DirectShip fee。
2. 对可售退货，增加“退货转当地 FBN 库存后，后续销售收益/当地 FBN 费用”情景；对不可售退货，增加“无销售回款/清算或 RTV”情景。
3. 不再将所有退货统一视为退回中国；需按项目合同、商品可售性和 RTV 选项分别核算。
4. 妥投后 Transfer Price 不再扣费的说法必须在当前 Seller ID 的 NGS Agreement / Payment Processing Policy 中确认；不能把帮助中心摘要替代合同。
5. 目前未发现当前 Chrome 浏览器会话中有 Noon Seller Lab 标签；没有读取或修改账号权限、Legal Entity、仓库、价格、库存或 Shipment。

### 官方原文
- Noon Global Shipping：https://supportagent.noon.partners/portal/en/kb/articles/noon-global-shipping-program
- Global China Directship：https://helpcenter.noon.partners/en/category/global-selling/overview-of-noon-global-china-selling-and-step-by-step-setup-guide
- KSA FBP DirectShip fee：https://supportagent.noon.partners/portal/en/kb/articles/how-to-calculate-the-directship-fee-in-ksa


## 9. 2027-01-01 付款处理政策核验（NGS 的常规结算门槛）

noon Global Shipping 页面指向普通 Payment Processing Policy。该政策当前公开内容补充了 NGS Transfer Price 的“结算时间/门槛”边界：

- Noon 每周三生成 statement，内容包含该期间已妥投订单、之前 statement 已付款订单在本期新收到的客户退货、平台费用及损坏/退货补偿。
- KSA/UAE 付款按周处理，但须满足正向周结算余额（销售收入扣除退货后大于应付费用）。
- KSA 本地币种银行账户（SAR）最低 payout threshold 为 SAR 100。
- KSA 国际币种银行账户（账户币种不同于 marketplace 币种）最低 payout threshold 为 SAR 1,000。
- 达到门槛后，UAE/KSA statement 对应付款在下一周周四处理；政策称款项通常在到期日后 1–2 个工作日到账，节假日可能延迟。
- 低于门槛的余额滚存到后续周期；Legal Entity 必须已批准并关联店铺、商业文件有效、T&C 已接受、银行资料准确。
- 对周结算单的争议须在 statement 生成后 15 天内提出。

官方来源：
https://helpcenter.noon.partners/en/category/finance-and-payments/payments-processing-policy

**项目影响：** NGS 文章虽然称“成功妥投后按 Transfer Price 支付、Transfer Price 不再扣除额外费用”，但不能据此推断每笔订单即时到账或无周结算门槛。对中国主体使用 USD 收款账户/第三方 payout provider 时，当前政策的“international currency”分类、NGS 专项安排及最低门槛必须以该 Seller ID 的 Payment Method / NGS agreement 核实。模型应把回款时间和资金占用单独列示，不能只看单件 Transfer Price 毛利。
