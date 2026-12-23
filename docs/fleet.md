# 设备接入与维修

单台设备可使用 [接入向导与自检](fleet-setup.md)。[监测中心](fleet-monitor.md) 提供后台预警、整机评分和实时姿态。[边缘缓存](fleet-buffer.md) 说明断网补传和容量边界。

「档案」维护[设备分组、工时与换件记录](fleet-lifecycle.md)。在设备历史回放中可直接[标注区间并比较检测效果](fleet-evaluation.md)。详情页的[预测维护](fleet-prognostics.md)使用已登记的部件周期和工况数据。

未接设备时，可通过[仿真场景生成器](fleet-scenarios.md)生成带工况的历史记录。其他设备经人工标注的正常区间可用于[同型号横向对比](fleet-benchmarks.md)。[采集队列与保留策略](fleet-operations.md)提供积压提示和分批清理预览。

迁移版本 `d7a9e2f418bc` 合并了调查跟踪和设备管理两条历史分支。使用 `alembic upgrade head` 让已有数据库只应用缺少的迁移。不要直接修改版本表或跳过数据回填。

升级已有数据库前备份并运行 `alembic upgrade head`。API 和采集器连接同一个数据库。首页进入「设备」，先选仿真，填入编号、固件（样例为 3.2.1）和各项阈值，勾选启用采集，保存后打开设备详情。选择「预览仿真样例」并确认写入，或选择自己的 JSONL。工作台内的临时回放不会写库。旧数据库记录在「查找已上报的设备」中单独查看。不会根据旧编号推断真机来源。

每个来源使用独立标识，例如 `fleet.simulation.GO2-01` 或 `fleet.live.GO2-01`。接入只读取遥测，无运动控制。真机数据需要人工确认来源、核实固件、协议与设备编号，当前适配 Go2 motor-log-v2。默认阈值仅用于演示。采样接收时间反映入库活动，历史导入也会更新它。

## 接入方式

- 文件每行一个事件，写库时请提供与登记一致的 device_sn。超过 12000 行需拆分。每批独立提交，重复的 event_id 按设备忽略，修订数据需新编号。
- HTTP 使用已有认证与租户头，X-Device-Sn 为完整标识，POST /v1/fleet/collect 的 JSON 如下。按实际网关限流调整批次。强制设备签名的环境仍须提供有效签名。
- MQTT 用项目的 mqtt 可选依赖，节点设置 DD_STREAM_MQTT_URL 与 DD_FLEET_MQTT_PREFIX，相同租户下每台设备指定独立主题，例如 go2/GO2-01/motor。每条消息发送一个事件对象。使用可信内网代理及专用的主题权限。当前适配器仅支持普通 TCP。
- DDS 使用安装了 Unitree SDK2 Python 和 Cyclone DDS 的边缘主机。设置 DD_FLEET_DDS_DEVICE 为完整标识，DD_FLEET_INTERFACE 为实际网卡，DD_FLEET_DOMAIN 为设备所在域。每个节点仅绑定一个隔离的 Go2 数据源，确认该域内只有预期发布者。节点订阅 rt/lowstate，最多每秒取 5 帧，读取 12 个电机与 IMU。电流缺失时留空。采样序号按保留的帧连续计数，原始 tick 保存在事件编号中。采集器重启后序号重新计数。

```json
{"events":[{"event_id":"r1","device_sn":"GO2-01","vendor":"unitree","model":"go2","protocol_version":"motor-log-v2","firmware":"3.2.1","sequence":1,"occurred_at":"2026-10-01T10:00:00Z","received_at":"2026-10-01T10:00:01Z","component_hint":"joint_motor.front_left_hip","payload_inline":"{\"temperature\":58,\"current\":6,\"torque\":1.2,\"q\":0.1}"}]}
```

节点启动命令为 `python -m data_dog.fleet_worker --tenant tenant-demo`，租户按现场修改。约每 5 秒同步配置和心跳，30 秒租约过期后可由同配置的备用节点接管。DD_FLEET_CAPACITY 控制单节点容量。多副本使用共享 PostgreSQL、共享候选状态后端及同步时钟。Helm 通过 fleet.enabled、fleet.tenant、fleet.mqttPrefix 和 fleet.replicas 配置 MQTT 工作进程，镜像须包含 MQTT 依赖，连接参数经现有 envFrom 提供。采集期间断线、队列溢出或拒绝的批次可能丢失，心跳不代表数据源健康。

集群配置可参考 [MQTT 采集节点部署](fleet-deployment.md)。

## 回放与计划

维修页可以[审批预警建议和配置周期保养](fleet-planning.md)，记录[实际维修费用与用时](fleet-repair-stats.md)，并从[复检通过的案例](fleet-cases.md)查阅同部件的历史处置。

三维模型从仓库 Go2 MJCF 打包，运行 `python tools/build_go2_mesh.py` 可重建。关节 q 和 IMU 的 roll、pitch、yaw 使用弧度。无 WebGL 2 时回退至关节图。选择部件即可按时间回放并核对预警命中、漏报与提前量。最新健康评估基于各部件最近样本，与回放时手动选择的阈值独立。工单根据最新预警手动生成。阈值和评分需现场标定。

维修单依次派工、维修、复检。复检可退回。复检通过后记录关联告警反馈。实际失效时填写该部件从投入使用至失效的累计运行小时。预防性更换时将工单失效小时留空，在部件周期中登记更换时的实际运行小时。

「历史工单失效回顾」只统计已复检关闭的失效记录。「预测维护」使用部件档案，纳入仍在运行和预防性换件的观测时长，避免重复计入关联工单。估算尚未用真机失效历史标定。
