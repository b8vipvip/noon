# Noon AI 运营系统架构

## 目标
在现有 Noon 跨境电商研究项目上建设独立运营工作台，部署于 Ubuntu 22.04 + 宝塔服务器，域名 https://noon.numbot.cn。ChatGPT 可通过 SentinelX 直连服务器进行受控诊断与运维；GitHub 保留源码、评审、CI 和发布记录，不承担运行时任务中转。

## 组件
- Web：中文 React + TypeScript 管理台（后续阶段）。
- API：Python 3.11 + FastAPI。
- 数据：PostgreSQL 保存业务数据、任务与审计；任务领取使用数据库行锁（`FOR UPDATE SKIP LOCKED`）和租约 fencing token。当前不依赖 Redis 作为任务队列；Redis 仅在确有缓存、限流或事件扇出需求时通过 Compose `cache` profile 可选启用。
- Worker：独立 Noon Agent，执行白名单任务；与 API 分离。
- Noon Adapter：优先官方 REST API；仅在官方 API 未覆盖的环节评估人工 Seller Lab 流程。
- 运维：Docker Compose 管理应用容器；宝塔 Nginx 负责 TLS 和反向代理。
- 远程管理：SentinelX MCP，采用最小权限、白名单工具和审计日志。

## 安全边界
1. 不把 Noon、OpenAI、GitHub、SentinelX 凭证提交到仓库、镜像或日志。
2. API 除健康检查外必须验证管理令牌；生产环境必须设置高熵随机令牌。
3. 不提供任意 Shell、SQL 或任意 URL 代理接口。
4. 商品创建、价格/库存修改、采购、删除和资金相关操作必须使用审批状态机；高风险操作要求人工确认。
5. Agent 只执行已登记的任务类型，校验参数、幂等键、权限和状态迁移。
6. 生产部署前备份宝塔站点配置；不得覆盖现有站点文件或全局 Nginx 配置。
7. 运营数据、买家个人信息、身份证件、营业执照和银行资料只存服务器受控数据目录。

## 任务状态
pending -> approved -> running -> succeeded | failed | cancelled
需要审批的任务不能由 AI 自动跳过 approved。任务执行必须幂等，并记录创建者、审批者、执行器、开始/结束时间及脱敏结果。

## 部署规划
- 域名：https://noon.numbot.cn
- 宝塔站点目录：/www/wwwroot/noon.numbot.cn（只作为静态入口/反代配置，不存数据库）
- 应用目录：/opt/noon-ops
- 持久化数据：Docker named volumes，另设定期备份。PostgreSQL 为任务队列唯一权威存储；Redis 是可选的临时缓存/事件层，不保存任务状态。
- API 仅绑定 loopback，由宝塔 Nginx 反向代理；PostgreSQL/Redis 不暴露公网。

## 分阶段
1. 基础设施与 API：健康检查、鉴权、任务 CRUD、数据库迁移、容器健康检查。
2. 中文 Web 控制台：登录、概览、任务中心、审批和审计。
3. Agent Worker：任务领取、幂等、重试、取消、执行日志。
4. Noon API：服务账号认证、类目/商品/价格/库存/报表适配。
5. 采购与 FBN：供应商、采购、入仓批次、库存对账；接口未覆盖时提供人工操作工作流。
6. AI 运营：分析、商品草稿、利润模型、审批后执行。

## 当前服务器环境
- Ubuntu 22.04.5 LTS；Python 3.11.18；Docker 29.10.0 / Compose 5.8.0
- 内存 7.6 GiB，根分区剩余约 17 GiB（部署前需复核）
- 宝塔 Nginx 已运行，域名 HTTPS 返回 HTTP/2 200
- SentinelX Agent 0.23.65 已连接
