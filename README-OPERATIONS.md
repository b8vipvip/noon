# Royal Ghutrah AI Operations

项目经营研究资料见根目录 README.md 与 docs/。本目录开始建设可部署的运营工作台。

## 当前开发状态
- [x] SentinelX 服务器直连已验证
- [x] 正式域名 https://noon.numbot.cn
- [x] 第一版 FastAPI 健康检查与任务读写 API
- [x] PostgreSQL Docker Compose 基础设施定义；Redis 作为可选 `cache` profile
- [x] FastAPI 已部署为 systemd 服务（127.0.0.1:18082）
- [x] 宝塔 Nginx 已反代 /healthz 与 /api/，HTTPS 健康检查通过
- [x] 生产环境 Bearer 管理令牌鉴权已启用
- [ ] PostgreSQL 容器部署（Docker Hub 当前连接超时，暂用服务器本机 SQLite 运行 API）；Redis 当前无需部署，后续有缓存/限流/事件扇出负载再启用
- [x] 中文 Web 控制台基础版（会话内令牌登录、任务创建/列表）已部署
- [ ] React 组件化控制台与完整权限管理
- [x] 任务审批/取消状态迁移、操作审计日志和幂等创建 API
- [x] 后端 pytest CI 工作流
- [x] Worker 独立凭证、审批后领取、租约超时回收、完成/失败回执协议
- [ ] 常驻 Worker 进程及任务类型白名单执行器
- [x] Noon Service Account JWT 认证与 Content API 类目/属性读取适配器
- [x] Noon Content API 新商品提交与审核状态查询适配器（仅商品目录；不写价格/库存/ASN）
- [ ] FBN 采购和入仓工作流

## 本地开发
python -m venv .venv
. .venv/bin/activate
pip install -r backend/requirements.txt
ENVIRONMENT=development uvicorn app.main:app --app-dir backend --reload

健康检查 GET /healthz。任务 API /api/v1/tasks，需要 Authorization: Bearer <ADMIN_TOKEN>。生产环境必须配置管理令牌。

## 生产部署
复制 deploy/.env.example 为服务器专用 .env，生成独立高强度随机密码，切勿提交真实凭证。Compose 将 API 仅绑定到 127.0.0.1:18082；PostgreSQL 不发布公网端口。Redis 默认不启动，确有独立缓存需求时使用 `docker compose --profile cache up -d redis`，且不发布公网端口。部署前备份宝塔站点配置，并单独配置 Nginx 反向代理。

## 已部署实例（2026-12-24）

- 地址：https://noon.numbot.cn
- API：systemd 服务 noon-ops-api，监听 127.0.0.1:18082。
- 持久化：当前过渡阶段使用 SQLite，数据文件位于服务器 /var/lib/noon-ops/noon_ops.db。
- Nginx：宝塔站点已增加 /healthz 和 /api/ 反向代理；原站点文件先备份后仅替换首页入口。
- 鉴权：生产环境 Bearer ADMIN_TOKEN；未授权 API 请求实测返回 HTTP 401。
- 健康检查：HTTPS /healthz 返回 status=ok。
- 前端：静态中文任务工作台，令牌仅保存在浏览器 sessionStorage。
- Docker Compose：配置已提交，但首次拉取 Docker Hub 镜像因服务器连接 registry-1.docker.io 超时而未能启动 PostgreSQL/Redis；API 暂以主机 Python venv + SQLite 运行，不能将 PostgreSQL/Redis 标记为已部署。
- 真实管理员令牌不记录在此文档、不提交 GitHub，也不要粘贴到聊天中。后续通过安全的一次性凭证入口交付/轮换。


Worker 协议详见 [backend/WORKER-PROTOCOL.md](backend/WORKER-PROTOCOL.md)。本版本只提供受控任务状态协议，不执行 shell 或 Noon 店铺写操作。

