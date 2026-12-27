# 第二阶段 · PostgreSQL 定时备份与恢复演练

适用于 [单站点部署](pilot-deploy.md) 和 [三账号工单部署](pilot-integration.md)。备份在现有 `db` 容器内用 `pilot_admin` 执行 `pg_dump -Fc`，保留对象所有者和授权。数据库保持在线，任务不会启动服务、执行迁移或停写。

**恢复范围限于 pilot 数据库的一致性快照。** 数据库集群角色口令、站点配置、Caddy CA、采集器本地队列及镜像需另外保护。需要整站回退时仍按一期手册停写并备份配套组件。单次数据库备份不能提供任意时间点恢复。

## 安装前核对

以下 Bash 命令在 Linux 的受控管理员终端执行。假定发布目录是 `/opt/data_dog`，使用系统级 Docker Engine、本地套接字、系统级 Compose 插件和 Python 3.10+。工具只用标准库。运行目录、脚本、服务和 Compose 文件应由管理员控制，普通账号不可写。备份服务以 root 运行，具备本机 Docker 管理权限。

- 项目名必须与已启动的站点相同，默认 `data-dog-pilot`。单账号选 `standard`，三账号选 `orders`。后者按顺序加载 `compose.pilot.yaml` 和 `deploy/pilot/orders.compose.yaml`。启用 MQTT 不影响数据库备份命令。
- 使用独立、已挂载且有足够空间的本地备份目录，支持文件锁、目录同步和同目录原子重命名。目录权限 0700，配置和备份文件权限 0600，归运行用户所有。不要给已有业务目录直接改权限。归档包含敏感数据，另做加密离机副本，分开保管清单摘要。
- 准备原部署使用的完整 Compose 配置。默认路径 `/etc/data-dog/pilot.conf`，可修改。定时服务启用了 `ProtectHome`，配置应放在用户主目录之外。通过受控方式放置，不要把密码写进定时器、命令行或仓库。工具不加载调用者的 Docker 远端地址或站点环境变量。

```bash
set -eu
umask 077
cd /opt/data_dog
B=deploy/pilot/backup
test -d /etc/data-dog || install -d -m 0700 /etc/data-dog
test -d /var/backups/data-dog-pilot || install -d -m 0700 /var/backups/data-dog-pilot
test -e /etc/data-dog/backup.conf || install -m 0600 "$B/backup.conf.example" /etc/data-dog/backup.conf
```

编辑 `/etc/data-dog/backup.conf`，只填以下运行参数。实际密钥仍保存在 `SITE_CONFIG` 指向的原配置中。

| 参数 | 默认值 | 用途 |
| --- | --- | --- |
| `SITE_CONFIG` | `/etc/data-dog/pilot.conf` | 原 Compose 配置的绝对路径 |
| `SITE_PROJECT` | `data-dog-pilot` | 已运行的项目名 |
| `SITE_MODE` | `standard` | 三账号改为 `orders` |
| `KEEP_BACKUPS` | `0` | 0 保留全部，按站点政策显式设置正整数才会轮换，例如 14 |

## 先手动备份，再启用定时器

以下示例使用单账号。三账号将 `--mode standard` 换成 `--mode orders`。手动命令的参数须与定时服务配置一致。手动调用不会读取 `backup.conf`。

```bash
TOOL=/opt/data_dog/deploy/pilot/backup/pilot_backup.py
python3 -I -B "$TOOL" create --project data-dog-pilot --mode standard \
  --env-file /etc/data-dog/pilot.conf --directory /var/backups/data-dog-pilot --keep 0
```

成功后记录输出中的 `published` 目录名和 `manifest_sha256`，将摘要保存到受控的独立记录中。备份目录名含 UTC 微秒时间和随机后缀。目录内有二进制归档 `pilot.dump`、目录清单 `toc.list`、含大小和 SHA-256 的 `manifest.json`，以及记录清单摘要的 `COMPLETE`。文件名和目录名参与校验，复制时保持名称、权限和目录结构，额外说明文件放在备份目录外。

安装前核对已有同名服务，按变更流程留存原配置。该服务只执行备份，不自动运行恢复。修改发布目录或备份路径时同步调整服务中的 `WorkingDirectory`、`ExecStart`、`ReadWritePaths` 和 `RequiresMountsFor`。

