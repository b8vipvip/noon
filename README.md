# Noon 跨境电商项目

> 项目决策与执行总入口。当前阶段为入驻资料准备、履约/税务路径确认和头巾产品小批量验证；尚未完成 Noon 账户审核、VAT/进口商书面确认或首批发货。

## 已确认的经营方向

- **经营主体**：中国大陆公司，持有有效营业执照。
- **市场顺序**：先沙特阿拉伯（KSA），再阿联酋（UAE）。
- **产品方向**：Shemagh / Ghutrah / Keffiyeh（中东头巾），优先研究棉质、礼盒装、不同尺寸/图案等差异化款式。
- **首批测试规模**：暂按每个 SKU 约 10 件做小批量模型；最终数量以供应商 MOQ、平台审核、物流/税务路径和毛利核算为准。
- **供应链**：同时询价中国供应商（如 1688/工厂）与沙特当地供应商，比较到仓总成本、质量、交期、补货速度和合规责任。
- **履约方向**：此前优先考虑 FBN（Fulfilled by noon）批量备货；同时必须比较 Noon Global Shipping（NGS）中国订单集运模式。两者不是同一种服务。
- **执行原则**：先书面确认税务、进口商、入仓资格和费用，再采购/发货；先小批量验证，不因注册页文案推定税务豁免。

## 核心结论（2026-12-24 核验）

1. 中国大陆公司可按 Noon 的 **International Seller** 路径申请 UAE/KSA 市场；Noon 国际卖家文件清单当前标注当地 VAT Registration Certificate 为 Not Required，但这只是平台注册文件要求，不代表当地税法义务豁免。
2. **身份文件有官方页面差异**：International Seller 的 Documents Required 表格只列 Passport；但 Who Can Sell 与 Application Rejections 页面将 Chinese resident ID 列为可接受的 Business Representative 身份证件。因此中国居民身份证有官方接受依据，但建议提交前让 Noon Seller Support 书面确认该证件可用于中国大陆公司 International Seller 的 Legal Entity 验证。若使用身份证，按官方拒绝原因指引提供正反面完整扫描；护照提供完整个人资料页。身份证明必须属于 Trade License 上列明的人；若 Business Representative 不是执照列名的 legal owner/person，应按 Noon 要求提供 POA。**不要把护照、身份证、营业执照或银行文件提交到公开 Git 仓库。**
3. UAE FTA 规定：本地居民企业强制 VAT 注册门槛为 AED 375,000；但非居民企业在 UAE 发生应税供应时，原则上不论金额都须注册，除非 UAE 境内另有责任人承担该笔税款。因此注册页的 AED 375,000 不能直接视为中国公司 FBN 销售的免税额度。
4. 沙特居民企业常见强制登记门槛为 SAR 375,000；非居民若依法承担沙特 VAT 缴税责任，则可能不论金额均须登记，并须关注税务代表要求。
5. **FBN**：库存先进入 Noon 履约仓，Noon 管理仓储、订单履约、配送和退货；跨境国际 FBN 条款要求卖家承担合同列明的费用与税务义务，不能假设 Noon 自动代替卖家完成全部 VAT 注册/申报。
6. **NGS**：Noon 中国卖家项目说明，订单产生后卖家将货交深圳集运点，Noon 负责后续跨境物流、清关和目的国 VAT；页面称卖家无需在目的国注册 VAT 或管理 VAT 缴款。此模式按订单跨境履约，不是提前把批量库存存入 KSA/UAE FBN 仓。
7. FBN 成本不是只有佣金：至少要计入 referral fee、出库/履约费、仓储、跨境物流/保险、关税、进口 VAT、清关/文件费、退货和可能的长期仓储等。以 Noon 对应国家、品类、SKU 尺寸重量的最新费率表和 Seller Lab 计算器为准。

## AI 运营系统开发

- [运营系统开发状态与本地运行说明](README-OPERATIONS.md)
- [AI 运营系统架构与安全边界](docs/ai-operations-architecture.md)