## Noon API 认证首期（2026-12-24）
- [x] 中文控制台增加 Service Account JSON 凭证安全录入界面
- [x] 后端校验 key_id / project_code / RSA private_key
- [x] 凭证 Fernet 加密落盘，私钥不回显，状态接口只返回脱敏信息
- [x] RS256 JWT 登录适配器及 User-Agent
- [x] /identity/v1/whoami 连接验证
- [x] Warehouse Platform ListWarehouses 只读接口（最多 10 页）
- [x] 管理员已上传真实 Noon Service Account JSON 凭证并完成真实认证
- [x] Content API 实际类目读取：6815 个类目；Shemagh 类目 51 个属性，必填 product_title、department
- [x] 接入 Content API 商品创建与 GetContent 审核状态查询；实际提交前仍须补齐真实货品资料和自有图片
- [x] 商品目录提交单独开放并写入脱敏审计；价格、库存、订单、ASN 写操作仍关闭

凭证录入入口：https://noon.numbot.cn/ 。登录后在“Noon Service Account 安全连接”区域上传 Noon Partners 下载的 JSON 文件。不要上传截图、不要粘贴私钥到聊天。


本批次部署验收补充：28 项后端测试全部通过；noon-ops-api 重启后保持 active；`/healthz` 返回 ok；未带管理员令牌访问凭证接口返回 401。生产前端已同步到站点根目录。真实 Noon 凭证尚未上传，因此 Noon 登录与仓库数据仍待管理员完成录入后实测。


## 2026-12-24 FBN API 批次
- [x] 修正履约模型边界：FBN 不使用 FBPI 自有仓库列表/库存同步作为入仓流程。
- [x] 新增 Partner SKU Offer 只读查询 `/api/v1/noon/offers/get`。
- [x] 沙特/阿联酋价格只读查询 `/api/v1/noon/pricing/get` 接入运营控制台。
- [x] 凭证更新写入脱敏审计事件，不记录 key_id 或私钥。
- [x] FBN ASN 流程说明：Seller Lab 创建、封存、预约、打印、交仓、GRN 对账；应用不伪造尚未公开的 FBN ASN API。
- [ ] 等待管理员录入真实 Noon JSON 凭证后完成真实 API 联调。
- [ ] 获取 Partner SKU 清单后，验证 KSA/AE 商品 Offer、价格和上架状态。


FBN 商品资料批次补充：Product 新增 PBarcode、长/宽/高（cm）、重量（kg）字段；生产 SQLite 已完成无损增量迁移；新增尺寸资料更新接口及前端资料完整度列表；37 项测试全部通过。此处维护的是本地入仓准备资料，不会修改 Noon 商品目录或库存。

FBN ASN 预检批次：新增 `/api/v1/fbn/asn-readiness` 与控制台预检界面，检查本地 PBarcode、尺寸/重量、计划数量和本地库存；明确不调用 Noon ASN 写接口。全量回归提升至 39 项通过。


真实 Noon Service Account 联调验收（2026-12-24）：服务器加密凭证实际解密成功，Project Code `PRJ688067`，JWT RS256 登录成功，Noon `/identity/v1/whoami` 返回成功；凭证标识仅记录脱敏值 `noon…7f46`。此项从待办移除。下一阶段真实商品 Offer/价格查询需先有 Noon Seller Lab 中实际创建/关联的 Partner SKU；当前本地 products 表为空，不以目录商品 ID 猜测 Partner SKU。


## 2026-12-24 Noon Content API 商品创建与图片上传
- [x] 真实 Noon API 读取 6815 个目录类目及 Shemagh 类目 51 个属性。
- [x] 控制台新增 Shemagh 商品目录创建表单：Partner SKU、品牌、英文/阿拉伯语标题、经核实属性、Noon 官方类目。
- [x] 新增供应商自有图片安全上传：JPEG/PNG/WebP，最大 8 MB，校验文件签名、随机文件名、审计记录。
- [x] 图片只通过 /product-images/ Nginx alias 公布；服务凭证与数据库目录仍不对公网开放。
- [x] 商品 Partner SKU 重复提交防护，避免把新建流程误用成已有 listing 更新。
- [x] API 与图片公网读取在生产域名完成实测；48 项后端测试通过。
- [ ] 等待提供实际商品图片、品牌/无品牌值和准确规格后，提交第一条真实 Noon 商品目录记录。
- [ ] 商品创建成功后查询 GetContent，跟踪图片审核、完整度与 QC；再单独准备 KSA 价格/Offer，不自动写价格或库存。


