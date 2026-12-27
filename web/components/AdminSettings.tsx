"use client";

import { useCallback, useEffect, useState } from "react";
import {
  fields, numericFields, readSettings, saveSettings, validationMessage,
  type Setting, type SettingsReport, type SettingsValues,
} from "@/lib/admin-settings";
import { field } from "@/lib/fleet";
import { ConsoleIcon } from "./ConsoleIcon";
import { PageHeading, StatGrid, ViewTabs } from "./Workspace";
import { Badge, DataTable, ErrorState, SkeletonRows, Td, Th } from "./ui/primitives";

const views = [["edit", "参数设置"], ["effective", "生效明细"]] as const;

function issue(code?: number) {
  switch (code) {
    case 401: return "登录已失效，请重新登录。";
    case 403: return "仅本站管理员可访问系统设置。";
    case 404: return "本站尚未启用管理设置，请联系运维人员。";
    case 409: return "其他管理员已更新设置。已保留本页修改，请记录后重新读取最新版本。";
    case 422: return "设置项校验失败，请检查输入内容。";
    default: return "请求未完成，请检查服务状态，重新读取并核对已保存的值。";
  }
}

function status(report: SettingsReport, key: Setting) {
  if (report.overridden.includes(key)) return "部署环境优先";
  if (report.pending_restart.includes(key)) return "等待 API 重启";
  return key === "refresh_seconds" ? "保存即生效" : "重启 API 后生效";
}

function NumericSetting({ spec, value, disabled, hint, onChange }: {
  spec: (typeof numericFields)[number];
  value: number | null;
  disabled: boolean;
  hint: string;
  onChange: (value: number) => void;
}) {
  const { name, min, max, title, unit } = spec;
  const number = value ?? NaN;
  const valid = Number.isInteger(number) && number >= min && number <= max;
  function adjust(direction: 1 | -1) {
    const next = Number.isFinite(number) ? Math.round(number) + direction : min;
    onChange(Math.max(min, Math.min(max, next)));
  }
  return (
    <div className="dd-setting-row">
      <div>
        <label htmlFor={name}>{title}</label>
        <p id={name + "-hint"}>{min}–{max} {unit}<span>·</span>{hint}</p>
      </div>
      <div className="dd-stepper" data-invalid={!valid && !disabled}>
        <button type="button" aria-label={"减少" + title} disabled={disabled || number <= min}
          onClick={() => adjust(-1)}><ConsoleIcon name="minus" size={15} /></button>
        <input id={name} type="number" step={1} min={min} max={max} disabled={disabled}
          aria-describedby={name + "-hint"} aria-invalid={!valid && !disabled}
          value={Number.isNaN(number) ? "" : number}
          onChange={e => onChange(e.currentTarget.valueAsNumber)} />
        <span>{unit}</span>
        <button type="button" aria-label={"增加" + title} disabled={disabled || number >= max}
          onClick={() => adjust(1)}><ConsoleIcon name="plus" size={15} /></button>
      </div>
    </div>
  );
}

function EffectiveTable({ report }: { report: SettingsReport }) {
  return (
    <section className="dd-card dd-section space-y-4">
      <div className="dd-row">
        <h2>配置对照</h2>
        <Badge>已保存版本 V{report.version}</Badge>
      </div>
      <DataTable head={<><Th>设置项</Th><Th>建议值</Th><Th>已保存</Th><Th>当前生效</Th><Th>生效规则</Th></>}>
        {fields.map(({ name, title, unit }) => {
          const display = (value: number | string | null) => {
            if (value === null) return name === "model" ? "部署指定" : "请复核部署配置";
            return value === "" ? "供应商默认" : `${value} ${unit}`.trim();
          };
          return (
            <tr key={name} className="border-b border-rule last:border-0">
              <Th scope="row">{title}</Th>
              <Td>{display(report.defaults[name])}</Td>
              <Td className="break-all">{display(report.values[name])}</Td>
              <Td className="break-all">{display(report.effective[name])}</Td>
              <Td className="whitespace-nowrap">{status(report, name)}</Td>
            </tr>
          );
        })}
      </DataTable>
      <p className="text-sm text-ink-muted">
        这里展示最近读取的 API 进程配置，不含本页未保存的修改。部署环境指定的参数优先使用。
      </p>
    </section>
  );
}