```bash
cd /opt/data_dog/deploy/pilot/backup
install -m 0644 data-dog-pilot-backup.service data-dog-pilot-backup.timer /etc/systemd/system/
systemd-analyze verify /etc/systemd/system/data-dog-pilot-backup.{service,timer}
systemctl daemon-reload
systemctl start data-dog-pilot-backup.service
journalctl -u data-dog-pilot-backup.service -n 20 --no-pager
systemctl enable --now data-dog-pilot-backup.timer
systemctl list-timers data-dog-pilot-backup.timer
```

服务按主机本地时间每天 02:15 触发，增加最多 10 分钟随机延迟，关机错过后由 `Persistent=true` 补跑一次。启用时也可能立即补跑。调整频率请修改 timer 后重新加载并重启 timer。暂停后续任务可运行 `systemctl disable --now data-dog-pilot-backup.timer`，已经运行的备份应等其完成。

## 离线校验和隔离恢复

在隔离演练机准备同版本发布文件、可信的本地 `postgres:16-alpine` 镜像和备份副本。确保 Docker 可读取 `deploy/pilot/01-roles.sql` 和 `deploy/pilot/backup/restore-drill.sh`，容器里的 postgres 用户对这两个只读文件有读权限。预留数据库展开、索引和 WAL 空间。只校验文件时无需 Docker、站点配置或数据库。

```bash
TOOL=/opt/data_dog/deploy/pilot/backup/pilot_backup.py
read -r -p '备份目录绝对路径 > ' SNAPSHOT
read -r -p '从独立记录取得的 manifest_sha256 > ' DIGEST
python3 -I -B "$TOOL" verify "$SNAPSHOT" --expect-sha256 "$DIGEST"
python3 -I -B "$TOOL" drill "$SNAPSHOT" --expect-sha256 "$DIGEST"
```

1. `verify` 只读检查目录格式、权限、文件类型、完整标记及两个文件的大小和摘要。省略 `--expect-sha256` 只能发现内部不一致。若归档和清单一起被替换，需独立记录才能发现。
2. `drill` 强制要求独立摘要并再次校验。只接受备份目录及摘要，没有目标库、连接串或覆盖选项。它把已校验的文件流送到无网络、无端口的新容器，使用新匿名卷和私有 Unix 套接字，禁止拉镜像。只读挂载两个脚本，生产数据卷和配置均不挂载。
3. 演练脚本在新集群内建立空库和三个角色，沿用一期初始化 SQL，再将新库改名为 `pilot_drill`。通过 `pg_restore --single-transaction --exit-on-error` 恢复，核对 Alembic 版本记录、核心表归属、行级安全、业务角色权限和实际只读查询。失败时返回非零。
4. 成功输出 `restored_devices` 和 `restored_orders`。按备份时间核对源站统计，记录备份编号、摘要、耗时、两项计数和结果。退出后 Docker 自动移除演练容器和匿名卷。若主机或 Docker 异常中断，检查是否残留演练资源，不要对生产项目执行清卷命令。

建议每月及升级前演练。正式灾备切换需在独立新站点完成配置、队列、权限及业务抽查并人工确认。本工具没有把备份导回原库的入口。

## 失败与保留边界

- 同一目标目录使用内核排他锁。并发调用立即失败，常驻的 `.pilot-pg.lock` 文件无需删除。任务在 `.partial-*` 中写入并同步，要求 `pg_dump` 和 `pg_restore --list` 成功，核对归档头、版本表、设备表和工单表的所有者后，才原子发布。目录清单检查不能证明所有数据页都能恢复。
- 发布成功后才轮换。仅处理本工具生成且完整校验通过、同项目同模式、时间排序早于本次的备份。按份数保留，当前快照计入份数。不同模式、损坏、不完整、带额外文件、链接或其他来源的目录不计数也不删除。轮换会读历史归档校验摘要，需预留 I/O 时间。显式启用前先验证离机副本。默认全保留时尤其要监测磁盘余量。
- 发布前失败不会触发轮换。若日志已显示 `published` 后轮换才报错，新备份仍在，部分旧备份可能已轮换。异常中断可能留下 `.partial-*` 或 `.retiring-*`，工具不会自动清理，需人工核对。单个 Docker 命令超时 2 小时，服务总时限 5 小时，大站点依实测调整。
- 非零退出需排查。先检查空间、目录和配置权限、项目名、部署模式、数据库就绪及本地镜像。为避免泄漏凭据，工具不打印原始 Docker 和数据库错误。按现场监控策略对失败或超过预期间隔未产生成功快照告警。定时器不会自行发送通知。
