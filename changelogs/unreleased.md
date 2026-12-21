# Unreleased

### Chat usage statistics / 聊天用量统计

- 升级到 v4.32 前，请先备份，再停止所有使用同一 SQLite 数据库的旧实例。自定义部署请先停止旧版本，再启动新版本；仓库的 Kubernetes 配置已采用 `Recreate`。启动和恢复旧备份时会将历史轮次迁移到 `chat_request_stats`，核对记录数及各项 Token 总量后删除旧表。若需降级并查看历史用量，请恢复升级前的备份。
- Before upgrading to v4.32, take a backup and stop all older instances using the same SQLite database. Start only the new version against that database. The bundled Kubernetes deployment already uses `Recreate`. Startup and backup restore move historical turns into `chat_request_stats` and drop the old table after verifying row counts and token subtotals. To view historical usage after downgrading, restore a backup taken before upgrading.
