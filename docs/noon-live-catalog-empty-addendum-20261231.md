# Noon KSA 商品目录只读核验补充（2026-12-31）

> 本文补充主文档 `docs/noon-live-fbn-account-diagnostics-20261231.md`。只读生成官方目录报表并下载；没有提交或修改商品。

## 实测结果

| 报表类别 | Export code | 请求参数 | 状态 | CSV 数据行数 |
|---|---|---|---|---:|
| `noon_catalog_globalcatalogexport` | EXP4BYLSS7QH | country=SA, noon_status=ACTIVE | COMPLETE | 0 |
| `noon_catalog_catalogexport` | EXP4X4S3URIR | country=SA, noon_status=ALL | COMPLETE | 0 |

两份报表下载均 HTTP 200，CSV 成功解析：
- Active Global Catalog：20 列，仅表头。
- Catalog Export：29 列，仅表头。

## 结论边界

当前 API project 的 KSA active 商品目录和 ALL 状态目录均未返回商品记录。因此本项目本地数据库中的两条候选 SKU 仍是内部 draft，不是 Noon 已创建/审核/上架的商品。

与三份 FBN 报表（库存明细、流水汇总、账龄均为 0 行）结合，当前证据支持：
- KSA API 目录没有返回任何商品记录；
- KSA FBN 仓库列表没有返回任何仓库；
- KSA FBN 库存/流水/账龄没有返回任何记录。

这仍不能区分账户未开通、Seller ID/Project 权限未分配、尚未发生商品/库存活动等原因。必须取得 Noon 对当前 Seller ID 的书面确认，不能据此自行推断账户无资格。

## 未执行

没有调用商品创建/更新、Offer、价格、库存、ASN 或发货写接口。
