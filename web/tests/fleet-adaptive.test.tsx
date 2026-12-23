import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { AdaptiveThresholds } from "@/components/Prognostics";

it("labels a capped trial, missing limit and inadequate reference count", () => {
  render(<AdaptiveThresholds minimum={10} rows={[
    { signal: "temperature", windows: 11, samples: 22, baseline: 89, limit: 90, suggested: 90, status: "capped" },
    { signal: "current", windows: 9, samples: 11, baseline: null, limit: 10, suggested: null, status: "insufficient" },
    { signal: "torque", windows: 12, samples: 36, baseline: 2, limit: null, suggested: null, status: "unconfigured" },
  ]} />);
  expect(screen.getByText(/11 窗.*22 个采样/)).toBeInTheDocument();
  expect(screen.getByText(/建议关注值 90 °C/)).toBeInTheDocument();
  expect(screen.getByText(/已受配置上限约束/)).toBeInTheDocument();
  expect(screen.getByText(/还需 1 个正常窗口/)).toBeInTheDocument();
  expect(screen.getByText(/未配置上限/)).toBeInTheDocument();
  expect(screen.getByText(/不会自动修改/)).toBeInTheDocument();
  expect(screen.queryByRole("button")).toBeNull();
});
