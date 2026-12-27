# 版本管理与启动台

## 运行概览

管理员进入 `/versions`。服务端只开放 `GET /v1/admin/versions`，登录身份来自管理中间件。仅允许绑定站点的 `admin`。须由运维端设置绝对目录 `DD_ADMIN_DIR` 和 `DD_ADMIN_TENANT`。不接收浏览器指定的目录、账号、租户或命令。

- 软件包版本来自运行进程加载的 `data_dog` 包的 `__version__` 属性，API 声明版本来自服务运行时。控制台显示自身构建使用的 `web/package.json` 版本。
- 数据库修订号与当前应用随附的 Alembic 目标比较。缺库、无版本记录、落后、未知修订及检查失败分开显示。启动迁移结果只反映本次进程启动。该页不会升级数据库，版本号相同也不能证明表结构未受损。
- 发布记录从 `DD_ADMIN_DIR/releases/state.json` 读取。页面只返回已选、上一版、最近暂存的版本号和最近十次成功操作的时间、动作及关联版本。发布目录未挂载时不影响运行版本与迁移检查。
- 升级和回退计划只在浏览器显示。应用实际生效需要运维人员按目标版本重新部署并检查健康状态。仅更改已选版本不会重启进程、迁移数据库或修改服务配置。

## 本地启动台

打开现有启动台，点「环境自检」检查本地 Python、Node.js 和 Next.js、日志可写性、剩余空间、端口以及本地 SQLite 的 `alerts` 和 `candidates` 表。已就绪服务复用现有实例，跳过对应启动依赖检查。磁盘检查只报告剩余量，不估算容量。自检不会初始化库或启动服务。

点「一键启动」会先自检，再启动 API 并等待 `/readyz` 就绪，然后启动控制台并核对页面。每步等待约 150 秒，探针本身另有超时。未就绪时停止后续步骤，已启动的服务保留。重复点击不会创建第二个任务。仿真器始终需要单独启动。原三个独立入口及演练保留。

本机接口为 `GET /environment`、`POST /workspace/start`、`GET /workspace`。沿用启动台回环地址、Host 和 POST 来源检查。启动台仍是本地开发环境，API 使用本地 SQLite，关闭自动迁移。页面不负责生产守护或生产部署。

## 维护机准备离线包

以下为独立运维工具 `tools/release_admin.py`，使用 Python 3.10 及以上版本。从受信任、固定的工具副本执行。目录只允许本机受信运维账号写入，限制备份访问权限。发布目录与运行源码、控制工具目录彼此独立。应用服务如需展示状态，应只读挂载发布记录。不得将待验证的包用作验证工具。

1. 在构建机选定已审核的版本标签。准备根目录直接包含 `src/data_dog/__init__.py`、`src/data_dog/service/__main__.py`、`web/package.json`、`alembic.ini` 及 `alembic/versions/*.py` 的源码 ZIP。应用与前端版本须同为 `主.次.补丁`。可从干净的受审标签用 `git archive --format=zip --output=release.zip TAG` 生成，发布前另查依赖锁、机密文件和测试结果。不要打包虚拟环境、数据库或凭据。
2. 从独立可信渠道获取该制品的 64 位小写 SHA-256 摘要。自行计算陌生包的摘要无法证明来源。工具不替代制品签名或安全审核。压缩包和解包总量各最多 512 MiB，最多 8192 个条目，仅接受存储或 Deflate ZIP。禁止越界路径、链接、特殊文件及大小写冲突。
3. 首次使用时，在管理数据目录下预建空的 `releases` 目录，权限仅授予受信运维账号。以下示例为 PowerShell，先将变量设置为实际的受信值。`$Tool` 指向固定工具，`$Archive` 和 `$Version` 分别是离线包与目标版本。`$Sha` 来自独立摘要记录。

```powershell
$Root = Join-Path $env:DD_ADMIN_DIR 'releases'
python -I -B $Tool --root $Root init
python -I -B $Tool --root $Root verify --archive $Archive --version $Version --sha256 $Sha
python -I -B $Tool --root $Root stage --archive $Archive --version $Version --sha256 $Sha
```