当前已启动服务器直连运营平台建设：部署目标为 `noon.numbot.cn`，服务器通过 SentinelX 受控管理；GitHub 用于源码版本管理、PR、CI 和发布，不作为运行时任务中转。首批 API/Compose 基础代码位于 `backend/` 与 `deploy/`。生产部署前必须配置服务器专用密钥，不能将 `.env` 或真实凭证提交到仓库。

## 项目文档

- [完整分析、经营策略与执行计划](docs/strategy-and-execution-plan.md)
- [入驻资料与身份核验清单](docs/seller-onboarding-checklist.md)

## 官方资料（执行前复核最新版本）

### Noon 入驻、身份与履约
- [Documents Required to Sell on noon](https://helpcenter.noon.partners/en/category/onboarding-and-registration/documents-required-to-sell-on-noon)
- [Who can sell on noon?](https://helpcenter.noon.partners/en/category/onboarding-and-registration/who-can-sell-on-noon)
- [Understanding application rejection reasons](https://helpcenter.noon.partners/en/category/onboarding-and-registration/understanding-the-application-rejections-reason-and-how-to-resolve-them)
- [UAE International Seller Terms](https://helpcenter.noon.partners/en/category/onboarding-and-registration/international-seller-terms-and-conditions-in-uae)
- [What is FBN / noon Express](https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/what-is-fbn-or-noon-express)
- [Noon Global Shipping: Selling from China to UAE/KSA](https://helpcenter.noon.partners/en/category/global-selling/noon-global-shipping-program)
- [FBN fees in KSA](https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/fulfilled-by-noon-fbn-fees-in-ksa)
- [FBN fees in UAE](https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/fulfilled-by-noon-fbn-fees-in-uae)
- [Noon fees and revenue calculator](https://helpcenter.noon.partners/en/category/price-and-inventory/fees-and-revenue-calculator)
- [FBN packing and delivery policy](https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/fbn-packing-and-delivery-policy)

### 官方税务资料
- [UAE FTA VAT registration](https://tax.gov.ae/en/services/vat.registration.aspx)
- [UAE FTA VAT registration rules](https://tax.gov.ae/en/taxes/Vat/vat.topics/registration.for.vat.aspx)
- [ZATCA VAT Guideline for Electronic Contracts](https://zatca.gov.sa/en/HelpCenter/guidelines/Documents/VAT-Guideline-for-Electronic-Contracts.pdf)
- [ZATCA VAT Guideline for Digital Economy](https://zatca.gov.sa/en/HelpCenter/guidelines/Documents/Guideline-For-the-Digital-Economy-Sector-under-VAT-Provisions.pdf)
- [ZATCA Tax Agents / Representatives](https://zatca.gov.sa/en/RulesRegulations/VAT/Pages/tax-agentsrepresentatives.aspx)

## 项目状态

- [x] 明确中国大陆公司为经营主体。
- [x] 明确 KSA 优先、UAE 第二阶段。
- [x] 确定头巾为首批研究品类。
- [x] 记录 FBN 与 NGS 的区别及 VAT 风险。
- [x] 核对身份文件：护照是 International Seller 文件清单明确列出的选项；Noon 另两份官方页面明确列出中国居民身份证可作为 Business Representative ID。正式提交前确认两页面规则适用于本账户。
- [ ] 完成 Noon 国际卖家账户注册及审核。
- [ ] 获得 Noon 对中国公司 KSA FBN 资格、Importer of Record、VAT 责任的书面答复。
- [ ] 完成 KSA 非居民 VAT / 税务代表适用性确认。
- [ ] 获得中国与沙特供应商报价、样品和质量对比。
- [ ] 以实际费率完成每个 SKU 的单位经济模型。
- [ ] 通过合规与毛利 Gate 后，首批每 SKU 约 10 件试销。
- [ ] 完成 KSA 试销复盘后，再决定 UAE 扩张。

## 重要边界

本仓库是经营研究和执行记录，不构成法律、税务或海关意见。VAT 责任取决于实际交易结构、货权、进口商身份、供应地点、平台合同和当地法规。Noon 页面、税法和费率会变化；在产生税务义务或发货前，应取得 Noon 书面答复，并由熟悉跨境电商的 KSA/UAE 税务与清关专业人士复核。
