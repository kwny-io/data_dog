# 第三阶段 · 12 关节校准演练

`data_dog.trial_calibration.analyze_calibration(case: dict) -> dict` 对照单台仿真设备的已知参考值，返回各关节的测量偏差及复核建议。函数只读输入，不连接硬件或数据库，不修改校准参数。

## 调用与判读

传入第三阶段 `build_case(scenario, seconds)` 返回的字典。演练频率为 5 Hz，时长为 10 至 60 秒。

```python
from data_dog.trial_calibration import analyze_calibration

report = analyze_calibration(case)
knee = report["joints"]["joint_motor.front_left_knee"]
print(knee["temperature_pairs"], knee["temperature_bias_c"])
print(report["outliers"], report["max_abs_temperature_bias_c"])
print(report["current_available"], report["recommendations"])
```

| 场景 | 应观察到的结果 |
| --- | --- |
| `nominal` | 10 秒完整采样有 600 组有效配对，12 个关节的温度平均偏差均为 0°C。 |
| `offset` | 左前膝温度比参考恒高 8°C。该关节平均偏差为 +8°C，误差标准差为 0°C，超出示例阈值的关节共 1 个。 |
| `gap` | 缺关节降低有效配对数。重复事件只计一次。时钟异常不会改变事件 ID 的对应关系，时序质量需单独检查。 |
| `hot` | 左前膝读数与参考同步升高，平均偏差仍为 0°C。温度偏差小不代表温度安全，需另看高温预警。 |

## 配对与缺测

- `joints` 固定以 12 个 `component_hint` 为键。四条腿均使用 `hip`、`thigh`、`knee` 三个标准轴。输入按 `fleet_worker.low_state` 的 `payload_inline` JSON 字符串解析，显式声明非标准轴的读数视为缺失。
- 每个关节期望 `seconds × hz` 次采样。序号从 1 起。重复的 `event_id` 或同一关节、同一序号的重放保留首条身份有效的记录，后续计入 `duplicates`。不同关节共享帧序号可以分别计分。
- 仅用 `reference[event_id]` 配对，不按时间邻近关系补值。关节名、事件 ID 或序号无效计入 `invalid_events`，找不到参考对象计入 `unmatched_events`。缺帧、无法解析的载荷及缺失读数均会反映在缺测计数中。
- 每个信号独立配对。双方都必须为有限数值，沿用采集端的绝对值上限 10⁷，拒绝布尔值和数字字符串。`valid_pairs` 统计温度、扭矩、角度三项同时有效的关节采样数。`missing_pairs = expected_pairs - valid_pairs`。某项缺测不会丢弃同一条记录的其他有效信号。
- `current_available` 表示至少一次收到有效的独立 `current` 读数，0 A 也有效。结合 `current_samples` 和 `current_missing` 检查覆盖率。原生 LowState 当前没有电流，四个演练场景应均为 `false`。不从扭矩推算电流，也不要求电流参与三项配对。

## 指标口径

误差按“读数减参考值”计算，保留方向。每个关节独立计算，分母为该信号的有效配对数。没有有效配对时，相关数值和温度判定返回 `null`。

| 每关节字段 | 含义 |
| --- | --- |
| `temperature_pairs`、`torque_pairs`、`angle_pairs` | 各项有效配对数，对应的 `*_missing` 为缺测数 |
| `temperature_bias_c` | 平均温度误差，单位 °C |
| `temperature_stddev_c` | 温度误差的总体标准差，单位 °C。单个样本为 0，不能据此认定读数稳定 |
| `temperature_mae_c`、`temperature_rmse_c` | 温度平均绝对误差和均方根误差，单位 °C |
| `torque_bias_nm` | 估算扭矩相对参考的平均偏差，单位 N·m |
| `angle_bias_rad` | 同一标准轴下关节位置 `q` 的平均偏差，单位 rad，直接相减 |
| `outlier` | 关节平均温度偏差的绝对值严格大于 3°C 时为真，等于 3°C 时为假 |

顶层 `outliers` 按关节计数，`max_abs_temperature_bias_c` 是各关节平均温度偏差绝对值中的最大值。全部温度缺测时两者分别为 0 和 `null`。3°C 仅为演练示例阈值。现场校准还需独立参考仪器、同工况复测和人工确认。
