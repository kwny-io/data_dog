# MQTT 采集节点部署

每个启用 fleet 的 Helm release 对应一个采集租户。示例覆盖文件如下。

```yaml
secret:
  existingSecret: dd-secrets
config:
  DD_STATE_BACKEND: postgres
fleet:
  enabled: true
  replicas: 2
  tenant: site-a
  mqttPrefix: site-a/go2/
  mqttSecretName: site-a-broker
  capacity: 24
  spool:
    persistent: true
    size: 2Gi
```

- 在共享 Secret 中设置 DD_DATABASE_URL，API 与采集器须使用同一 PostgreSQL 数据库。若 DD_STATE_BACKEND 选择 redis，还需共享 DD_REDIS_URL。数据库仍保存设备登记、租约和维修单。
- 在同一命名空间的 site-a-broker Secret 内设置 DD_STREAM_MQTT_URL。该 Secret 只向 fleet 提供此键。若省略 mqttSecretName，沿用共享 Secret 或 config 中的 DD_STREAM_MQTT_URL。外部 Secret 更新后需滚动重启相应工作负载。
- 镜像需安装 mqtt 可选依赖。当前适配器使用普通 TCP，限可信隔离网络。各租户独占主题前缀，最后一个字符为斜杠。前缀筛选不能替代代理端访问控制，避免与其他租户、stream 订阅范围重叠。
- 先完成数据库迁移，再核对设备管理页中节点心跳、设备归属、最近接收时间和拒绝计数。DDS 接入在独立边缘主机配置，参见 [设备接入与维修](fleet.md)。

### 断网缓存的存储

`fleet.spool.persistent` 默认关闭，Deployment 使用 emptyDir。容器重启可复用同一 Pod 的缓存，Pod 被删除或替换时会丢失该卷。开启后使用 StatefulSet、稳定 Pod 名和每副本独立的 ReadWriteOnce 卷声明。可用 `fleet.spool.storageClass` 指定 StorageClass。建议初次部署就选择好存储方式。已有部署切换类型前先排空旧队列、确认租约释放，再切换工作负载，避免同时采集。实际可恢复性仍需在目标集群联调。

队列的逻辑容量默认 512 MiB。请为 SQLite 索引、日志和文件增长预留空间。不同节点不得共用同一个队列文件。补传规则和已知限制见 [边缘缓存说明](fleet-buffer.md)。

### 单独升级和回滚采集器

`fleet.imageTag` 留空时跟随全局镜像标签。独立发布请在同一仓库使用不可变的版本标签，禁止使用 `latest`。工作负载默认保留 5 个历史版本，`fleet.revisionHistoryLimit` 至少为 2。新版 Chart 会向心跳注入 `DD_FLEET_IMAGE`，独立启动时可显式设置。设备管理页展示在线节点报告的版本，镜像名称来自配置，无法验证镜像内容。

先安装新版 Chart，检查采集租户、积压和卷状态。使用 emptyDir 时先排空队列。以下示例使用运维机上现有的 kubectl 凭据，只读取目标工作负载并输出预览。

```sh
python -m data_dog.fleet_release --context lab --namespace site --workload statefulset/demo-data-dog-fleet --tenant site-a --tag r2
```

1. 核对集群、命名空间、租户、当前镜像和目标镜像。在同一命令后加 `--confirm <预览返回的 confirmation>` 才会提交变更。Deployment 用 `deployment/<名称>-fleet`。工具核对 fleet 标签、容器、租户参数及心跳镜像，配置变化时重新预览。
2. 工具更新采集器镜像与心跳配置，在 `data-dog.io/previous-fleet-image` 注解中记录切换前的镜像，等待滚动部署并核对目标镜像。超时时变更可能已经生效，请先检查实际工作负载。还需核对节点心跳、最近收数时间和积压变化。
3. 如需回退，将 `--tag r2` 换成 `--rollback`，重新预览并使用新确认码。仅支持上一次切换前的同仓库镜像，不会自动回退，也不会恢复数据库、卷或 API。完成后同步 Helm values 或 GitOps 中的 `fleet.imageTag`，以免下次部署覆盖现场版本。
