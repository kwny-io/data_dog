# data_dog 试点前验收

建议在隔离的发布目录执行。所有脚本使用合成数据。保留提交号、环境版本、执行时间和原始输出，按站点容量目标复测。

## 代码与部署

- GitHub 的 CI 检查类型、覆盖率、数据库、前端、浏览器和部署清单。覆盖率最低要求为总计 85%，单模块 70%。硬件依赖的 DDS 通道通过替代 SDK 检查协议转换和错误处理。实际网卡、固件和电机仍需现场校验。
- 独立的 Pilot smoke 工作流使用临时 Compose 项目，构建当前 API 和 Web 镜像。运行 `bash scripts/pilot_stack_smoke.sh` 可在干净的 Linux Docker 主机复现。需要支持端口列表 `!override` 的 Docker Compose 2.24.4 或更高版本、Bash、OpenSSL、curl、Python 3 和镜像及依赖源。仅暴露随机本机 HTTPS 端口，检查站点 CA、匿名请求、登录后转发、最小权限、数据库中断时的 503、重建容器后的数据与证书。退出时清理本次项目的卷。不要把已有现场目录当作镜像构建上下文。
- 按[数据库演练](ready-deploy.md)在独立 PostgreSQL 16 集群中验收备份、升级和恢复到旧版本。通过后仍需在目标主机复核实际恢复时限、离机备份、站点证书、磁盘告警与网关账号。
- 按[本地通知演练](ready_notify.md)验证企业微信及钉钉的投递状态机。回环接收器不访问真实平台。实际送达及人工签收记录单独验收。

## 持续写入和并发读取

在项目根目录用已安装项目与测试依赖的 Python 运行。下列命令在临时 SQLite 工作目录内启动，结束后自动清理。使用本机时间表施加负载，主机休眠、其他编译或压测都会影响结果。

```powershell
python tools/fleet_soak.py --seconds 1800 --realtime --json
python tools/fleet_concurrent.py --devices 1 --seconds 60 --readers 2
python tools/fleet_concurrent.py --devices 3 --seconds 60 --readers 2
python tools/fleet_concurrent.py --devices 10 --seconds 60 --readers 2
```

第一项单机每 200 毫秒提交一帧，半程断开数据库连接、重连并重放一帧。检查 108,000 个采样点的唯一性、关节顺序和时间戳。分开记录实际耗时与模拟时长，执行中断或 `audit_complete=false` 时不得据此判断实际缺失量。

并发工具每台设备一个写线程，每秒一批 60 条，每批包含 5 帧、每帧 12 个关节。每个读线程循环查询设备监控和最近 60 条历史记录，查询完成后间隔 200 毫秒。半程额外重发一个已提交批次。参数范围为 1～10 台、2～3,600 秒、1～4 个读线程。长测前先确认临时盘空间。

| 输出 | 解释 |
| --- | --- |
| `integrity` | 每台设备的实际记录数、接收总数和重发去重数均与预期一致 |
| `readers_saw_data` | 每个读线程都查到过实际写入的数据 |
| `write`、`query` | 首发写入事务及单次监控与历史查询的 P95、P99，单位为毫秒 |
| `scheduled_to_commit` | 从计划发出到提交的总延迟，包含此前积压的等待 |
| `late_batches`、`max_lag_seconds` | 超过下一秒截止时间的首发批次数及最大超期秒数 |

退出码为 0 表示完整性和读取检查通过且所有首发批次都在一秒内完成。即使最终行数一致，出现迟到批次也返回非零。遇到异常时输出异常类型，不输出原始连接信息。

### PostgreSQL 16 多机仿真

按[数据库演练](ready-deploy.md)准备 PostgreSQL 16 工具和 Python 的 `postgres` 可选依赖。每次命令独立初始化仅监听回环地址的临时集群，用迁移账号升级到当前版本。测量前确认业务角色 `pilot_app` 受设备和遥测表的行级安全策略约束。结束后关闭集群并清理目录。命令只接受本机工具路径和仿真参数，不读取现有数据库连接串。

```powershell
$pgBin = "C:\Program Files\PostgreSQL\16\bin"
python tools/fleet_concurrent_pg.py --pg-bin $pgBin --devices 3
python tools/fleet_concurrent_pg.py --pg-bin $pgBin --devices 3 --live-clock
python tools/fleet_concurrent_pg.py --pg-bin $pgBin --devices 10 --live-clock
```

`--devices` 可选 1、3、10 台，默认 3 台。默认每台写 60 秒，同时有 2 个读线程，可用 `--seconds` 和 `--readers` 调整。逐条运行，每条单独记录 JSON 输出和退出码。压测共用 SQLite 工具的批次、查询和重发规则，另核对租户全部遥测的唯一事件数 `unique`、总行数和预期数。临时库只承载业务数据，限流和候选合并使用单进程内存状态与仿真突发额度。

默认模式沿用 2026-01-01 UTC 的固定采样时间，便于比较历史写入。实时模式 `--live-clock` 从启动前一个完整 UTC 秒开始，每秒按计划推进 5 帧，发生积压时也不改写采样时间。结束时逐台检查 12 个关节是否都达到计划末帧的序号和时间，监控数据必须新鲜，且未发生迟到归档或回放。`live_devices` 是满足条件的设备数，少于指定台数时 `snapshots_ok=false` 且退出码非零。比较优化前后结果时应使用同一模式。

一秒是这套演练的批次预算。短时结果只用于发现瓶颈。实际接入前还应按目标环境验证 PostgreSQL 并发写入、长时 CPU 与磁盘增长、物理断线、通知链路及真实故障样本。
