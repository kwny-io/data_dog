"""Preview, apply or reverse one fleet collector image change via the operator's kubectl."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from typing import Any

from . import __version__

_PREVIOUS = "data-dog.io/previous-fleet-image"
_TAG = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}"
_IMAGE = re.compile(r"(?P<repo>[a-z0-9.-]+(?::[0-9]+)?(?:/[a-z0-9._-]+)*):(?P<tag>" + _TAG + r")")
_CONTAINER = "/spec/template/spec/containers/"


def release_info() -> dict[str, str]:
    image = os.environ.get("DD_FLEET_IMAGE", "")
    return {"collector_version": __version__,
            "collector_image": image if len(image) <= 512 and _IMAGE.fullmatch(image) else ""}


def _plan(obj: dict[str, Any], args: argparse.Namespace) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    meta, template = obj["metadata"], obj["spec"]["template"]
    if (meta.get("labels", {}).get("app.kubernetes.io/component") != "fleet"
            or meta["namespace"] != args.namespace or meta["name"] != args.workload.split("/")[1]):
        raise ValueError("工作负载不是指定的采集器")
    candidates = [(i, c) for i, c in enumerate(template["spec"]["containers"]) if c["name"] == "fleet"]
    if len(candidates) != 1:
        raise ValueError("找不到唯一的 fleet 容器")
    index, container = candidates[0]
    if container.get("args") != ["--tenant", args.tenant]:
        raise ValueError("采集器租户与命令不匹配")
    current = container["image"]
    match = _IMAGE.fullmatch(current)
    if not match or match["tag"] == "latest":
        raise ValueError("请先通过 Helm 固定明确的采集器镜像标签")
    annotations = meta.get("annotations") or {}
    target = annotations.get(_PREVIOUS, "") if args.rollback else match["repo"] + ":" + args.tag
    alternative = _IMAGE.fullmatch(target)
    if (not alternative or alternative["repo"] != match["repo"] or alternative["tag"] == "latest"
            or current == target or len(target) > 512):
        raise ValueError("目标镜像缺失、仓库不一致或没有可执行的版本变化")
    env = container.get("env", [])
    positions = [i for i, e in enumerate(env) if e["name"] == "DD_FLEET_IMAGE"]
    if len(positions) != 1 or env[positions[0]].get("value") != current:
        raise ValueError("镜像心跳配置缺失或不一致，请先同步 Helm 配置")
    base = _CONTAINER + str(index)
    patch = [
        {"op": "test", "path": "/metadata/resourceVersion", "value": meta["resourceVersion"]},
        {"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
        {"op": "test", "path": "/metadata/generation", "value": meta["generation"]},
        {"op": "test", "path": base + "/image", "value": current},
    ]
    if not annotations:
        patch.append({"op": "add", "path": "/metadata/annotations", "value": {}})
    patch.extend([
        {"op": "add", "path": "/metadata/annotations/" + _PREVIOUS.replace("/", "~1"), "value": current},
        {"op": "replace", "path": base + "/image", "value": target},
        {"op": "replace", "path": base + f"/env/{positions[0]}/value", "value": target},
    ])
    plan = {"context": args.context, "namespace": args.namespace, "workload": args.workload,
            "tenant": args.tenant, "current": current, "target": target,
            "generation": meta["generation"], "uid": meta["uid"],
            "action": "rollback" if args.rollback else "upgrade"}
    plan["confirmation"] = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()[:16]
    return plan, patch


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("context", "namespace", "workload", "tenant"):
        parser.add_argument("--" + field, required=True)
    change = parser.add_mutually_exclusive_group(required=True)
    change.add_argument("--tag")
    change.add_argument("--rollback", action="store_true")
    parser.add_argument("--confirm", help="预览返回的 confirmation，默认仅预览")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"(?:deployment|statefulset)/[a-z0-9][a-z0-9.-]*-fleet", args.workload):
        parser.error("工作负载格式应为 deployment/<名称>-fleet 或 statefulset/<名称>-fleet")
    if not all(v and not v.startswith("-") for v in (args.context, args.namespace, args.tenant)):
        parser.error("需明确指定集群、命名空间与租户")
    if args.tag is not None and not re.fullmatch(_TAG, args.tag):
        parser.error("无效的镜像标签")
    prefix = ["kubectl", "--context", args.context, "--namespace", args.namespace]

    def kubectl(*parts: str, timeout: int = 30) -> str:
        res = subprocess.run([*prefix, *parts], capture_output=True, encoding="utf-8",
                             check=True, timeout=timeout)
        return res.stdout

    stage = "读取配置"
    try:
        obj = json.loads(kubectl("get", args.workload, "-o", "json"))
        plan, patch = _plan(obj, args)
        if args.confirm is None:
            print(json.dumps(plan, ensure_ascii=False))
            return 0
        if args.confirm != plan["confirmation"]:
            raise ValueError("确认码不匹配或工作负载已更新，请重新预览")
        stage = "提交镜像更新"
        kubectl("patch", args.workload, "--type=json", "-p", json.dumps(patch))
        stage = "等待滚动部署"
        kubectl("rollout", "status", args.workload, "--timeout=180s", timeout=190)
        stage = "核对部署结果"
        after = json.loads(kubectl("get", args.workload, "-o", "json"))
        containers = after["spec"]["template"]["spec"]["containers"]
        if (after["metadata"]["uid"] != plan["uid"]
                or [c["image"] for c in containers if c["name"] == "fleet"] != [plan["target"]]):
            raise ValueError("部署期间工作负载发生变化")
        print(json.dumps({**plan, "status": "rollout_complete"}, ensure_ascii=False))
        return 0
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        # kubectl arguments and API responses may contain deployment metadata.
        detail = str(exc) if type(exc) is ValueError else type(exc).__name__
        print(f"{stage}失败（{detail}），请核对当前镜像与节点心跳。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
