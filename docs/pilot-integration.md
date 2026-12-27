# data_dog 工程化试点 · 首批集成说明

本批对应《data_dog总架构.md》第三节的六个专题。开发环境沿用现有启动台。试点部署、个人工单权限、外部通知、真实设备连接都要单独配置。

后续的压测、备份、断网恢复和通知中心见[第二阶段集成验收](phase2-integration.md)。

| 专题 | 已交付和入口 | 现场验收还需完成 |
| --- | --- | --- |
| [设备接入](pilot-connection.md) | 设备连接自检展示 12 关节覆盖、缺测项、样本来源和抽样范围 | Go2 真机逐关节核对、时钟及断线补传测试 |
| [生产部署](pilot-deploy.md) | 独立单站点 Compose、分角色迁移、HTTPS、可选 MQTT 和持久队列 | 隔离环境构建镜像、验证证书、真实 Broker、升级及备份恢复演练 |
| [容量](pilot-capacity.md) | 离线容量计算、可选只读 PostgreSQL 表与索引测量 | 代表性数据压测、长期保留策略和扩容阈值 |
| [权限和审计](pilot-order-access.md) | 工单建单、分派、维修、复检的身份与角色控制，处理记录展示操作人和负责人 | 个人账号全生命周期、其他业务权限、独立审计归档 |
| [预警评估](pilot-evaluation.md) | 规则和 AI 各自的已判、未决、无遥测、故障样本及 JSON 导出 | 按现场独立标注评估误报、漏报和提前量 |
| [通知](pilot-notifiers.md) | 企业微信及钉钉文本格式、回执判定及失败脱敏 | 在授权测试群内验收，验证交接班和升级流程 |

## 三账号工单配置

适用于单站点三位不同人员的试点。原有单账号部署默认关闭按人授权。三账号模式保留服务端 Basic 校验，网关验证个人口令并覆盖身份头。个人账号对上述工单操作区分角色，第二阶段还增加了[排班和告警签收权限](phase2-notify-access.md)。其他页面仍使用原租户权限。平台不会自动分配账号，也不会自动为旧记录补写操作人。

1. 按[部署说明](pilot-deploy.md)准备仓库外的配置文件和 Bash 环境，先核对[旧工单的切换条件](pilot-order-access.md)。已有待复检工单若缺少可信的维修人记录，需在切换前处理。停写并备份。
2. 保留基础模板中的必填项。三账号模式下，`PILOT_WEB_PASSWORD` 只用于 Caddy 到 Next 的内部认证，不交给个人。基础文件仍要求填写 `PILOT_WEB_HASH`，三账号入口不会接受默认 `operator` 登录。
3. 将 `PILOT_DISPATCHER`、`PILOT_TECHNICIAN` 和 `PILOT_REVIEWER` 填为三位不同人员的唯一登录名。使用以英文字母开头的简短小写字母数字账号，避免仅大小写不同。分别用 `docker run --rm -it caddy:2.10-alpine caddy hash-password` 交互生成各自口令的 bcrypt 散列，填入对应的 `_HASH` 项并用英文单引号包住。保留口令在本人手中。
4. 分别生成两枚独立的 64 位十六进制随机凭据。将 `PILOT_ORDER_GATEWAY_TOKEN` 用于网关到 Next，`PILOT_ORDER_PROXY_TOKEN` 用于 Next 到 API。不得与其他凭据复用。不要发布 Web、API 或数据库的内部端口。
5. 将部署文档中的 `dc` 函数替换成下方版本，保持原项目名及卷。之后安装、采集、维护、恢复均使用该双文件组合。单独使用基础文件重新创建服务会关闭按人授权。

```bash
dc() {
  docker compose --project-name "$PROJECT" --env-file "$PILOT_FILE" \
    -f compose.pilot.yaml -f deploy/pilot/orders.compose.yaml "$@"
}
dc config --quiet
# 启用采集器的站点再检查此组合
dc --profile mqtt config --quiet
```

6. 按部署文档在隔离站点安装，用个人登录名代替 `operator` 验收。使用三个独立浏览器会话，先确认未登录访问被拒，再以派单人身份创建工单并将负责人填为维修人的登录名。维修人提交后本人复检应被拒，复检人退回，维修人再次提交，再由复检人通过。展开「维修工单 → 处理记录」，核对每次操作的账号及负责人。反向代理与 Web 之间使用站点内部网络，跨主机部署需单独安排加密传输和边界控制。

## 本地复测

以下命令从项目根目录运行。使用已安装项目依赖的隔离开发环境，避免生产凭据、真实队列或服务数据。试点用例包含模拟设备帧、临时 SQLite、模拟消息回执和独立配置解析。跨模块测试需要 Docker Compose CLI 和 Node 24 以上，使用模拟的网关登录结果执行 Next 身份传递和 FastAPI 工单读写。它不启动容器。

```powershell
python tools/fleet_capacity.py --devices 1 --joints 12 --hz 5 --offline-minutes 10
$pilotTests = (Get-ChildItem -Path tests -Filter 'test_pilot_*.py' -File).FullName
python -m pytest -q -rs @pilotTests
npm --prefix web run typecheck
npm --prefix web test -- --minWorkers=1 --maxWorkers=2
```

单机每天 24 小时按 5 Hz 采集 12 个关节，共 5,184,000 条事件。持续断网 10 分钟需容纳 36,000 条。实际磁盘和队列占用还需输入实测大小。仿真通过不能用来宣称现场精度、设备健康、通知已送达或部署已投产。
