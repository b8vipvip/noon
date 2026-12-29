# SQLite → PostgreSQL 生产迁移与回滚手册

状态：**待维护窗口与 PostgreSQL 目标库批准；当前生产仍使用 SQLite。**

本文是操作门禁，不代表已经创建 PostgreSQL 生产库或执行切换。正式切换前必须由系统负责人确认目标库、连接凭证、备份保留位置、维护窗口和回滚负责人。

## 1. 当前生产边界

- 当前生产 SQLite：`/var/lib/noon-ops/noon_ops.db`。
- API 与 Worker 使用独立发布目录；切换数据库前必须确认两者读取同一 `DATABASE_URL`。
- 生产 SQLite 原文件不得删除、移动或覆盖。
- PostgreSQL 目标必须是本次迁移专用的空数据库/空 schema。迁移脚本会拒绝非空目标。
- 不需要 Redis：当前任务队列已有数据库状态机、领取租约、心跳、fencing token 和审计。除非后续负载测试证明数据库轮询成为瓶颈，否则不增加 Redis 运维依赖。

## 2. 迁移工具保障

`backend/scripts/migrate_sqlite_to_postgres.py`：

1. 对在线 SQLite 使用 SQLite backup API 创建独立、一致性备份；不直接从持续写入的源文件复制表。备份目录权限收紧为 0700，备份文件固定为 0600，不继承源数据库可能过宽的权限。
2. 备份执行 `PRAGMA quick_check`，并在复制前检查外键、拒绝未迁移的 SQLite view/trigger。
3. 按外键依赖顺序创建表和复制数据，使用有界批次流式处理。
4. 按主键顺序对每张表计算 SHA-256，目标复制后逐表比对行数和摘要；不匹配时事务回滚。
5. 显式恢复整数主键 sequence。
6. 目标必须为空；源 SQLite 不会被修改。
7. 生产目标写入必须同时提供 `--confirm-target-write` 和可审计的 `--change-reference`。
8. PostgreSQL 预检会记录数据库名、角色、当前 schema、服务端版本、编码、时区、事务隔离级别、只读状态及当前 schema 的 CREATE 权限；只接受 UTF8，拒绝只读会话或缺少 schema CREATE 权限的迁移角色，并扫描所有非系统 schema，拒绝任何已有表、视图、物化视图、序列或外部表，避免默认 schema 之外的对象被漏检。记录不包含连接串或密码。
9. `--report-file` 会创建权限为 0600 的 JSON manifest，记录备份路径、字节数、备份 SHA-256、UTC 时间、逐表行数/摘要/验证结果；文件采用 create-only，禁止覆盖已有报告。
10. `--dry-run` 只做备份、完整性检查、外键/对象检查、目标空库预检和源摘要计算，不向 PostgreSQL 写入。

## 3. 维护窗口前预检（不切流量）

在具备目标 PostgreSQL 连接后执行。连接串只通过受保护的环境变量/密钥文件注入，不写入命令历史、日志、Issue 或 manifest。

```bash
export SOURCE_DATABASE_URL='sqlite:////var/lib/noon-ops/noon_ops.db'
export TARGET_DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:5432/<empty_database>'
export MIGRATION_BACKUP_DIR='/var/lib/noon-ops/postgres-migration-backups'
export MIGRATION_REPORT='/var/lib/noon-ops/postgres-migration-preflight.json'

cd /opt/noon-ops-release-20261228
.venv/bin/python backend/scripts/migrate_sqlite_to_postgres.py \
  --source "$SOURCE_DATABASE_URL" \
  --target "$TARGET_DATABASE_URL" \
  --backup-dir "$MIGRATION_BACKUP_DIR" \
  --batch-size 500 \
  --dry-run \
  --report-file "$MIGRATION_REPORT"
```

必须检查：

- 命令成功退出，manifest 的 `result` 为 `preflight_ok_no_target_writes`。
- 所有源表都有主键，外键检查无违规，未发现未迁移的 view/trigger。
- 目标确实是专用空库；不得把已有业务表的数据库当作目标。
- 备份文件、manifest 均存在，权限正确，SHA-256 可复算。
- PostgreSQL 版本、时区、连接池、磁盘空间、自动备份/PITR、TLS 和网络 ACL 已确认。
- Hosted PostgreSQL 的 CI 事务并发测试为绿色；不能用 SQLite 并发测试替代 PostgreSQL 验证。

## 4. 正式切换（必须批准维护窗口）

**开始前先停止外部写入入口**，再停止 API 与 Worker，避免 SQLite 在最终备份后继续变化。

1. 宣布维护窗口，暂停管理端写操作及 Worker。
2. `systemctl stop noon-ops-worker noon-ops-api`。
3. 再次确认 SQLite 备份与 `PRAGMA quick_check`，保留独立最终备份。
4. 确认 PostgreSQL 目标为空，且目标凭证只对迁移主机开放。
5. 使用新的、唯一的 report 路径执行正式迁移：

```bash
.venv/bin/python backend/scripts/migrate_sqlite_to_postgres.py \
  --source "$SOURCE_DATABASE_URL" \
  --target "$TARGET_DATABASE_URL" \
  --backup-dir "$MIGRATION_BACKUP_DIR" \
  --batch-size 500 \
  --confirm-target-write \
  --change-reference 'CHG-<approved-change-id>' \
  --report-file '/var/lib/noon-ops/postgres-migration-final.json'
```

6. 检查 manifest 中每张表的 `source_rows == target_rows`、`source_sha256 == target_sha256` 且 `verified == true`。
7. 用只读连接核验表、外键、索引、sequence；插入/删除测试仅在专用临时 schema 执行，不能污染生产业务表。
8. 仅在全部校验通过后，更新 API 与 Worker 的受保护 EnvironmentFile，使两者指向同一 PostgreSQL URL；不要把密码写入 systemd drop-in。
9. 启动 API，检查健康状态、鉴权、只读业务 API；再启动 Worker，检查领取轮询、心跳与任务状态。
10. 解除维护窗口。保留 SQLite 文件、最终备份、manifest 和变更记录，至少跨过约定回滚观察期。

## 5. 回滚原则

- 若切流前迁移失败：目标事务应回滚；修复原因后可对新的空目标重试。SQLite 原库仍是权威数据源。
- 若切流后、恢复业务写入前发现问题：停止 API/Worker，将受保护的 `DATABASE_URL` 恢复到原 SQLite URL，启动并验收。
- **一旦 PostgreSQL 已接收新的业务写入，不能简单切回旧 SQLite**，否则会丢失切换后的新数据。此时必须先停写并做反向同步/人工核对，或从 PostgreSQL 恢复；禁止直接回切造成静默数据丢失。
- 回滚时不删除 PostgreSQL 目标、SQLite 原库、任何备份或审计 manifest。

## 6. 通过标准

- [ ] 维护窗口、目标库和变更单获批。
- [ ] 预检 manifest 为 `preflight_ok_no_target_writes`。
- [ ] 最终备份 quick_check 为 `ok`，备份 SHA-256 已记录。
- [ ] 所有表行数与 SHA-256 完全一致。
- [ ] PostgreSQL 外键、索引、sequence 和应用读写测试通过。
- [ ] API/Worker 共用 PostgreSQL，健康检查与任务生命周期测试通过。
- [ ] SQLite 原文件和回滚材料保留，回滚责任人明确。

在上述标准全部满足前，生产继续使用 SQLite；不得为了完成迁移清单而提前切换。