## 2026-12-24 首条沙特测试商品已提交
- [x] 真实 Noon Content API 已创建测试商品；Project PRJ688067。
- Partner SKU：`NB-TEST-SHEMAGH-RW-20261224-1740-01`；Noon sku_parent：`Z3F35966266AE098301BEZ`。
- [x] 原创 AI 生成红白 Shemagh 主图上传至受控图片目录；公网 HTTPS GET/HEAD 可访问，Noon 已返回 CDN 图片 URL。
- [x] 英文/阿拉伯语标题、Generic 品牌、Shemagh 官方类目、Men 部门、图示红白多色已提交；没有虚构材质、尺寸、重量、价格或库存。
- [x] UpsertProduct 返回 `status_id=0` / `status_code=OK`。
- [ ] GetContent 当前显示图片 `REVIEW_STATUS_PENDING`、`VISIBILITY_STATUS_VISIBLE`；EN/AR 均为 `OVERALL_STATUS_INACTIVE`，内容完整度暂未返回百分比。继续等待图片审核并检查状态。
- [ ] 尚未设置沙特价格、库存、PBarcode，也未创建 FBN ASN；商品目前不是可售状态。
- [x] 修复 GetContent 适配器：该接口按官方文档使用已认证会话，不应附加 `X-Project`；补充回归测试。后端 49 项测试通过，noon-ops-api 重启后健康检查正常。


## 2026-12-24 经营分析与 FBN 入仓计划批次
- [x] 新增 ProfitScenario 持久化模型及 SAR/AED 单件利润测算 API。
- [x] 利润模型包含含税售价、净收入、销项 VAT、平台佣金、采购、国际运输、关税、FBN 出库、仓储、广告、退货准备金、其他成本、贡献利润、利润率和盈亏平衡售价。
- [x] 新增利润方案保存、列表和脱敏审计。
- [x] 新增 FBN 本地入仓计划及多 SKU 明细、KSA/UAE 区分、状态机、真实 Seller Lab ASN 编号登记、交仓/Receiving/GRN 状态跟踪。
- [x] 新增运营 Dashboard 汇总 API。
- [x] 前端新增利润测算中心和 FBN 入仓计划工作台。
- [x] 新增 6 项回归测试；后端总计 55 项通过。
- [ ] FBN 计划仍需通过 Seller Lab 创建真实 ASN；此系统不伪造 Noon 未公开的 FBN ASN API。
- [ ] 下一批：订单只读同步与对账、库存调整审批、采购多明细/收货批次、成本汇率、角色权限和 AI 运营任务编排。


CSV reconciliation batch: four authenticated, read-only exports added for local SKU master, purchase order lines, FBN inbound plans and profitability scenarios. The console now downloads these reports as Excel-compatible UTF-8 CSV. No live Noon order data is implied.


Noon Reports API integration:
- [x] Read the connected account's live export category list.
- [x] Create official Noon export jobs only with explicit confirmation.
- [x] Persist export codes and statuses; refresh status and surface the official download URL.
- [x] Keep report categories account-driven; never assume that a FBN sales/orders export exists before Noon returns that category.
- [x] Backend regression suite: 62 passed.


Live FBN order export acceptance: the connected Noon account accepted a one-day `noon_noonoms_ordersexport` request and returned `COMPLETE` plus a download URL. The export job is recorded locally; the report contents were not downloaded to avoid handling buyer personal data. Important: category `params.fields` is a schema; CreateExport `params` must contain the field values directly (flat object), not nested under `fields`.


## PostgreSQL 迁移安全门（2026-12-26）
- SQLite -> PostgreSQL 迁移工具先生成带微秒唯一文件名的在线备份，并执行 SQLite `PRAGMA quick_check`；备份失败或完整性检查失败时中止，不继续读取/迁移。
- 目标库预检同时检查表、普通视图和支持的物化视图；目标非空即拒绝执行，不覆盖未知数据。
- 目标端建表、批量复制、主键序列校准及逐表行数/SHA-256 校验在同一个事务内完成。任何写入或校验失败都会回滚目标端 DDL 与数据，保留可重试的空目标。
- `--dry-run` 只生成备份和源端逐表行数/校验和报告，不写目标库。生产切换仍需单独执行维护窗口、双人核验、应用 DATABASE_URL 切换和回滚演练；代码合并不等于生产迁移已执行。
- 非 dry-run 的目标库写入必须同时提供 `--confirm-target-write` 与 `--change-reference`（最多 200 个可打印字符），否则在创建备份和连接目标库之前拒绝执行；变更引用写入 JSON 报告。先 dry-run、审核报告，再在批准的维护窗口使用真实变更单号执行。

