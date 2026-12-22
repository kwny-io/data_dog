// Invoked by tools/export_sim_board.py from web/. The snapshot runs entirely offline.
import { build } from "esbuild";
import postcss from "postcss";
import tailwind from "@tailwindcss/postcss";
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const data = JSON.parse(readFileSync(0, "utf8"));
const packedMesh = readFileSync("public/go2.bin").toString("base64");
const license = readFileSync("public/go2-LICENSE.txt", "utf8").replaceAll("<", "&lt;");
const cssPath = resolve("app/globals.css");
const source = readFileSync(cssPath, "utf8").replace(/@font-face\s*\{[^}]*\}/g, "");
const css = (await postcss([tailwind()]).process(source, { from: cssPath })).css;
const buildResult = await build({
  stdin: {
    loader: "tsx",
    resolveDir: process.cwd(),
    contents: `
    import {createRoot} from "react-dom/client";
    import {RunPanel, ForecastPanel} from "./components/OperationsBoard";
    import {DeviceCheck} from "./components/DeviceCheck";
    import {DeviceStudio} from "./components/DeviceStudio";
    const data = JSON.parse(document.getElementById("snapshot").textContent);
    createRoot(document.getElementById("root")).render(<>
      <DeviceStudio />
      <RunPanel rows={data.runs} />
      <ForecastPanel data={data.forecast} />
      <DeviceCheck />
    </>);
  `,
  },
  alias: { "@": process.cwd() },
  jsx: "automatic",
  bundle: true,
  minify: true,
  write: false,
  define: { "process.env.NODE_ENV": '"production"', "process.env": "{}" },
});
const js = buildResult.outputFiles[0].text.replaceAll(/<\/script/gi, "<\\/script");
const json = JSON.stringify(data).replaceAll("<", "\\u003c");
const stamp = new Date().toLocaleString("zh-CN", { hour12: false });
writeFileSync(
  process.argv[2],
  `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:">
<title>Data Dog · 仿真调查与预警</title>
<style>${css}
body{overflow:auto!important;height:auto!important;background:var(--paper,#f4f6fa);color:var(--ink,#15243a)}
main{max-width:1220px;margin:auto;padding:clamp(12px,3vw,40px)}
#root{display:grid;gap:20px;grid-template-columns:minmax(0,1fr)}
header{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:22px;flex-wrap:wrap}
header h1{font-size:24px;font-weight:650}header p{font-size:13px;opacity:.75}
</style></head><body><main><header><h1>Data Dog · 仿真调查与预警</h1><p>离线快照 · ${stamp}</p></header>
<div id="root"></div><details><summary>Go2 模型许可</summary><pre style="white-space:pre-wrap">${license}</pre></details></main>
<script id="go2-model" type="application/octet-stream">${packedMesh}</script>
<script type="application/json" id="snapshot">${json}</script>
<script>${js}</script></body></html>`,
);
