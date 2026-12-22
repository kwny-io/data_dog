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
```

- 在共享 Secret 中设置 DD_DATABASE_URL，API 与采集器须使用同一 PostgreSQL 数据库。若 DD_STATE_BACKEND 选择 redis，还需共享 DD_REDIS_URL。数据库仍保存设备登记、租约和维修单。
- 在同一命名空间的 site-a-broker Secret 内设置 DD_STREAM_MQTT_URL。该 Secret 只向 fleet 提供此键。若省略 mqttSecretName，沿用共享 Secret 或 config 中的 DD_STREAM_MQTT_URL。外部 Secret 更新后需滚动重启相应工作负载。
- 镜像需安装 mqtt 可选依赖。当前适配器使用普通 TCP，限可信隔离网络。各租户独占主题前缀，最后一个字符为斜杠。前缀筛选不能替代代理端访问控制，避免与其他租户、stream 订阅范围重叠。
- 先完成数据库迁移，再核对设备管理页中节点心跳、设备归属、最近接收时间和拒绝计数。DDS 接入在独立边缘主机配置，参见 [设备接入与维修](fleet.md)。
