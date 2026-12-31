# KSA / UAE 税务与进口责任矩阵：FBN vs Global China Directship

> 更新日期：2026-12-31  
> 主体假设：中国大陆公司；首发市场 KSA，后续 UAE。  
> 重要：本文是公开官方资料的业务核验清单，不构成法律/税务意见。最终责任取决于 Seller ID、签署的 Seller Terms、FBN Service Annex、实际进口申报及交易结构。

## 1. 必须分开处理的两种履约模式

### A. FBN（提前批量入仓）

商品先批量进入 KSA/UAE 的 Noon FBN 仓，再由平台履约。这里涉及真实进口、仓内本地库存和本地销售。不得把 Global China Directship 的“无需当地 VAT 设置/Noon 管理跨境清关”直接套用到 FBN。

KSA FBN 服务附件明确：FBN 费用受 Seller Terms 约束，费用按商品尺寸和重量计费，公布费用不含 VAT。见 [Noon KSA FBN fees](https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/fulfilled-by-noon-fbn-fees-in-ksa)。

### B. Global China Directship / Global Shipping

Noon 的 Global China 指南称，中国卖家可向 KSA/UAE 消费者销售，无需当地商业注册、贸易许可证或本地 VAT 设置；卖家负责中国境内备货、包装并交到 Noon 深圳/香港集运点，Noon 处理国际空运、目的国清关及末端配送。Transfer Price 公式为商品成本 + 目标利润 + 运至 Noon 国内集运点的国内运费；不应把国际运费、目的国关税/VAT 再加进卖家 Transfer Price。

