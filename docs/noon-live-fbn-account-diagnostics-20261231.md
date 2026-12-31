# Noon KSA 生产账户 FBN 数据只读诊断

> 核验日期：2026-12-31  
> 数据源：当前配置的 Noon Seller API 生产凭证。  
> 范围：仅读取仓库和生成/下载库存报表；没有创建商品、Offer、价格、库存或 ASN。

## 1. 认证与接口可用性

- Seller API 认证：成功。
- `whoami` 身份验证：成功（未输出个人身份信息）。
- Project code：已配置（本文不重复账号标识）。
- Content API 类目列表：成功，返回 6,815 个类目。
- Shemagh 类目属性：成功，返回 51 个属性。
- Export category list：成功，返回 FBN 库存明细、FBN 库存流水、FBN 库存账龄等报表类别。

## 2. Warehouse API 实测

接口：`POST /warehouse-platform/v1/warehouses/list`

| 查询条件 | 返回仓库数 | 页数 | has_more |
|---|---:|---:|---|
| 无筛选 | 0 | 1 | false |
| fulfillment_system_code=FBN | 0 | 1 | false |
| fulfillment_system_code=FBN_KSA | 0 | 1 | false |
| fulfillment_system_code=FBN_SA | 0 | 1 | false |
| fulfillment_system_code=NOON_FBN | 0 | 1 | false |

每次响应均包含合法 `warehouses: []`，没有分页游标；不是本地分页循环中途停止，也不是响应缺少字段。

## 3. 真实 FBN 报表核验

| 报表类别 | Export code | 状态 | CSV 数据行数 | 结论 |
|---|---|---|---:|---|
| `fbn_inventory_fbninventorydetailreport` | EXP4HBOZFCIG | COMPLETE | 0 | 只有 19 列表头，无 KSA 商品库存明细 |
| `fbn_inventoryv2_ledgersummaryview` | EXP445QLAEQO | COMPLETE | 0 | 只有 21 列表头，无 KSA 库存流水汇总 |
| `fbn_inventoryv2_aging` | EXP4ENVSCIYE | COMPLETE | 0 | 只有 16 列表头，无 KSA 库存账龄数据 |

三份报表均由 Noon 返回下载地址，下载 HTTP 200，并成功解析 CSV。报表生成和下载成功说明当前 API project 可以调用这些报表类别，但**不等于 Seller ID 已获 FBN 入仓资格**。

## 4. 诊断结论

现有证据一致指向：当前 Seller API project 在 KSA 市场没有返回可用 FBN 仓库，也没有返回 FBN 商品库存、库存流水或库存账龄记录。

尚不能仅凭这些空数据区分：
1. Seller Lab 尚未启用/签署 FBN 服务；
2. Seller ID 或项目未被分配 KSA FBN 仓库；
3. 账户/项目权限或 API 数据范围未覆盖该市场；
4. 当前账户尚未发生 FBN 入仓，因此报表为空。

因此当前不能声称“FBN 已开通”或“FBN 已部署完成”，也不能将空报表解释成 API 故障。

## 5. 下一步需在 Seller Lab / Noon Support 核实

请对当前 Seller ID 书面确认：
- KSA FBN 服务是否已启用、合同是否已签署；
- 是否已分配 KSA FBN 仓库及对应 warehouse code；
- API project 是否具备 warehouse list、FBN inventory 和 inbound shipment/ASN 读取权限；
- 首次入仓前是否必须完成特定 onboarding、仓库选择或账户审批；
- 如果已启用，请提供当前仓库代码、可接收商品类型、尺寸限制、入仓预约流程和 FBN 费率附件。

**放行条件：** Seller Lab 显示 KSA FBN 已启用且返回真实仓库代码，API 仓库列表可读到对应仓库；之后再用用户批准的 SKU 资料开展入仓准备。不得用假仓库、假库存或模拟 ASN 代替。

## 6. 未执行的操作

- 未创建或更新 Noon 商品内容。
- 未创建 Offer 或设置价格。
- 未写入库存。
- 未创建 ASN、入仓计划或发货。
- 未联系 Noon Support 或代表用户提交 Seller Lab 表单。