export function AdminSettings() {
  const [report, setReport] = useState<SettingsReport>();
  const [draft, setDraft] = useState<SettingsValues>();
  const [view, setView] = useState<"edit" | "effective">("edit");
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const dirty = !!report && !!draft && fields.some(({ name }) => report.values[name] !== draft[name]);
  const invalid = draft ? validationMessage(draft) : "";

  const showError = useCallback((reason: unknown) => {
    const code = (reason as { status?: number } | null)?.status;
    if (code === 401 || code === 403 || code === 404) {
      setReport(undefined);
      setDraft(undefined);
    }
    setError(issue(code));
  }, []);

  const load = useCallback(async (signal?: AbortSignal) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = await readSettings(signal);
      if (signal?.aborted) return;
      setReport(next);
      setDraft(next.values);
    } catch (e) {
      if (!signal?.aborted) showError(e);
    } finally {
      if (!signal?.aborted) setBusy(false);
    }
  }, [showError]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  useEffect(() => {
    if (!dirty) return;
    function warn(e: BeforeUnloadEvent) {
      e.preventDefault();
      e.returnValue = true;
    }
    function leaving(e: MouseEvent) {
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
      const anchor = e.target instanceof Element ? e.target.closest("a[href]") : null;
      if (anchor instanceof HTMLAnchorElement && anchor.target !== "_blank"
        && anchor.href !== window.location.href && !window.confirm("修改尚未保存，确定离开此页？")) {
        e.preventDefault();
        e.stopPropagation();
      }
    }
    window.addEventListener("beforeunload", warn);
    document.addEventListener("click", leaving, true);
    return () => {
      window.removeEventListener("beforeunload", warn);
      document.removeEventListener("click", leaving, true);
    };
  }, [dirty]);

  function edit(next: SettingsValues) {
    setDraft(next);
    setNotice("");
    setError("");
  }

  async function save() {
    if (!report || !draft || busy || !dirty || invalid) return;
    setBusy(true);
    setError("");
    try {
      const next = await saveSettings(report.version, draft);
      setReport(next);
      setDraft(next.values);
      setNotice("设置已保存");
    } catch (e) {
      showError(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="dd-settings">
      <PageHeading title="系统设置" hint="管理监控刷新频率、调查参数与默认模型">
        <button type="button" disabled={busy} onClick={() => {
          if (!dirty || window.confirm("重新读取将放弃未保存的修改，是否继续？")) void load();
        }}><ConsoleIcon name="refresh" size={16} />重新读取</button>
        <button type="button" className="dd-primary" disabled={busy || !dirty || !!invalid}
          onClick={() => void save()}><ConsoleIcon name="save" size={16} />保存设置</button>
      </PageHeading>
      <div className="dd-overview" aria-busy={busy}>
        {error && <ErrorState title="设置请求未完成" hint={error} />}
        {!report && busy && <SkeletonRows rows={4} />}
        {report && draft && <>
          <StatGrid cards={[
            ["monitor", "管理接口", "在线", "最近一次读取成功"],
            ["refresh", "监控刷新", <>{report.values.refresh_seconds}<span className="dd-stat-unit"> 秒</span></>, "保存后立即生效"],
            ["stack", "调查执行", report.service.asynchronous ? "异步" : "同步", "由部署环境指定"],
            ["search", "调查模式", report.service.offline ? "离线" : "模型", report.service.offline ? "不调用外部模型" : "未检测模型连通性"],
          ]} />
          <div className="dd-row dd-setting-bar flex-wrap text-sm">
            <ViewTabs<"edit" | "effective"> label="系统设置视图" items={views} active={view} onChange={setView} />
            <div role="status" className="flex flex-wrap items-center gap-3">
              <Badge dot tone={dirty ? "warning" : "confirmed"}>
                {dirty ? "有未保存的修改" : notice || `已同步 · V${report.version}`}
              </Badge>
              {report.pending_restart.length > 0 && <span className="text-warning">
                {report.pending_restart.length} 项已保存的调查设置等待 API 重启
              </span>}
            </div>
            {view === "edit" && <div className="dd-actions">
              <button type="button" disabled={busy} onClick={() => {
                const next = { ...report.defaults };
                for (const name of report.overridden) Object.assign(next, { [name]: report.values[name] });
                edit(next);
              }}><ConsoleIcon name="reset" size={15} />恢复建议值</button>
              <button type="button" disabled={busy || !dirty} onClick={() => edit(report.values)}>
                <ConsoleIcon name="undo" size={15} />撤销修改</button>
            </div>}
          </div>
          {invalid && <p role="alert" className="text-sm text-critical">{invalid}</p>}
          {view === "effective" ? <EffectiveTable report={report} /> : (
            <div className="dd-split dd-config">
              <section className="dd-card dd-section">
                <h2><ConsoleIcon name="settings" size={19} />运行参数</h2>
                {numericFields.map(spec => {
                  const { name } = spec;
                  const locked = report.overridden.includes(name);
                  return <NumericSetting key={name} spec={spec} disabled={busy || locked}
                    value={locked ? report.effective[name] : draft[name]}
                    hint={status(report, name)} onChange={value => edit({ ...draft, [name]: value })} />;
                })}
              </section>
              <section className="dd-card dd-section dd-model-config">
                <h2><ConsoleIcon name="chip" size={20} />模型配置</h2>
                <label className="block">默认调查模型
                  <input className={field} placeholder={report.overridden.includes("model") ? "由部署环境指定" : "留空使用供应商默认模型"} autoComplete="off"
                    disabled={busy || report.overridden.includes("model")} maxLength={80}
                    value={report.overridden.includes("model") ? "" : draft.model}
                    onChange={e => edit({ ...draft, model: e.currentTarget.value })} />
                </label>
                <p>{status(report, "model")}。仅填写模型标识，请勿输入密钥或服务地址。</p>
                <div className="dd-config-note">
                  <ConsoleIcon name="info" size={17} />
                  <div><b>{report.service.offline ? "离线调查已开启" : "模型调查已开启"}</b>
                    <p>{report.service.offline ? "当前不调用外部模型。" : "保存设置不会发起模型调用。"}
                      供应商、凭据与外发权限由部署环境管理。</p>
                  </div>
                </div>
              </section>
            </div>
          )}
        </>}
      </div>
    </div>
  );
}
