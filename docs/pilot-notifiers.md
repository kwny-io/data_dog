# IM 群机器人通知试点

## 接入方式

值班路由沿用 `channel="im"`。建议将 `target` 留空，由部署环境通过 `DD_IM_WEBHOOK_URL` 注入完整的 HTTPS 机器人地址。所有空目标路由共用该地址。两处都为空时，适配器返回 `no_target`，不会发出请求。

**不要把含密钥的地址填进排班表。** 为兼容已有路由，非空 `target` 仍优先于环境变量。现有排班表和投递台账会保存这个字段，投递失败也会保留。本次脱敏仅覆盖 IM 适配器的返回值和异常，无法清理已保存的地址。

外部通知开关 `DD_NOTIFY_ENABLED` 默认关闭。单独配置机器人地址不会开启通知。设备群预警仍须通过现有工单和告警关联检查，只有符合时效要求的实时紧急预警经人工确认后才能派发。仿真、文件和补传数据只供内部复核。业务调用须经过现有服务入口，直接调用 `IMNotifier.send()` 不执行这些上层检查。

## 格式与成功条件

适配器按 URL 的完整主机名识别机器人。路径和查询参数不参与识别。正文为标题、换行、告警内容，按 UTF-8 编码发送 JSON。

| 目标主机 | 请求体示例 | 成功条件 |
| --- | --- | --- |
| 企业微信 `qyapi.weixin.qq.com` | `{"msgtype":"text","text":{"content":"标题\n正文"}}` | HTTP 2xx 且 `errcode` 为整数 `0` |
| 钉钉 `oapi.dingtalk.com` | `{"msgtype":"text","text":{"content":"标题\n正文"}}` | HTTP 2xx 且 `errcode` 为整数 `0` |
| 其他主机，含旧版通用 IM | `{"msg_type":"text","content":{"text":"标题\n正文"}}` | 沿用 HTTP 2xx，允许空回执 |

所有 IM 目标均经过 URL 校验和连接前的地址复验，默认拒绝内网地址。请求沿用 `DD_NOTIFY_HTTP_TIMEOUT_S`，默认 5 秒。遇到 3xx 直接失败，不向跳转地址转发消息。

## 如何判断失败

- `wecom: business_error` 或 `dingtalk: business_error` 表示平台返回了非零整数错误码。请核对机器人是否可用、群安全策略和消息内容。
- `invalid_receipt` 表示企微或钉钉回执为空、超过 64 KiB、无法解析，或没有符合要求的 `errcode`。字符串 `"0"` 和布尔值 `false` 均不算成功。
- `target_denied` 表示 URL 初检被拒。`im_transport_error` 表示连接前复验失败或请求未取得 HTTP 响应。`im_delivery_error` 表示适配器遇到其他异常。
- 非 2xx 只保留 HTTP 状态码。失败结果不包含目标 URL、平台错误原文或异常文本。超时与异常回执无法确认平台是否已收取消息，重发前应核对台账和群消息。

## 离线验收

在项目根目录使用已安装测试依赖的 Python 运行以下命令。测试替换域名解析和 HTTP 传输，无需配置机器人。

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
python -m pytest -q tests/test_pilot_notifiers.py tests/test_notifiers_paths.py
```

另外可单独运行 `tests/test_fleet.py::test_reviewed_dispatch_requires_live_fresh_evidence_and_one_confirmation`。该用例使用临时 SQLite 和模拟投递，覆盖人工确认与防重复派发。

## 本批边界

本批仅支持文本投递，未新增钉钉动态加签、按群密钥管理、代理域名协议配置、超长消息拆分、@ 提醒或机器人回调。自定义代理域名会走旧版通用 IM 协议。排班、升级和人工确认流程沿用现有实现。平台受理不能证明值班人已读或已确认，本批未做真实机器人联调。
