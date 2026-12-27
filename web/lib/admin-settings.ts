import { request } from "@/lib/api/client";

export type SettingsValues = {
  refresh_seconds: number;
  model: string;
  investigate_timeout_s: number;
  investigate_max_steps: number;
};

export type Setting = keyof SettingsValues;
export type SettingsReport = {
  version: number;
  values: SettingsValues;
  defaults: SettingsValues;
  effective: { [K in Setting]: SettingsValues[K] | null };
  overridden: Setting[];
  pending_restart: Setting[];
  service: { api: "online"; offline: boolean; asynchronous: boolean };
};

export const numericFields = [
  { name: "refresh_seconds", title: "监控刷新间隔", min: 5, max: 120, unit: "秒" },
  { name: "investigate_timeout_s", title: "单次调查超时", min: 10, max: 100, unit: "秒" },
  { name: "investigate_max_steps", title: "调查最大步数", min: 1, max: 16, unit: "步" },
] as const;

export const fields = [
  ...numericFields,
  { name: "model", title: "默认调查模型", unit: "" },
] as const;

export function validationMessage(values: SettingsValues) {
  for (const { name, min, max, title } of numericFields) {
    if (!Number.isInteger(values[name]) || values[name] < min || values[name] > max)
      return `${title}须为 ${min} 至 ${max} 的整数。`;
  }
  const model = values.model;
  if (model && (!/^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,79}$/.test(model)
    || /^(sk-|sk_|token-|ghp_|eyj)/i.test(model) || model.includes("..")))
    return "请填写有效的模型标识，或留空使用供应商默认模型。";
  return "";
}

const endpoint = "/v1/admin/settings";

export function readSettings(signal?: AbortSignal) {
  return request<SettingsReport>(endpoint, { signal });
}

export function saveSettings(version: number, values: SettingsValues) {
  return request<SettingsReport>(endpoint, { method: "PUT", body: { ...values, version } });
}
