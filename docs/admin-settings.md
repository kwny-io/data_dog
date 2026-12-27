# 系统设置

管理员打开 `/settings`，在「参数设置」里编辑，点「保存设置」提交。「恢复建议值」只调整未被部署环境锁定的草稿，「撤销修改」回到上次读取的内容。「生效明细」列出建议值、已保存值和当前 API 进程生效值。页面会提示未保存的修改，重新读取前会征求确认。

| 设置 | 字段 | 建议值与范围 | 生效时间 |
| --- | --- | --- | --- |
| 管理台监控刷新间隔 | `refresh_seconds` | 15 秒，整数 5–120 | 保存后下次读取刷新间隔时生效 |
| 默认调查模型 | `model` | 留空使用供应商默认模型 | API 重启 |
| 调查总超时 | `investigate_timeout_s` | 90 秒，整数 10–100 | API 重启 |
| 调查最大步数 | `investigate_max_steps` | 8 步，整数 1–16 | API 重启 |

模型标识最多 80 位，以英文字母或数字开头，可含点、下划线、冒号及短横线。请使用当前供应商支持的标识。页面不会测试模型连通性，也不设置供应商、服务地址、密钥或外发开关。离线调查模式下不调用外部模型。接口在线仅表示最近请求成功。

## 部署与接线

- 运维人员设置本站专用的绝对可写目录 `DD_ADMIN_DIR` 和站点 `DD_ADMIN_TENANT`。缺少任一项或使用相对目录时管理设置接口关闭。仅允许本站 `admin`，身份来自统一管理中间件写入的 `request.state.admin`。
- 登记 `data_dog.service.routes.admin_settings` 模块中的 `router`。各 API 进程在部署环境加载后、开始处理调查前调用 `data_dog.service.admin_settings.apply_saved_settings()`。监控刷新间隔通过同模块的 `get_refresh_seconds()` 动态读取。多进程部署须重启全部 API 进程，页面只反映本次响应进程的状态。
- 非空的 `DD_LLM_MODEL` 或旧别名 `DATA_DOG_MODEL`、`DD_INVESTIGATE_TIMEOUT_S`、`DD_INVESTIGATE_MAX_STEPS` 优先于保存值。启动钩子只补充进程环境，不读写用户的 `.env`。没有设置文件时保持原状。文件损坏时启动跳过该文件，监控刷新回退到 15 秒，管理读写返回 503，需运维人员先检查文件。
- 设置文件为 `DD_ADMIN_DIR/settings.json`。目录须由服务帐号独占，使用支持文件锁与同目录原子替换的本地文件系统。锁文件 `.settings.lock` 可长期存在。写入时先在锁内核对版本，再将临时文件刷盘并替换。禁止将同一目录复用于其他站点。

## 接口

`GET /v1/admin/settings` 返回 `version`、`values`、`defaults`、`effective`、`overridden`、`pending_restart` 及 `service`。初始版本为 0。部署环境指定的模型名称不回传。

`PUT /v1/admin/settings` 提交当前版本与全部四个字段，不传站点或操作者。成功返回与读取相同的结构。实际有变更才递增版本。

```json
{"version":0,"refresh_seconds":20,"model":"","investigate_timeout_s":90,"investigate_max_steps":8}
```

版本冲突返回 409，请记录草稿、重新读取并核对后再保存。未知字段、类型错误或值越界返回 422。已通过身份检查的写请求沿用项目审计机制，以 `admin.settings.update` 记录操作者、站点和结果，成功时另记版本及变更字段名。审计不记录请求体或配置值，与文件写入分开执行。
