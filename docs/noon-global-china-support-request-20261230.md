

## 2027-01-01 Payment Processing Policy 新增结算核验

Noon Global Shipping 页面将 payout 指向常规 Payment Processing Policy。该政策当前公开说明：
- 每周三生成 statement；包含妥投订单、已付款订单的新客户退货、平台费用和损坏/退货补偿。
- KSA 本地 SAR 银行账户 payout threshold 为 SAR 100；国际币种银行账户（币种与 marketplace 不同）threshold 为 SAR 1,000。
- KSA/UAE 付款在周四处理（对应周三 statement 后的下一周）；通常 1–2 个工作日到账。
- 余额不足门槛滚存；需正向周结算余额、Legal Entity approved、T&C accepted、银行资料有效。
- statement 争议须在生成后 15 天内提出。

请确认这些一般门槛是否原样适用于当前 Seller ID 的 NGS/Global China Directship，以及 Payoneer/LianLian/WorldFirst/PingPong 的结算币种分类、实际门槛、FX、费用和到账时间。不能仅依据 NGS 页面“Transfer Price 无额外扣费”推断每单即时到账。


## 2027-01-01 Global Shipping 官方原文新增核验问题

Noon 官方 noon Global Shipping 页面新增了以下项目级说明：须有有效中国商业登记；可覆盖 KSA/UAE/Bahrain/Qatar/Kuwait/Oman；妥投后按 USD Transfer Price 支付且该金额不再扣除额外费用；可售退货转为当地 FBN 库存（FBN 费率适用、最多 60 天仓储费豁免）；不可售退货当地清算无卖家收入或可选择 RTV。

请针对当前 Seller ID 书面确认：
- 当前合同究竟属于 noon Global Shipping (NGS) 还是 noon Global China Directship，哪些项目条款/费率适用？
- 当前中国大陆公司有效商业登记是否已满足 NGS 资格，是否还需其他审核？
- 订单妥投后 Transfer Price 是否足额支付、是否有任何平台/银行/FX扣费，结算周期与汇率如何确定？
- 可售退货转当地 FBN 后，后续售价由谁决定、当地 FBN referral/outbound/storage/return fees 如何收取；60 天仓储豁免的起止点和适用范围是什么？
- 不可售退货清算是否确实无移除/处置费，RTV 费用、地址和流程是什么？
- NGS 专项 VAT/清关安排如何与当前 Seller Terms、纺织品 SABER/标签义务衔接？
- 普通 KSA FBP DirectShip fee table 不适用于 NGS Transfer Price 的说法是否在当前合同中得到确认？

普通 KSA FBP DirectShip fee（标准包裹 0.25kg 以下 drop-off SAR 17 等）与 Global Shipping Transfer Price 不可混淆；请提供本 Seller ID 适用的具体费率表与合同条款。
# Noon Global China Directship — Seller Support 确认邮件模板

> 当前仅为待发送草稿；尚未发送。请在 Seller Lab 官方工单/官方邮箱中填写真实公司信息与 Seller ID。不要在普通邮件中发送管理员密码、API 私钥、护照或银行账户完整信息。

**To:** seller@noon.com  
**Subject:** Written confirmation required — Global China Directship eligibility and KSA terms for a Mainland China seller

Hello noon Global Selling Support,

We are a company registered in Mainland China and would like to confirm our eligibility and operating requirements for the noon Global China Directship program, with Saudi Arabia (KSA) as our first marketplace.

Our intended products are woven textile men's headscarves (red/white Shemagh and white Ghutra). We are considering a small initial test and will not publish prices, stock or create shipments until the program and compliance requirements are confirmed.

Please confirm the following for our specific Seller ID and legal entity:

## 1. Program eligibility and onboarding
1. Is our Mainland China legal entity and current Seller ID approved for **noon Global China Directship** to KSA, or are we currently approved only as an International Seller under another fulfillment model?
2. Which exact program/contract must appear in Seller Lab for China-origin KSA Directship?
3. Does the program support woven textile Shemagh/Ghutra in the relevant KSA category, and are there any category or brand restrictions?