`init` 仅执行一次。`verify` 使用临时目录，`stage` 再次校验后把文件保留在 `versions/版本号`。同版本禁止覆盖。首次应先用正在运行版本的可信包完成上述流程及下方首次选择，再暂存新版，否则没有可回退的上一版。保持暂存树只读。安装依赖、构建前端、创建缓存及运行程序都在另一份工作副本进行。

## 备份与选择

冻结写入，排空队列，确认实际数据库归属及目标版本兼容性。切换前创建新备份，保留独立副本并做恢复演练。摘要校验证明内容与记录一致，不能证明备份足够新或对应本站点。每次命令须检查退出码，非零立即停止。

**SQLite** 使用现有数据库的绝对路径 `$Database`。`backup` 以只读方式打开源库，使用 SQLite 备份接口创建快照，执行 `quick_check` 并输出摘要。快照位于 `backups/摘要.sqlite3`。将快照复制到独立存储，并在隔离目录验证恢复副本和业务记录。

```powershell
$BackupSha = python -I -B $Tool --root $Root backup --sqlite $Database
if ($LASTEXITCODE -ne 0) { throw "备份失败" }
$Before = python -I -B $Tool --root $Root current
if ($LASTEXITCODE -ne 0) { throw "请核对当前版本" }
python -I -B $Tool --root $Root activate --version $Version --expect-current $Before --backup-sha256 $BackupSha
```

首次登记时仅在确认目录尚无选择后用 `$Before = 'none'` 代替读取 `current` 的两行。后续升级要求数字版本严格递增。工具在切换前重新校验备份摘要和解包文件树摘要。`current` 只输出已复核的选中版本号，供部署脚本拼接受控发布目录。

**PostgreSQL** 按[试点备份说明](phase2-backup.md)使用已部署的 `pilot_backup.py create`，独立记录清单摘要，执行 `verify` 及隔离恢复演练 `drill`。在 Linux 维护机执行以下命令，其中 `SNAPSHOT` 是已验证备份的绝对目录，`DIGEST` 为清单摘要。工具复用固定部署目录的备份校验器，重新核对完整标记、清单和备份内容。

```bash
python3 -I -B "$TOOL" --root "$ROOT" activate --version "$VERSION" --expect-current "$BEFORE" \
  --pilot-snapshot "$SNAPSHOT" --backup-sha256 "$DIGEST"
```

选择后，在隔离运行副本准备目标依赖并依部署规程单次执行迁移。已配置正确的目标数据库、项目根目录和迁移账号时可运行 `python -m data_dog.storage.migrations upgrade`。部署并重启 API 和前端，复核 `/healthz`、`/readyz`、版本、迁移与关键读写，再恢复流量。生产多副本使用部署侧迁移作业，避免多个进程同时迁移。

## 回退与中断

先停止新写入，保存故障现场和当前数据。在维护机核对 `$Previous` 为记录中的上一版，`$Selected` 为当前已选版本。

```powershell
python -I -B $Tool --root $Root rollback --version $Previous --expect-current $Selected
python -I -B $Tool --root $Root current
```

回退只交换当前与上一版选择。工具不执行数据库降级。旧应用不兼容新库时，先在另一数据库恢复并验证升级前快照，核对升级期间增量数据和补偿方案，确认后再切换连接并部署上一版。禁止直接用备份覆盖运行库。

同目录写操作使用独占锁，选择和成功记录写入同一原子替换的状态文件。异常中断可能遗留 `.release.lock`、未登记版本目录或孤立备份。先核对运行中的操作进程、状态、摘要和实际目录，由运维人员确认后归档处理。工具不自动清理旧版本或覆盖已有内容。状态文件上限 1 MiB，须另行归档，不能作为防篡改审计系统。

## 验收

`python -m pytest -q tests/test_admin_versions.py tests/test_admin_launcher.py` 使用临时 SQLite、临时 ZIP 和模拟进程。前端测试位于 `web/tests/admin-versions.test.tsx`，覆盖版本差异、权限拒绝、读取失败和只读计划。真实生产备份、发布、进程重启与 PostgreSQL 恢复需在隔离部署环境另行验证。
