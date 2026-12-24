# Royal Ghutrah AI Operations

项目经营研究资料见根目录 README.md 与 docs/。本目录开始建设可部署的运营工作台。

## 当前开发状态
- [x] SentinelX 服务器直连已验证
- [x] 正式域名 https://noon.numbot.cn
- [x] 第一版 FastAPI 健康检查与任务读写 API
- [x] PostgreSQL / Redis Docker Compose 基础设施定义
- [x] FastAPI 已部署为 systemd 服务（127.0.0.1:18082）
- [x] 宝塔 Nginx 已反代 /healthz 与 /api/，HTTPS 健康检查通过
- [x] 生产环境 Bearer 管理令牌鉴权已启用
- [ ] PostgreSQL / Redis 容器部署（Docker Hub 当前连接超时，暂用服务器本机 SQLite 运行 API）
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
复制 deploy/.env.example 为服务器专用 .env，生成独立高强度随机密码，切勿提交真实凭证。Compose 将 API 仅绑定到 127.0.0.1:18082；PostgreSQL/Redis 不发布公网端口。部署前备份宝塔站点配置，并单独配置 Nginx 反向代理。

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
