import type { InvestigationRun } from "./api/types";

function price(raw: string) {
  if (!raw.trim()) return null;
  const n = Number(raw);
  return Number.isFinite(n) && n >= 0 ? n : null;
}

export function runCost({ usage: u }: InvestigationRun, input: string, output: string) {
  const pin = price(input),
    pout = price(output);
  if (
    pin !== null &&
    pout !== null &&
    u.prompt_tokens != null &&
    u.completion_tokens != null &&
    u.prompt_tokens >= 0 &&
    u.completion_tokens >= 0 &&
    u.prompt_tokens + u.completion_tokens > 0
  ) {
    return (pin * u.prompt_tokens + pout * u.completion_tokens) / 1_000_000;
  }
  if (
    input ||
    output ||
    u.cost_estimated !== false ||
    !u.total_tokens ||
    u.cost_usd == null ||
    !Number.isFinite(u.cost_usd) ||
    u.cost_usd < 0
  )
    return null;
  return u.cost_usd;
}

export function runStats(rows: InvestigationRun[], input: string, output: string) {
  const success = rows.filter((r) => r.status === "succeeded");
  const times = success
    .map((r) => r.duration_ms)
    .filter((n) => n > 0 && Number.isFinite(n))
    .sort((a, b) => a - b);
  const modelTimes = success
    .map((r) => r.usage.duration_ms)
    .filter((n): n is number => n != null && n > 0 && Number.isFinite(n))
    .sort((a, b) => a - b);
  const median = (values: number[]) =>
    values.length
      ? (values[Math.floor(values.length / 2)]! +
          values[Math.floor((values.length - 1) / 2)]!) /
        2
      : null;
  const costs = success
    .map((r) => runCost(r, input, output))
    .filter((v): v is number => v !== null);
  const tokens = success
    .map((r) => r.usage.total_tokens)
    .filter((v): v is number => v != null && v > 0);
  const mean = (values: number[]) =>
    values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
  return {
    count: success.length,
    timed: times.length,
    median: median(times),
    modelMedian: median(modelTimes),
    modelCount: modelTimes.length,
    p95: times[Math.ceil(times.length * 0.95) - 1] ?? null,
    meanCost: mean(costs),
    priced: costs.length,
    meanTokens: mean(tokens),
    metered: tokens.length,
  };
}

export function duration(ms?: number | null) {
  if (ms == null || !Number.isFinite(ms) || ms <= 0) return "—";
  if (ms < 1000) return ms.toLocaleString("zh-CN") + " ms";
  if (ms < 60000) return (ms / 1000).toFixed(1) + " 秒";
  if (ms < 3600000) return (ms / 60000).toFixed(1) + " 分钟";
  return (ms / 3600000).toFixed(2) + " 小时";
}