来源：
- [Noon Global China setup guide](https://helpcenter.noon.partners/en/category/global-selling/overview-of-noon-global-china-selling-and-step-by-step-setup-guide)
- [Noon Global Shipping program](https://helpcenter.noon.partners/en/category/global-selling/noon-global-shipping-program)

**适用边界：** 上述结论只适用于 Seller Lab 明确启用且合同覆盖的 Global China Directship / Global Shipping 订单，不证明同一中国公司可以在 FBN 模式下免除 KSA/UAE VAT、进口商或税务代表义务。

## 2. 官方税务规则摘录与初步影响

| 市场 / 事项 | 官方公开规则 | 对本项目的影响 | 仍需核实 |
|---|---|---|---|
| KSA 非居民 VAT | ZATCA 指引称：非居民且无 KSA 固定营业场所的供应商，在其承担 KSA VAT 申报/缴税义务时，即使金额很小也须注册；应在触发义务后的期限内办理，并指定税务代表。 | 如果 FBN 结构使中国公司成为 KSA 本地应税供应方，不能依赖 SAR 375,000 居民门槛免注册。 | Noon 是否作为法定责任人代收/代缴；进口与本地销售的供应方身份、发票开具方、退货时进口 VAT 是否可抵扣。 |
| KSA 税务代表 | ZATCA 说明所有非居民应税人必须有税务代表；税务代表在规则范围内承担共同缴税责任。 | 如果中国公司成为 KSA 非居民 VAT 纳税人，税务代表成本和责任需纳入模型。 | 适用的代表资格、授权协议、服务费和责任上限。 |
| UAE 非居民 VAT | UAE FTA：非居民企业在 UAE 作出应税供应，原则上无金额门槛强制登记，除非另有 UAE 境内责任人负责缴税。 | FBN 本地库存销售如由中国公司作出应税供应，需确认是否需要 UAE VAT TRN。 | Noon 是否是特定供应的法定缴税责任人；FBN 合同和发票流程如何规定。 |
| Noon KSA onboarding | Noon KSA Seller Terms 将非 KSA 法人 VAT 注册证书列入 onboarding documents（如适用）。 | Noon 合同本身也要求判断非居民 VAT 文件是否适用；不能只看国际卖家营销页面。 | 当前 Seller ID 的 Legal Entity 审核结果、VAT 文档状态和适用条款。 |
| Noon Global China | Noon 指南称该项目由 Noon 处理国际运输、清关、目的国关税/VAT，并向消费者收取目的国费用。 | 若 Seller Lab 明确启用该项目，可单独评估 Transfer Price 模型；不应混入 FBN 成本模型。 | KSA 订单的消费者发票、退款/退货、平台服务费发票、Seller settlement statement 和项目附件。 |

官方来源：
- ZATCA 非居民供应商注册说明（Digital Economy VAT Guideline）：https://zatca.gov.sa/en/HelpCenter/guidelines/Documents/Guideline-For-the-Digital-Economy-Sector-under-VAT-Provisions.pdf
- ZATCA Tax Representatives：https://zatca.gov.sa/en/RulesRegulations/VAT/Pages/tax-agentsrepresentatives.aspx
- UAE FTA non-resident FAQ：https://tax.gov.ae/en/faq.aspx?keyword=Will+non-residents+be+required+to+register+for+VAT%3F
- UAE FTA VAT registration：https://tax.gov.ae/en/services/vat.registration.aspx
- Noon KSA Seller Terms：https://helpcenter.noon.partners/en/category/onboarding-and-registration/ksa-seller-terms-and-conditions-tandcs

## 3. FBN 模式下必须取得的书面答复

要求 Noon 针对当前中国大陆 Seller ID 和 KSA FBN 逐条书面确认：

1. 中国大陆公司是否可直接成为 KSA FBN 的卖方和库存所有人；是否必须先取得 KSA VAT TRN。
2. FBN 首批入仓的 Importer of Record（IOR）是谁，谁负责报关、HS Code、关税、进口 VAT 及清关文件。
3. 若 Noon、物流商或当地代理作为 IOR，是否有正式授权/服务附件；进口 VAT 的税单抬头和可抵扣主体是谁。
4. KSA FBN 库存售出时，谁是法定供应方、谁向消费者开具 15% VAT 税票、谁申报销项 VAT。
5. 中国非居民卖家是否须按 ZATCA 规则注册 VAT 并委任经批准的 Tax Representative。
6. 退货、取消、拒收、库存移除时，进口 VAT、关税、FBN fees 是否可退/抵扣；Noon 是否提供 order-level VAT statement。
7. 从 KSA 本地供应商采购并交 FBN 是否改变 IOR；本地供应商是否开具有效 VAT tax invoice，卖家是否仍是本地销售的 VAT 供应方。
8. FBN Service Annex、结算/扣费样例、消费者税票样例、进口报关样例及退货 VAT 调整样例。

## 4. Global China Directship 模式需独立确认

1. Seller Lab 当前是否显示 Global China / Global Shipping 项目资格和签约状态。
2. China origin Invoicing Profile、Legal Entity、Payment Method、Agreement 是否全部通过。
3. KSA 是否已启用可用的 China Directship warehouse、Non-Bulky / International Logistics。
4. Transfer Price 币种、汇率、结算周期、妥投条件、取消/拒收/丢件/退货扣款。
5. Noon 对目的国 VAT/关税的代收、申报和付款证明，以及消费者发票由谁开具。
6. Shemagh/Ghutrah 纺织品的 HS Code、标签、产品合规、SABER/COC/QM 是否适用及责任分工。

## 5. 运营决策门禁

| 事项 | 当前状态 | 放行要求 |
|---|---|---|
| KSA FBN 税务责任 | <span>未获 Noon 针对当前 Seller ID 的书面答复</span> | 取得 IOR / import VAT / local VAT / invoice / tax representative 书面责任矩阵 |
| UAE FBN 税务责任 | 未核实 | UAE FTA 规则 + Noon 合同 + 实际交易结构复核 |
| Global China 资格 | 公开指南存在，当前 Seller Lab 资格未核实 | Seller Lab 显示项目、Invoicing Profile 和合同状态均完成 |
| 供应商样品 | 未收到 | 实物样品通过材质、尺寸、缩水、色牢度和包装验收 |
| 批量采购/发货 | 未授权 | 用户单独批准 SKU、数量、预算、税务结构和发货计划 |

**执行原则：** 在 KSA FBN 的税务/IOR 责任和样品验收未闭环前，不批量采购、不付款、不向 FBN 仓发货。Global China Directship 可作为另一条独立方案继续核验，但不能视为 FBN 的自动替代或豁免。
