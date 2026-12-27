import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { ConnectionStatus } from "@/components/ConnectionWizard";

function showReport(extra: Record<string, unknown> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } });
  const id = "fleet.simulation.A";
  client.setQueryData(["fleet", "connection", id], {
    id, state: "receiving", at: 1800000000, checks: [], samples: [], ...extra,
  });
  render(
    <QueryClientProvider client={client}>
      <ConnectionStatus id={id} close={() => {}} />
    </QueryClientProvider>,
  );
}

it("distinguishes missing joints from missing measurements in Chinese", () => {
  showReport({
    coverage: {
      source: "simulation", historical: false, covered: 11, expected: 12, complete: false,
      missing: ["joint_motor.rear_right_knee"],
      missing_signals: { current: ["joint_motor.front_left_hip"] },
    },
  });
  expect(screen.getByText("关节覆盖 11 / 12")).toBeInTheDocument();
  expect(screen.getByText("缺失关节 · 右后膝关节电机")).toBeInTheDocument();
  expect(screen.getByText("电流缺测 · 左前髋关节电机")).toBeInTheDocument();
  expect(screen.getByText(/仿真 · 近 60 秒内有效采样，不含补传/)).toBeInTheDocument();
  expect(screen.getByText("采样不完整")).toBeInTheDocument();
});

it("marks complete file samples as historical", () => {
  showReport({
    state: "imported",
    coverage: {
      source: "simulation", historical: true, covered: 12, expected: 12, complete: true,
      missing: [], missing_signals: {},
    },
  });
  expect(screen.getByText("关节覆盖 12 / 12")).toBeInTheDocument();
  expect(screen.getByText(/文件样本，不代表实时在线/)).toBeInTheDocument();
  expect(screen.queryByText(/缺失关节/)).toBeNull();
});

it("keeps legacy reports readable without inferring coverage", () => {
  showReport();
  expect(screen.getByText("近期收到有效遥测")).toBeInTheDocument();
  expect(screen.queryByText(/关节覆盖/)).toBeNull();
});