## 2. Invoicing profile and origin warehouse
4. For China origin, which Legal Entity documents and company details are required in the Cross-Border Invoicing Profile?
5. Must the China-origin Legal Entity be newly approved, or can an existing approved Legal Entity be linked?
6. Which payment methods are currently accepted for settlement, and what are the settlement currency, FX conversion method and payout schedule?
7. Can we create a China Directship Warehouse and enable **International Logistics → KSA Marketplace → Non-Bulky Items** under our Seller ID?
8. Please confirm the processing-time limit, forward handover method (drop-off), reverse handover method (pick), and the currently valid consolidation hub receiving instructions.

## 3. Transfer Price, settlement and returns
9. The Global China guide states: **Transfer Price = Product Cost + Target Profit + Domestic Shipping to noon hubs**. Please confirm that the submitted USD Transfer Price is the seller's net payout amount per unit, not the customer-facing retail price.
10. Please provide a worked settlement example for one KSA order, showing all deductions, FX treatment, payment fees, adjustments and payout timing.
11. How are cancellations, failed delivery, customer returns, refunds, damaged/lost shipments and reverse logistics charged or deducted from the seller's Transfer Price?
12. Are there any additional referral, fulfillment, handling, service, advertising or other fees deducted from the Transfer Price?
13. The guide states the final selling price must remain below SAR 1,000 and China-origin sellers cannot participate in deal/discount promotions. Please confirm the current restrictions and whether noon Ads are available for KSA.

## 4. KSA customs, VAT and product compliance
14. The Global China guide says noon manages international air freight, customs clearance, destination customs duties and destination VAT. Please confirm which party is the importer/declarant of record for KSA orders, whose name appears on customs records, and which party is responsible for import VAT and customer sales VAT.
15. KSA Seller Terms generally list non-resident VAT registration among onboarding documents and place tax obligations on sellers. Please identify the specific Global China program clause or addendum that applies to our Seller ID and explain how it interacts with the general KSA Seller Terms.
16. For textile headscarves, does noon's Global China customs process cover SABER registration, textile COC/QM and Shipment Certificate requirements? If not, which party must arrange each certificate and provide the importer/CR details?
17. Our preliminary SABER HS lookup for 621490130000 (Headscarves) displays the Textile Products Technical Regulation and COC or QM. We understand the final HS code must be confirmed against the actual product by the relevant customs/compliance professional. Please confirm whether noon has a required HS code or product compliance document list for this category.
18. SASO's Textile Products Technical Regulation itself requires supplier name and Commercial Registration number on the external packaging, plus fiber composition/percentages, weight/size/dimensions, country of origin and care information. For Global China Directship, whose exact legal name and CR number must appear as the supplier on the outer packaging (the China seller, Noon, or another importer)? Please identify the contract/regulatory basis and provide the approved label specification. The separate SABER circular effective 1 October 2026 lists 10 technical regulations but does not list textiles; please confirm that we should follow the Textile Products Technical Regulation's own labeling clause for this product.

## 5. Documents and written confirmation
Please share:
- The current Global China Directship KSA agreement/service annex and relevant program policies.
- Current fee/settlement schedule and a sample settlement statement.
- KSA return/reverse logistics policy for China-origin orders.
- Product/category compliance checklist for woven textile Shemagh/Ghutra.
- Confirmation that our Seller ID can create the China-origin KSA delivery model and Directship Warehouse.

We plan to start with a small, controlled test only after the above is confirmed. This request is for clarification and does not constitute a purchase order, stock commitment or shipment instruction.

Thank you.

Best regards,  
[Company legal name]  
[Seller ID]  
[Authorized business representative]  
[Business email]  
[Phone / WhatsApp]

---

## Internal send checklist

- [ ] Verify recipient from current official Noon Seller Lab/help center.
- [ ] Insert correct legal entity name and Seller ID.
- [ ] Attach only non-sensitive business registration information if requested through the official secure portal.
- [ ] Do not include passwords, API private keys, OTPs, full bank details or identity documents in ordinary email.
- [ ] Save the support ticket ID and Noon’s complete written response in the project records.
- [ ] Map every response to Issue #191 and the relevant readiness gate.
