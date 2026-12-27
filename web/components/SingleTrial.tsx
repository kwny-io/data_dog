"use client";

import { useEffect, useRef, useState } from "react";
import exampleReport from "@/lib/single-trial-example.json";
import {
  MAX_REPORT_BYTES,
  parseSingleTrialReport,
  scenarioLabels,
  TrialReportError,
  type SingleTrialReport,
} from "@/lib/single-trial";
import { ConsoleIcon } from "./ConsoleIcon";
import { PageHeading, StatGrid } from "./Workspace";
import { Badge, DataTable, ErrorState, Panel, Td, Th } from "./ui/primitives";

const num = (value: number) => value.toLocaleString("zh-CN",
  Number.isInteger(value) ? undefined : { maximumSignificantDigits: 8 });

function Outcome({ ok }: { ok: boolean }) {
  return <Badge dot tone={ok ? "confirmed" : "critical"}>{ok ? "符合预期" : "需复核"}</Badge>;
}

export function SingleTrial() {
  const input = useRef<HTMLInputElement>(null);
  const reading = useRef<FileReader | null>(null);
  const [report, setReport] = useState<SingleTrialReport | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [example, setExample] = useState(false);

  useEffect(() => () => reading.current?.abort(), []);

  function clear() {
    reading.current?.abort();
    reading.current = null;
    setBusy(false);
    setError("");
    setReport(null);
    setExample(false);
  }

  function showExample() {
    clear();
    try {
      setReport(parseSingleTrialReport(JSON.stringify(exampleReport)));
      setExample(true);
    } catch {
      setError("内置示例无法读取，请从启动台导出新报告。");
    }
  }

  function load(file: File) {
    clear();
    if (file.size > MAX_REPORT_BYTES) {
      setError("报告过大，请选择不超过 256 KiB 的 JSON 文件。");
      return;
    }
    const reader = new FileReader();
    reading.current = reader;
    setBusy(true);
    function failed() {
      if (reading.current !== reader) return;
      clear();
      setError("文件读取失败，请确认文件可用后重新选择。");
    }
    reader.onerror = failed;
    reader.onload = () => {
      if (reading.current !== reader) return;
      reading.current = null;
      setBusy(false);
      try {
        setReport(parseSingleTrialReport(String(reader.result)));
      } catch (e) {
        setError(e instanceof TrialReportError ? e.message : "报告格式异常，请重新导出。");
      }
    };
    try {
      reader.readAsText(file, "UTF-8");
    } catch {
      failed();
    }
  }

  return (
    <div>
      <PageHeading icon="trial" title="单机联调" hint="仿真演练 · 未接入真机，结果不代表现场标定或验收。">
        {!report && !busy && <button type="button" onClick={showExample}>查看仿真示例</button>}
        {(report || error || busy) && <button type="button" onClick={clear}>清空</button>}
        <button type="button" className="dd-primary" onClick={() => input.current?.click()} disabled={busy}>
          <ConsoleIcon name="archive" />
          {busy ? "读取中…" : report || error ? "重新选择" : "选择报告"}
        </button>
      </PageHeading>
      <input hidden ref={input} type="file" accept=".json,application/json" aria-label="选择联调报告"
        onChange={e => {
          const file = e.currentTarget.files?.[0];
          e.currentTarget.value = "";
          if (file) load(file);
        }} />
      <div className="dd-overview mt-5" aria-busy={busy}>
        {error && <ErrorState title="未能导入报告" hint={error} />}
        {report ? <Results report={report} example={example} /> : (
          <div className="dd-split">
            <section className="dd-card dd-section space-y-5">
              <h2>导入单机联调报告</h2>
              <button
                type="button"
                className="dd-trial-drop"
                data-dragging={dragging}
                disabled={busy}
                onClick={() => input.current?.click()}
                onDragOver={event => {
                  event.preventDefault();
                  if (!busy) setDragging(true);
                }}
                onDragLeave={() => setDragging(false)}
                onDrop={event => {
                  event.preventDefault();
                  setDragging(false);
                  if (busy) return;
                  const files = event.dataTransfer.files;
                  const file = files[0];
                  if (files.length !== 1 || !file) {
                    setError("请一次拖入一份 JSON 报告。");
                    return;
                  }
                  load(file);
                }}
              >
                <span aria-hidden="true" />
                <strong>{busy ? "正在解析报告…" : "将 JSON 报告拖到这里"}</strong>
                <small>或点击选择本地文件</small>
              </button>
              <ol className="space-y-4 text-sm">
                {[
                  "打开启动台的「单机联调」，运行仿真演练。",
                  "演练完成后，导出 JSON 报告。",
                  "在本页选择导出的文件，查看四个场景和连续写入结果。",
                ].map((step, i) => (
                  <li className="flex items-start gap-3" key={step}>
                    <span className="reading text-primary">0{i + 1}</span>
                    <span>{step}</span>
                  </li>
                ))}
              </ol>
              <p className="border-t border-rule pt-4 text-sm text-ink-muted">
                文件上限 256 KiB。仅在本机浏览器解析，不上传、不保存。刷新页面后需重新选择。
              </p>
            </section>
            <FieldChecks />
          </div>
        )}
      </div>
    </div>
  );
}

