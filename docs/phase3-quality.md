# 单机模拟数据质量与时钟诊断

`data_dog.trial_quality.analyze_quality(case: dict) -> dict` 只读取传入的模拟事件，不修改原数据，不访问数据库、采集器、网络或本机时钟。结果可直接序列化为 JSON。该检查用于第三阶段联调演练，不能据此认定真机校时、现场丢包率或连续运行已经达标。

## 先看覆盖，再查原因

每秒 5 帧，每帧固定 12 个关节。四条腿为 `front_left`、`front_right`、`rear_left`、`rear_right`，每条腿包含 `hip`、`thigh`、`knee`。例如左前膝为 `joint_motor.front_left_knee`。原生 `low_state` 已将 DDS 的 `calf` 槽位映射到 `knee`，不接受额外别名补位。

| 输出 | 统计口径 |
| --- | --- |
| `expected` | 声明的整秒数 × 5 × 12。窗口为 10 至 60 秒，包含首尾。 |
| `unique`、`missing` | 帧序号从 1 到秒数 × 5。每个合法序号和关节组合只计首次，缺失等于预期减去唯一点数。 |
| `duplicates`、`id_conflicts` | 重复关节点和重复用于其他关节点的非空事件编号都不补位。后者另计编号冲突。 |
| `coverage` | 唯一关节点数除以预期点数，取值 0 至 1。 |
| `usable`、`usable_coverage` | 首次出现、时间有效且读数可用的关节点数，以及它占全部预期点数的比例。 |
| `missing_by_joint`、`missing_frames`、`complete_frames` | 分关节缺失数、完全没有关节点的帧数、收到全部 12 个关节的帧数。 |
| `status`、`available` | 没有可用点时为 `unavailable`。有可用点且存在诊断时为 `degraded`。其余为 `ok`。 |
| `diagnostics` | 各问题的代码、计数、中文排查建议和最多 3 个示例。示例中的 `index` 从 0 开始，`sequence` 从 1 开始。 |

例如 10 秒应有 600 个关节点。缺少第 3 帧的左前膝，再收到第 1 帧的重复记录，仍只有 599 个唯一点。如果另一个点的接收时间提前 10 秒，可用点降至 598 个。应分别检查缺失关节、补传去重和时钟记录。

时间窗口参数无效时，`invalid_window=1`，预期数及覆盖率返回零，无法评估缺失。有效窗口内没有事件时仍按完整窗口计算缺失，避免首尾丢帧被忽略。

## 时间与读数的判断方式

- `time_basis` 固定为 `simulation`。仅比较带时区的 `occurred_at` 与 `received_at`，统一转换到 UTC。接收提前超过 5 秒或任一时间无效计入 `clock_errors`。接收滞后超过 5 秒单列为 `delayed_receipts`，可能来自排队或补传。两种情况都影响可用点数。重复记录也检查时间，但不能替换首次样本。
- `out_of_order` 按输入到达顺序统计迟到的不同帧号。帧间隔另按序号排序计算。每帧取采集时间排序后的中间值，偶数个取靠后者。同帧时间不同记入 `inconsistent_frames`。时间不递增记入 `time_reversals`。
- 预期间隔为序号差乘以 200 毫秒。模拟诊断将偏差超过 50 毫秒计为 `interval_errors`。跳过一整帧且实际间隔为 400 毫秒时，只记录丢帧。少于两个有采集时间的帧时，`interval_available=false`，最小、最大间隔为 `null`。这些阈值只用于演练。
- `payload_inline` 必须是包含 `simulation=true` 和 `axis_convention="standard"` 的 JSON 对象字符串。温度、扭矩、位置、横滚角、俯仰角及偏航角须为有限数值。原生事件没有电流，不补零。有效高温和偏移读数仍参与覆盖统计，偏移大小和预警效果由其他模块对照参考值判断。

## 独立验证

在本工作树下设置 `PYTHONPATH` 指向本树的 `src`，运行 `python -m pytest --noconftest -p no:cacheprovider -q tests/test_phase3_quality.py`。测试手造事件覆盖完整窗口、首尾及整帧缺失、重复与编号冲突、错误关节、时间偏差、乱序、异常载荷和空窗口，无需启动服务或连接设备。
