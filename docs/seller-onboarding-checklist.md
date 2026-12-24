# Noon 国际卖家入驻资料与身份核验清单

更新日期：2026-12-24

## 1. 中国大陆公司应选择什么卖家类别？

中国大陆注册公司面向沙特（KSA）或阿联酋（UAE）销售，按 Noon 当前公开定义属于 **International Seller**（企业注册地在目标销售国家之外）。

## 2. 身份证明：护照与中国居民身份证

Noon 官方页面对身份文件的表述存在差异：

- [Documents Required to Sell on noon](https://helpcenter.noon.partners/en/category/onboarding-and-registration/documents-required-to-sell-on-noon)：International Seller 的 UAE/KSA 表格只明确列出 Passport。
- [Who can sell on noon?](https://helpcenter.noon.partners/en/category/onboarding-and-registration/who-can-sell-on-noon)：Business Representative 的 Accepted ID documents 列出 Passport (all sellers)、Saudi National ID、Emirates ID、Egyptian National ID，以及 **Chinese resident ID (for China)**。
- [Understanding application rejection reasons](https://helpcenter.noon.partners/en/category/onboarding-and-registration/understanding-the-application-rejections-reason-and-how-to-resolve-them)：Business Representative 的证件拒绝原因说明 Passport works everywhere，也接受 Chinese resident ID；护照需完整 bio-data page，其他 ID 需 front and back；身份文件至少需有 15 天有效期。

### 实际准备建议

| 证件 | 官方依据 | 建议 |
|---|---|---|
| 护照 | International Seller 文件表格明确列出 | 最稳妥的默认选择，提供完整个人资料页 |
| 中国居民身份证 | Who Can Sell 与 Rejection Reasons 页面明确列出 | 有官方接受依据，但由于 International Seller 表格只写 Passport，建议先向 Noon 确认是否适用于中国公司 KSA/UAE International Seller |

因此不能说“中国身份证肯定不行”，也不应在没有 Noon 书面确认前承诺身份证一定能通过国际卖家 Legal Entity 审核。

### 向 Noon 确认的英文问题

We are a Mainland China registered company applying as an International Seller for noon KSA and UAE. The International Seller document checklist mentions a passport, while the “Who can sell on noon?” and application rejection guidance also list Chinese resident ID as an accepted Business Representative ID. Can the Chinese resident ID card (front and back) of the person named on our Chinese business licence be used instead of a passport for our KSA/UAE International Seller Legal Entity verification? If yes, are an English translation, notarization or any additional documents required?

## 3. 证件属于谁？法定代表人还是店铺管理员？

Noon 文件清单说明：所需个人身份证明必须属于 Trade License 上列明的人；如果 ID 姓名与 Trade License 不同，需要由授权人员出具 POA，说明指定人员可以代表执照持有人及公司行事。

Who Can Sell 页面说明必须指定 Business Representative 管理账户；如果该代表人不是 Trade License 上列明的 legal owner，需要 POA。

对中国大陆公司：
1. 核对营业执照上列名人员姓名。
2. 如果法定代表人是执照列名人员，准备该人的护照，或在 Noon 确认后准备该人的中国居民身份证。
3. 如果实际 Seller Lab 管理员不是执照列名人员，先确认 POA 模板、签署主体、盖章/公证/翻译要求。
4. 不要自行假定任何股东、董事或员工的证件可以替代执照列名人员证件。

## 4. 公开页面列出的其他资料

| 资料 | 中国公司准备内容 | 注意事项 |
|---|---|---|
| Trade License / Commercial Certificate | 中国大陆营业执照 | 经营范围应允许销售、贸易、制造或分销；核对有效期和 Noon 翻译要求 |
| POA（如需要） | 授权书 | 若 Business Representative 不是执照列名人员，按 Noon 要求出具 |
| Payout authorization | Payoneer / LianLian 等 Noon 当前接受方式的授权资料 | 以 Seller Lab 可选项为准；公司名称、受益人和授权书信息保持一致 |
| Business email | 公司业务邮箱 | 使用长期可访问邮箱 |
| Phone / WhatsApp | 可联系手机号 | 确保能接收验证码和平台通知 |
| Business representative | 店铺业务代表资料 | 姓名必须与提交的身份文件一致 |

## 5. VAT 文件说明

Noon 当前国际卖家资料清单对 UAE/KSA 的 VAT Registration Certificate 标注 Not Required（平台注册文件层面）。

这不等于税务豁免。实际 VAT 义务应根据非居民是否在目标国家作出应税供应、进口商是谁、谁承担税款、Noon 合同如何分配开票/代缴责任判断。请参阅 [完整策略文档](strategy-and-execution-plan.md) 的 VAT 章节。

## 6. 提交前核对

- [ ] 营业执照名称与注册表单企业名称一致。
- [ ] 经营范围包含 Noon 接受的商业/销售/贸易活动。
- [ ] 营业执照在提交时满足 Noon 当前有效期要求。
- [ ] 已选择执照列名人员的身份文件。
- [ ] 如计划使用中国居民身份证，已向 Noon 确认其适用于中国公司 International Seller 的 KSA/UAE 验证。
- [ ] 护照提供完整资料页；身份证提供完整正反面，姓名和有效期清晰。
- [ ] 如账号管理员与执照列名人员不同，已取得 Noon 对 POA 的书面要求。
- [ ] 收款账户受益人名称与公司资料一致。
- [ ] 英文翻译、公司印章、签署和认证要求已确认。
- [ ] KSA 与 UAE 分别完成卖家类别和资料要求核验。

## 7. 敏感资料安全

严禁将以下内容提交到本公开 GitHub 仓库：
- 护照、身份证及个人住址；
- 营业执照完整扫描件；
- 银行流水、账户号码、收款授权书；
- 签字样本、POA 原件；
- Seller Lab 登录信息、验证码、API Token。

本仓库只保存流程、清单和不含个人敏感信息的决策记录。实际资料仅通过 Noon 官方安全上传入口或经核验的官方渠道提交。

## 8. 官方来源

- https://helpcenter.noon.partners/en/category/onboarding-and-registration/documents-required-to-sell-on-noon
- https://helpcenter.noon.partners/en/category/onboarding-and-registration/who-can-sell-on-noon
- https://helpcenter.noon.partners/en/category/onboarding-and-registration/understanding-the-application-rejections-reason-and-how-to-resolve-them
- https://sell.noon.com/uae-en