## PostgreSQL 数据库队列（2026-12-26）
- 当前任务队列直接使用数据库任务表，不引入 Redis 作为第二套状态源。
- PostgreSQL Worker 领取候选任务时使用 SELECT ... FOR UPDATE SKIP LOCKED，不同 Worker 可并行领取不同任务；任务状态仍由条件 SQL 更新和 claim_token fencing 保护。
- 新增 (status, claimed_at) 复合索引，支持待领取任务与过期租约筛选；启动时对已有数据库执行 CREATE INDEX IF NOT EXISTS 增量迁移。
- SQLite 仅作为当前单节点过渡存储，SQLite 不提供该行级锁语义；生产多 Worker 并发保证需先完成 PostgreSQL 迁移。当前不部署 Redis，后续只有出现明确的吞吐、延迟或跨服务事件需求时再评估引入。
FBN snapshot ingestion now supports safe exact retries: the same reference, normalized UTC timestamp, metadata and SKU quantities returns the existing immutable snapshot (HTTP 200); changed content under the same reference returns HTTP 409. Concurrent duplicate submissions are resolved against the committed unique-reference winner. This prevents interrupted imports from creating duplicates or silently overwriting a prior warehouse snapshot.
## PostgreSQL migration CI acceptance
- Backend CI now starts an isolated PostgreSQL 16 service and runs the migration integration tests against a unique temporary schema per test.
- The integration suite exercises the complete SQLite backup/reflect/copy/verify path, confirms source preservation and PostgreSQL sequence continuation, and verifies that checksum mismatch rolls back PostgreSQL table creation and data.
Purchase order receiving now supports multi-SKU receipt batches in the operations console. The operator enters actual received quantities for each open line, confirms the complete batch, and supplies a batch reference used as the idempotency key. Reuse the same reference and quantities after an ambiguous network failure; use a new reference only for a genuinely new delivery. Backend regression tests cover multi-line partial receipt, replay safety, and all-or-nothing rollback when any SKU quantity is invalid.
FBN GRN reconciliation now stores the original submitted payload separately from mutable reconciliation totals. An exact retry (SKU line order independent) returns the existing reconciliation; a changed payload conflicts. This remains safe after later resolution of unidentified quantities, because the original submission evidence is not rewritten.
FBN warehouse snapshot CSV export is available from the Operations Reports section. It includes per-market previous-snapshot references, current stock/reserved/damaged/inbound quantities, and explicit SKU comparison statuses. A SKU omitted from a Seller Lab export is never silently converted to zero; the export leaves quantity and delta blank and marks it `not_listed_in_current_snapshot` for manual reconciliation.
FBN rejected-goods returns are recorded as immutable whole batches. Use one stable return reference for all SKUs physically returned on the same return event. If a request times out, retry the complete original SKU/quantity set with the same reference; do not retry only one line. Reusing the reference with a changed or partial set is rejected. A new physical return event requires a new reference. Only physically received returned goods are added back to local inventory.
Rejected-return audit is available per FBN inbound plan and as a CSV report. Use the report to reconcile physical return references, markets, SKUs and quantities against Seller Lab/warehouse evidence. Each CSV row represents one SKU within the original immutable return batch; it is an audit view only and does not post stock movements.

Purchase-order landed costs can be recorded after goods are physically received. Create one allocation batch per freight/customs/handling invoice or receipt reference. Select value, quantity or weight basis; weight requires per-line unit weight. The system prevents allocating costs to unreceived units or costing the same received units twice. Keep the supplier purchase currency consistent with the underlying purchase order. These records support landed-cost and profit analysis only; they do not post inventory or update Noon.