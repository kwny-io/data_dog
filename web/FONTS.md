# 控制台字体

随项目迁移 `public/fonts/` 中的字体和许可文件。浏览器从当前服务加载字体，无需在电脑上安装字体或连接外部 CDN。

| 用途 | 字体 | 来源与许可 |
| --- | --- | --- |
| 中文正文和标题 | HarmonyOS Sans SC Regular、Bold 1.0 | 华为原版 TTF，[HarmonyOS Sans Fonts License Agreement](public/fonts/HarmonyOS-LICENSE.txt) |
| 品牌和指标数字 | Barlow SemiBold 1.408 | [Google Fonts](https://github.com/google/fonts/tree/main/ofl/barlow)，[SIL OFL 1.1](public/fonts/Barlow-LICENSE.txt) |
| 编号、时间戳和拉丁字符后备 | IBM Plex Mono、IBM Plex Sans | [IBM Plex](https://github.com/IBM/plex)，[SIL OFL 1.1](public/fonts/IBMPlex-LICENSE.txt) |

## 部署检查

- 项目的 Dockerfile 已复制整个 `public/` 目录。手动部署 Next.js standalone 产物时，将 `public/` 放到 `server.js` 同级，将 `.next/static/` 放到产物的 `.next/static/`。
- Linux 路径区分大小写。请保持文件名与 `app/globals.css` 的 `@font-face` 声明一致。
- 保留 `components/AppShell.tsx` 中的字体使用声明与许可链接。HarmonyOS Sans 字体须随应用原样提供，请勿裁剪字形、转换格式或独立分发。
- 更新字体后，用浏览器开发者工具检查字体请求是否来自当前站点，确认正文、粗体、数字和设备编号均可显示。
