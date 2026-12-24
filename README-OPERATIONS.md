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
- [ ] 中文 React 控制台
- [ ] Agent Worker 与审批状态机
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
