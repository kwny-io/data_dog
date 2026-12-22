"""Condition-matched drift and conditional Kaplan–Meier estimates for fleet parts."""
from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from statistics import median
from typing import Any, Literal, TypedDict

MIN_SUPPORT = 5
MIN_FAILURES = 3
MIN_AT_RISK = 3
HORIZONS_H = (24, 168, 720)
BUCKET_S = 30
REFERENCE_MIN = 10
REFERENCE_MAX = 24
RECENT = 3
# Demonstration sensitivity floors; not rated limits for a particular motor.
MIN_SHIFT = {"temperature": 3.0, "current": 1.0, "torque": 0.8}

LoadClass = Literal["unknown", "light", "medium", "heavy"]
AxisConvention = Literal["unknown", "legacy", "standard"]


class PartProfile(TypedDict):
    part_model: str
    load_class: LoadClass
    axis_convention: AxisConvention


def part_profile(details: dict[str, Any]) -> PartProfile:
    """Normalize legacy/partial part metadata without guessing a duty class."""
    raw = details.get("part_model")
    model = raw.strip() if isinstance(raw, str) else ""
    if model.casefold() in {"unknown", "n/a", "none", "null", "未知", "未登记", "不详", "-", "?"}:
        model = ""
    load = details.get("load_class", "unknown")
    convention = details.get("axis_convention", "unknown")
    return {
        "part_model": model,
        "load_class": load if load in ("light", "medium", "heavy") else "unknown",
        "axis_convention": convention if convention in ("legacy", "standard") else "unknown",
    }


def survival(observations: Iterable[tuple[float, str]], age: float | None) -> dict[str, Any]:
    """Estimate P(T > age + h | T > age) without extrapolating a censored tail."""
    failures: Counter[float] = Counter()
    censors: Counter[float] = Counter()
    for hours, outcome in observations:
        if hours <= 0 or not math.isfinite(hours):
            continue
        if outcome == "failure":
            failures[hours] += 1
        elif outcome in ("active", "preventive", "retired"):
            censors[hours] += 1
    out: dict[str, Any] = {
        "age_h": age, "median_h": None, "failed": failures.total(), "censored": censors.total(),
        "eligible": 0, "eligible_failures": 0, "minimum": MIN_SUPPORT,
        "min_failures": MIN_FAILURES, "horizons": [], "note": None,
    }
    if age is None or age < 0 or not math.isfinite(age):
        out.update(age_h=None, note="请先登记在用部件及累计运行小时。")
        return out

    times = sorted(t for t in failures.keys() | censors.keys() if t > age)
    at_risk = sum(failures[t] + censors[t] for t in times)
    events = sum(failures[t] for t in times)
    out.update(eligible=at_risk, eligible_failures=events)
    if at_risk < MIN_SUPPORT or events < MIN_FAILURES:
        out["note"] = (f"需要至少 {MIN_SUPPORT} 个观测超过当前时长的其他周期，"
                       f"其中至少 {MIN_FAILURES} 个确认失效。")
        return out

    probability = 1.0
    pending = list(HORIZONS_H)
    for t in times:
        if at_risk < MIN_AT_RISK:
            break
        h = t - age
        # At ties all censored observations are still at risk just before t.
        before = probability
        probability *= 1.0 - failures[t] / at_risk
        if probability <= .5 and out["median_h"] is None:
            out["median_h"] = round(h, 2)
        while pending and pending[0] <= h:
            horizon = pending.pop(0)
            out["horizons"].append({
                "hours": horizon, "at_risk": at_risk,
                "survival": round(probability if horizon == h else before, 4),
            })
        at_risk -= failures[t] + censors[t]
    if out["median_h"] is None:
        out["note"] = "在至少 3 个周期仍受观察的范围内，条件生存率尚未降到 50%。"
    return out


def drift(readings: Iterable[tuple[float, dict[str, Any]]],
          limits: dict[str, float]) -> list[dict[str, Any]]:
    """Compare three recent bucket medians to disjoint preceding buckets, per channel."""
    samples: dict[str, dict[int, dict[float, float]]] = {name: {} for name in MIN_SHIFT}
    for stamp, metrics in readings:
        for name, windows in samples.items():
            value = metrics.get(name)
            if value is None or type(value) not in (float, int) or not math.isfinite(value):
                continue
            magnitude = float(value if name == "temperature" else abs(value))
            windows.setdefault(int(stamp // BUCKET_S), {})[stamp] = magnitude

    result = []
    for name, buckets in samples.items():
        points = sorted(buckets)
        if not points:
            continue
        observed = points[-RECENT:]
        recent = [median(buckets[k].values()) for k in observed]
        limit = limits.get(name)
        reference = [
            median(buckets[k].values()) for k in points[:-RECENT]
            if limit is None or max(buckets[k].values()) < limit
        ][-REFERENCE_MAX:]
        row: dict[str, Any] = {
            "signal": name, "last": max(buckets[points[-1]]), "buckets": len(points),
            "reference_count": len(reference), "recent": median(recent), "baseline": None,
            "delta": None, "minimum_delta": None, "status": "unknown",
        }
        if len(reference) >= REFERENCE_MIN:
            base = median(reference)
            mad = median(abs(v - base) for v in reference)
            margin = max(MIN_SHIFT[name], 3 * 1.4826 * mad)
            row.update(baseline=base, minimum_delta=margin, delta=median(recent) - base,
                       status="drift" if min(recent) >= base + margin else "stable")
        result.append(row)
    return result


def recommendations(rows: list[dict[str, Any]], life: dict[str, Any], *,
                    labelled: bool, recent: bool, installed: bool) -> list[str]:
    suggestions = []
    if not installed:
        suggestions.append("先核对部件安装时间、序列号和累计运行小时。")
    if not labelled:
        suggestions.append("为采样补充工况标签，避免将负载变化当作部件退化。")
    if not recent:
        suggestions.append("当前工况缺少新鲜采样，请补采同工况数据后再判断。")
    if installed and labelled and recent:
        changed = {r["signal"] for r in rows if r["status"] == "drift"}
        if "temperature" in changed:
            suggestions.append("温度持续高于同工况基线，建议复核环境温度、散热和温度传感器。")
        if changed & {"current", "torque"}:
            suggestions.append("电流或扭矩持续升高，建议核对实际负载与传动阻力记录。")
    if life["median_h"] is not None and life["median_h"] <= 168:
        suggestions.append("同类样本剩余寿命中位数不超过 168 运行小时，建议人工复核检修排期。")
    if not rows or all(r["status"] == "unknown" for r in rows):
        suggestions.append("继续积累相同工况下的参考窗口，暂不判断退化。")
    return suggestions