function FieldChecks() {
  return (
    <section className="dd-card dd-section space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2>现场待验证</h2>
        <Badge tone="warning">未接真机</Badge>
      </div>
      <ul className="dd-field-checks divide-y divide-rule text-sm">
        {[
          ["采集接入", "核对设备身份、固件和 DDS 通信，检查 12 个关节的数据。"],
          ["传感器标定", "用现场参考仪器比对温度与扭矩，确认电机电流能否读取。"],
          ["连续运行", "按真实时长观察断线恢复、数据补传和告警延迟。"],
        ].map(([label, detail]) => (
          <li key={label} className="py-3 first:pt-0 last:pb-0">
            <strong className="font-medium">{label}</strong>
            <p className="mt-1 text-ink-muted">{detail}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Results({ report, example }: { report: SingleTrialReport; example: boolean }) {
  const { cases, soak } = report;
  const failed = cases.filter(item => !item.ok).map(item => scenarioLabels[item.scenario]);
  const review = soak.ok ? failed : [...failed, "连续写入"];
  const biases = cases.flatMap(item =>
    item.max_abs_temperature_bias_c === null ? [] : [item.max_abs_temperature_bias_c]);
  const hot = cases.find(item => item.scenario === "hot")!;
  const latency = !hot.detected ? "未检出" : hot.delay_s === null ? "未记录" : `${num(hot.delay_s)} 秒`;
  const missing = cases.reduce((total, item) => total + item.missing, 0);

  return (
    <>
      <section className="dd-card dd-section space-y-3" aria-label="演练结论">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <h2 className="break-all">{report.serial}</h2>
            <Badge tone="primary">{example ? "内置仿真示例" : "导入的仿真报告"}</Badge>
            <Outcome ok={report.ok} />
          </div>
          <span className="text-sm text-ink-muted">
            每场景 {num(report.seconds)} 秒 · 采样 {num(report.hz)} Hz
          </span>
        </div>
        <p role="status" className={report.ok ? "text-sm text-ink-muted" : "text-sm text-critical"}>
          {example && "这是已完成的示例演练。请从启动台导入最新结果。"}
          {report.ok ? "四个场景和连续写入均符合演练预期。" : `请复核${review.join("、")}的演练结果。`}
        </p>
      </section>
      <StatGrid motifs={["verified", "layers", "signal", "dial"]} cards={[
        ["check", "符合预期的场景", `${cases.length - failed.length} / 4`, "按各场景的演练目标统计"],
        ["stack", "场景缺测记录", num(missing), "含主动注入的采样中断"],
        ["chart", "最大温度偏差", biases.length ? `${num(Math.max(...biases))} °C` : "未记录", "取已记录偏差的最大绝对值"],
        ["time", "过热检测延迟", latency, "首帧越线起算，不含网络耗时"],
      ]} />
      <Panel title="场景明细" subtitle="本轮模拟左前膝温度偏移、采样异常和持续过热。覆盖率按去重后的记录计算。">
        <DataTable head={<>
          <Th>场景 / 结果</Th><Th numeric>采样帧数</Th><Th numeric>去重 / 预期</Th>
          <Th numeric>覆盖率</Th><Th numeric>缺测 / 重复</Th><Th numeric>时钟错误</Th>
          <Th numeric>温度偏差 / 离群数</Th><Th>电流</Th><Th>告警检测</Th>
        </>}>
          {cases.map(item => (
            <tr key={item.scenario} className="whitespace-nowrap border-b border-rule hover:bg-paper-sunken/60">
              <Td>
                <div className="mb-1 font-medium">{scenarioLabels[item.scenario]}</div>
                <Outcome ok={item.ok} />
              </Td>
              <Td numeric>{num(item.frames)}</Td>
              <Td numeric>{num(item.unique)} / {num(item.expected)}</Td>
              <Td numeric>{num(Math.round(item.coverage * 10000) / 100)}%</Td>
              <Td numeric>{num(item.missing)} / {num(item.duplicates)}</Td>
              <Td numeric>{num(item.clock_errors)}</Td>
              <Td numeric>
                {item.max_abs_temperature_bias_c === null ? "未记录" : `${num(item.max_abs_temperature_bias_c)} °C`}
                {" / "}{num(item.calibration_outliers)}
              </Td>
              <Td>{item.current_available ? "可用" : "不可用"}</Td>
              <Td>{!item.detected ? "未检出" : item.delay_s === null ? "已检出" : `已检出 · ${num(item.delay_s)} 秒`}</Td>
            </tr>
          ))}
        </DataTable>
      </Panel>
      <div className="dd-split">
        <section className="dd-card dd-section space-y-4" aria-label="连续写入">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2>连续写入</h2>
            <Outcome ok={soak.ok} />
          </div>
          <p className="text-sm text-ink-muted">加速仿真 · 实际耗时仅表示本次演练用时。</p>
          <dl className="grid grid-cols-2 gap-x-3 gap-y-5 sm:grid-cols-3">
            {[
              ["仿真时长", `${num(soak.simulated_seconds)} 秒`],
              ["实际耗时", `${num(soak.elapsed_seconds)} 秒`],
              ["数据库重连", num(soak.restarts)],
              ["入库 / 预期", `${num(soak.stored)} / ${num(soak.expected)}`],
              ["缺测记录", num(soak.missing)],
              ["识别重复", num(soak.duplicates)],
            ].map(([label, value]) => (
              <div key={label}>
                <dt className="text-sm text-ink-muted">{label}</dt>
                <dd className="reading mt-1 break-words text-lg font-semibold">{value}</dd>
              </div>
            ))}
          </dl>
        </section>
        <FieldChecks />
      </div>
    </>
  );
}
