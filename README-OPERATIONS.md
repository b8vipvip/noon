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
- [x] Worker API 协议已部署（0.3.0），独立凭证未配置时返回 503，保持 fail-closed
- [x] 常驻 Worker 进程、systemd 单元、租约心跳和优雅退出
- [x] 任务类型白名单及本地确定性处理器（商品草稿/利润估算/库存检查/证据摘要）
- [x] 任务日志脱敏、限长和游标分页读取
- [ ] 真实 Noon API 只读适配器
- [ ] Noon 官方 API 适配器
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

## Worker API 部署验证（2026-12-24）

- API 版本 0.3.0 已部署，启动时对 SQLite 进行幂等字段、Worker 租约字段的增量迁移。
- Worker 使用独立 WORKER_TOKEN，凭证与管理员令牌分离，均仅存服务器权限受控文件。
- Worker 任务领取仅限 approved 状态；支持租约超时回收、attempt_count、完成/失败回执及 Worker 身份审计。
- 服务器完整 pytest：17 passed。Worker systemd 服务已运行，使用本机回环 API。


Worker 执行器见 [backend/worker/README.md](backend/worker/README.md)。任务处理器只执行本地确定性计算/草稿整理，不访问 Noon 店铺、不执行任意命令，也不自动发布商品。

任务执行日志接口支持 worker 身份校验、Bearer/Token/Password/Secret/API Key 脱敏、500 字符上限及 before_id 游标分页。前端任务列表提供日志展开入口。

## 数据库迁移工具（2026-12-24）

- 新增 `backend/scripts/migrate_sqlite_to_postgres.py`：先在线备份 SQLite，拒绝非空 PostgreSQL 目标库，支持 dry-run、批量写入、表级行数与 SHA-256 校验、主键序列恢复。
- 工具不会删除或修改 SQLite 源库，也不会切换线上 `DATABASE_URL`。必须在维护窗口停止写入并执行最终迁移；当前生产继续使用 SQLite。
- 服务端完整测试：22 passed。尚未执行生产 PostgreSQL 迁移，避免在数据库容器未部署和无回滚验证的情况下切换。


## 供应链基础 API（2026-12-24）

- 新增供应商、SKU 商品、采购单和库存流水数据模型及管理员 API。
- 采购单必须人工审批后才允许收货；支持部分收货，数据库条件更新防止并发超收。
- 每次收货必须提供 Idempotency-Key，库存通过不可变流水累计，不直接覆盖库存数字。
- 服务器完整测试：26 passed。当前功能仅是内部供应链登记，不会自动付款、下单或操作 Noon/FBN。


## 供应链控制台（0.5.0，待部署）

- 前端新增供应商登记、SKU 商品登记、采购草稿创建、采购审批、分批收货登记和库存概览。
- 采购 API 及账本已在 PR #12 合并；本 PR 补充运营控制台入口和版本号。
- 线上部署将在本 PR CI 通过并合并后进行，届时执行健康检查及后台接口冒烟测试。
