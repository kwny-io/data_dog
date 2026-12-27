# data_dog 单站点试点部署

需要区分派单、维修和复检人员时，请在安装前阅读[三账号工单配置](pilot-integration.md#三账号工单配置)，按其中的双文件命令执行部署、备份及升级。

使用项目根目录的 `compose.pilot.yaml`。这套配置独立于开发用 Compose 和桌面启动台。适用于一台 Linux 主机、一个租户、一个操作员的内网试点。没有自动高可用、统一身份管理或自动备份。下文命令使用 Bash，在项目根目录执行。

| 组件 | 访问和数据边界 |
| --- | --- |
| Caddy | 默认只在 `127.0.0.1:443` 接受 HTTPS。整站 Basic 登录。内部 CA 和配置保存在 `caddy_data`、`caddy_config`。 |
| Web | 生产版 Next.js standalone 镜像。浏览器访问同源 `/api/dd/*`，Next 再次核对 Basic，使用服务端租户和密钥转发给 `http://api:8000`。 |
| API | 只配置 `DD_TENANT_KEYS`，不设全局密钥。内部网络上运行，不发布 8000 端口。关闭仿真、内置流消费、自动迁移和自动分区 DDL。未接入模型或外部通知。 |
| PostgreSQL 16 | 数据在 `pgdata`。仅存储网络可访问。初始化账号 `pilot_admin`、结构所有者 `pilot_migrator` 和业务账号 `pilot_app` 分离。 |
| 可选 MQTT | 单个被动采集器，连接外部 TLS Broker。持久队列在 `spool`，默认 512 MiB。默认不运行，也不启动任何 Broker。 |

## 1. 配置站点

准备 Docker Engine、带 BuildKit 和 `additional_contexts` 支持的 Docker Compose v2.17+、可用的 443 端口。首次构建需访问基础镜像和 Python、npm 依赖源，隔离网请提前在受控构建机生成并导入匹配版本的镜像。使用干净的发布目录，特别是 `web/` 下不要放本地密钥或环境文件。

```bash
umask 077
mkdir -p "$HOME/.config/data-dog"
PILOT_FILE="$HOME/.config/data-dog/pilot.conf"
# 只在第一次创建。已有配置时保留它。
test -e "$PILOT_FILE" || install -m 600 deploy/pilot.env.example "$PILOT_FILE"
PROJECT=data-dog-pilot
dc() { docker compose --project-name "$PROJECT" --env-file "$PILOT_FILE" -f compose.pilot.yaml "$@"; }
```

用本机编辑器填写 `$PILOT_FILE`，保持文件权限 0600。新终端需要重新定义上面的变量和 `dc`。清理外部环境中同名的 `PILOT_*` 和 `COMPOSE_PROFILES` 覆盖值。不要把配置文件放进仓库或发到工单，Docker 管理员可读取容器环境。检查语法用 `config --quiet`，完整渲染会输出密钥。

1. `PILOT_VERSION` 每个发行版使用唯一标签，建议用源码提交号。项目名固定，它决定数据卷名称。租户名 `PILOT_TENANT` 使用字母、数字、短横线或下划线，投产后保持不变。
2. 仅本机使用时保留 `localhost` 和 `127.0.0.1`。内网使用时将 `PILOT_HOST` 设为能解析到本机的内网域名，省略协议、端口和路径。将 `PILOT_BIND_IP` 设为指定网卡的内网 IPv4 地址，在主机和上游防火墙只允许授权来源访问 TCP 443。
3. 给三个数据库密码、`PILOT_TENANT_KEY` 和 `PILOT_WEB_PASSWORD` 分别生成独立的 64 位十六进制随机字符串。可在受控终端逐个运行 `openssl rand -hex 32`。该字符集可直接用于数据库 URL 和 JSON。操作员用户名固定为 `operator`。
4. 用 `docker run --rm -it caddy:2.10-alpine caddy hash-password` 交互输入相同的操作员口令。将输出的 bcrypt 散列用英文单引号包住填入 `PILOT_WEB_HASH`，保留全部美元符号。Caddy 只接收散列，Next 运行时接收原口令。口令轮换需要同步更新两项并重建两个容器。
5. MQTT 留空即可。第一次初始化空卷时 PostgreSQL 执行 `deploy/pilot/01-roles.sql`。后续修改配置文件不会修改库内口令。轮换数据库口令时先停写，在管理员的交互式 psql 中用 `\password 角色名` 修改对应角色，再同步配置并重建相关容器。不要复用开发库。

## 2. 安装和验收

```bash
dc config --quiet
dc pull db caddy
dc build api web
dc up -d --no-build --pull never --wait --wait-timeout 300
dc ps -a
dc logs --tail 50 migrate
```

先构建 API，迁移作业直接复用同一标签。PostgreSQL 的 TCP 探针成功后，迁移作业以 `pilot_migrator` 调用项目的 Alembic 加锁升级入口，再授予业务表增删改查、序列使用和版本表只读权限。作业退出码应为 0。失败时先看日志，排除权限、旧卷或版本问题后重试，避免跳过迁移或手工改版本号。

API 的 `/readyz` 正常后，Web 通过本机的 `/api/dd/v1/fleet/overview` 验证 Basic、租户密钥和数据库读取。Web 就绪后才启动 Caddy。Caddy 自检只验证容器内回环监听，仍需从客户端检查证书和口令。以下示例使用默认域名，内网站点请替换为实际域名。

```bash
dc cp caddy:/data/caddy/pki/authorities/local/root.crt "$HOME/.config/data-dog/root.crt"
CA="$HOME/.config/data-dog/root.crt"
openssl x509 -in "$CA" -noout -fingerprint -sha256
SITE=https://localhost
curl --cacert "$CA" -sS -o /dev/null -w '%{http_code}\n' "$SITE/"
curl --cacert "$CA" --fail -u operator "$SITE/api/dd/v1/fleet/overview"
```

第一条请求应返回 401，第二条交互输入口令后应返回 200 和 `ok=true`。能登录首页但出现 API 401，先检查散列是否对应 Next 接收的密码。通过可信渠道核对指纹后仅向授权客户端分发并信任 `root.crt`，严禁分发 CA 私钥或跳过 TLS 校验。确认 `dc ps` 只映射 443。任何容器变为 unhealthy 都需排查，Compose 的启动依赖不会自动修复运行中的故障。

## 3. 按需启用采集

填写 `PILOT_MQTT_HOST`（纯主机名）、`PILOT_MQTT_USER`、`PILOT_MQTT_PASSWORD` 以及 `PILOT_MQTT_PREFIX`（例如 `site-01/devices/`，必须以斜杠结尾且不含通配符）。密码如有特殊字符请按 Compose 的单引号规则保存。Broker 必须支持 8883 端口的 TLS，证书主机名匹配且签发链受采集镜像信任。私有 CA 需事先纳入采集镜像的信任库。分配仅可订阅本站点主题的账号，并限制出口到指定 Broker。

```bash
dc --profile mqtt config --quiet
dc --profile mqtt build api collector
dc --profile mqtt up -d --no-build --pull never --wait --wait-timeout 300
dc --profile mqtt ps -a
```

采集器启动时校验必填项。仅在控制台为该租户启用匹配前缀的 MQTT 设备后才发起订阅。采集器检查当前进程对应的节点心跳及错误，订阅被拒或断开会报告异常。空设备列表时心跳成功无法证明 Broker 可用。现场还需核对最后收数时间、消息计数、积压、丢弃和磁盘余量。保持 `PILOT_NODE_ID`、租户和卷不变，单个队列只能有一个写入进程。停用时运行 `dc --profile mqtt stop collector`。

## 4. 备份和恢复

把发布源码、部署配置、镜像清单和归档放在受限、加密且可离机恢复的介质上。记录当前 `PILOT_VERSION`、项目名、节点 ID 和是否启用采集。保留匹配的数据库与 Caddy 镜像版本。以下为维护窗口的一致性备份，输出路径应位于仓库外。使用 Bash 的二进制重定向，避免旧版 Windows PowerShell 对备份流转码。

```bash
set -e
umask 077
BACKUP="$HOME/data-dog-backups/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP"
dc stop caddy web
# 仅已启用采集时执行下两行
dc --profile mqtt stop collector
dc --profile mqtt run --no-deps --rm -T --entrypoint tar collector -C /var/lib/data-dog/spool -cf - . > "$BACKUP/spool.tar"
dc stop api
dc exec -T db pg_dump -U pilot_admin -d pilot -Fc > "$BACKUP/pilot.dump"
dc exec -T db pg_restore --list < "$BACKUP/pilot.dump" > "$BACKUP/contents.txt"
dc run --no-deps --rm -T --entrypoint tar caddy -C /data -cf - . > "$BACKUP/caddy-data.tar"
dc config --images > "$BACKUP/images.txt"
(cd "$BACKUP" && sha256sum * > SHA256SUMS)
```

`caddy-data.tar` 里有 CA 私钥。数据库备份不包含集群角色密码，须单独加密保存站点配置。备份结束后按安装步骤的 `up` 命令恢复运行，已启用采集时带上 `--profile mqtt`。

定期在隔离主机用原版本、空卷和独立项目名试恢复。演练时保持回环绑定，禁用采集，不连接现场 Broker。以下命令假设已恢复相同版本的源码、镜像和配置，`BACKUP` 指向备份目录。

```bash
(cd "$BACKUP" && sha256sum -c SHA256SUMS)
PROJECT=data-dog-pilot-restore
dc up -d --no-build --pull never --wait db
dc exec -T db pg_restore -U pilot_admin -d pilot --exit-on-error --single-transaction < "$BACKUP/pilot.dump"
dc run --no-deps --rm -T --entrypoint tar caddy -C /data -xf - < "$BACKUP/caddy-data.tar"
# 仅备份包含队列时恢复。该命令只解包，不运行采集进程。
dc --profile mqtt run --no-deps --rm -T --entrypoint tar collector -C /var/lib/data-dog/spool -xf - < "$BACKUP/spool.tar"
dc up -d --no-build --pull never --wait --wait-timeout 300
```

保留原表所有者和权限。恢复后检查迁移版本、站点指纹、登录、设备与工单数量、队列文件和样本记录。归档目录可读只证明备份格式有效，恢复演练通过后才可作为回退依据。演练结束后切回原项目名。

## 5. 升级与回退

1. 在独立发布目录准备新源码和唯一镜像标签。预构建镜像或导入离线包，保留旧版部署脚本、环境配置和镜像。原项目名及 Postgres 主版本保持不变。
2. 按上节停写并备份，暂时保持停写。原版本执行 `dc --profile mqtt down`，保留所有卷。切换到新版本及配套配置，按第 2 节或第 3 节启动，检查迁移退出码和 HTTPS 验收结果，再恢复采集与用户访问。
3. 若尚未改动数据库，可恢复旧版配置及镜像并复验。若迁移已执行或状态不明，先停新版本并保留故障卷，按第 4 节将升级前快照还原到独立项目的新卷，配套启动原版本。切换前核对停写时间之后的新增记录和积压，避免漏数或双采集。确认旧站点停止后再开放入口。
4. 生产数据卷禁止执行 `down -v`。PostgreSQL 跨主版本升级需要独立的导出、导入和恢复演练。若后续启用表分区，需由迁移角色安排定期分区维护。
