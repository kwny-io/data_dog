"""Rollout plans operate on mocked Kubernetes objects only."""
import json
import shutil
import subprocess

import pytest
import yaml

from data_dog.fleet_release import main, release_info

ARGS = ["--context", "lab", "--namespace", "site", "--workload", "statefulset/demo-fleet",
        "--tenant", "alpha"]
OLD = "registry:5000/data-dog:r1"
NEW = "registry:5000/data-dog:r2"


def manifest():
    return {
        "metadata": {"name": "demo-fleet", "namespace": "site", "uid": "abc", "generation": 5,
                     "resourceVersion": "218",
                     "labels": {"app.kubernetes.io/component": "fleet"}},
        "spec": {"template": {"spec": {"containers": [
            {"name": "other", "image": "monitor:1"},
            {"name": "fleet", "image": OLD, "args": ["--tenant", "alpha"],
             "env": [{"name": "DD_FLEET_IMAGE", "value": OLD}]}]}}},
    }


@pytest.fixture()
def cluster(monkeypatch):
    obj, calls = manifest(), []

    def run(argv, **kw):
        assert argv[:5] == ["kubectl", "--context", "lab", "--namespace", "site"]
        assert not kw.get("shell")
        calls.append(argv[5:])
        if argv[5] == "patch":
            assert "private-data" not in str(argv)
            obj["spec"]["template"]["spec"]["containers"][1]["image"] = NEW
            obj["spec"]["template"]["spec"]["containers"][1]["env"][0]["value"] = NEW
            obj["metadata"]["generation"] += 1
        return subprocess.CompletedProcess(argv, 0, json.dumps(obj), "")

    monkeypatch.setattr(subprocess, "run", run)
    return obj, calls


def test_preview_and_guarded_image_only_rollout(cluster, capsys):
    obj, calls = cluster
    obj["metadata"]["annotations"] = {"other": "private-data"}
    args = [*ARGS, "--tag", "r2"]
    assert main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["current"] == OLD and preview["target"] == NEW
    assert [c[0] for c in calls] == ["get"]
    assert main([*args, "--confirm", preview["confirmation"]]) == 0
    assert [c[0] for c in calls] == ["get", "get", "patch", "rollout", "get"]
    patch = json.loads(calls[2][calls[2].index("-p") + 1])
    ops = {(item["op"], item["path"]): item["value"] for item in patch}
    assert ops["test", "/metadata/uid"] == "abc"
    assert ops["test", "/metadata/generation"] == 5
    assert ops["test", "/spec/template/spec/containers/1/image"] == OLD
    assert ops["replace", "/spec/template/spec/containers/1/image"] == NEW
    assert ops["replace", "/spec/template/spec/containers/1/env/0/value"] == NEW
    assert not any("/containers/0" in p["path"] for p in patch)
    assert "rollout" in calls[-2] and "status" in calls[-2]
    obj["spec"]["template"]["spec"]["containers"][1]["image"] = OLD
    obj["spec"]["template"]["spec"]["containers"][1]["env"][0]["value"] = OLD
    obj["metadata"]["generation"] += 1
    assert main([*args, "--confirm", preview["confirmation"]]) != 0
    assert sum(c[0] == "patch" for c in calls) == 1


def test_rollback_requires_recorded_image_in_same_repository(cluster, capsys):
    obj, calls = cluster
    args = [*ARGS, "--rollback"]
    assert main(args) != 0
    obj["metadata"]["annotations"] = {"data-dog.io/previous-fleet-image": "another/image:r2"}
    assert main(args) != 0
    obj["metadata"]["annotations"]["data-dog.io/previous-fleet-image"] = NEW
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["target"] == NEW
    assert all(call[0] == "get" for call in calls)


def test_no_annotation_payload_is_forwarded_when_patching(cluster, capsys):
    obj, calls = cluster
    obj["metadata"]["resourceVersion"] = "218"
    args = [*ARGS, "--tag", "r2"]
    assert main(args) == 0
    confirmation = json.loads(capsys.readouterr().out)["confirmation"]
    assert main([*args, "--confirm", confirmation]) == 0
    items = json.loads(calls[2][calls[2].index("-p") + 1])
    assert {"op": "test", "path": "/metadata/resourceVersion", "value": "218"} in items
    assert any(i["path"] == "/metadata/annotations/data-dog.io~1previous-fleet-image"
               and i["value"] == OLD for i in items)


def test_refuses_wrong_tenant_and_unrelated_workload(cluster):
    obj, calls = cluster
    args = [*ARGS, "--tag", "r2", "--confirm", "bad"]
    assert main(args) != 0
    obj["spec"]["template"]["spec"]["containers"][1]["args"][-1] = "beta"
    assert main(args[:-2]) != 0
    obj["metadata"]["labels"].clear()
    assert main(args[:-2]) != 0
    assert not any(c[0] == "patch" for c in calls)


def test_release_heartbeat_is_bounded_and_has_no_credentials(monkeypatch):
    monkeypatch.setenv("DD_FLEET_IMAGE", NEW)
    assert release_info()["collector_image"] == NEW
    assert release_info()["collector_version"]
    monkeypatch.setenv("DD_FLEET_IMAGE", "https://name:secret@example.invalid/r")
    assert not release_info()["collector_image"]


@pytest.mark.skipif(not shutil.which("helm"), reason="requires Helm")
@pytest.mark.parametrize("persistent", ["true", "false"])
def test_helm_pins_collector_without_changing_api(persistent):
    args = ["helm", "template", "demo", "helm/data-dog",
            "--set", "fleet.enabled=true,fleet.tenant=alpha,fleet.mqttPrefix=alpha/",
            "--set", "secret.existingSecret=shared,config.DD_STATE_BACKEND=postgres",
            "--set", f"fleet.spool.persistent={persistent},fleet.imageTag=r2,image.tag=r1"]
    result = subprocess.run(args, capture_output=True, encoding="utf-8", check=True)
    pods = [doc for doc in yaml.safe_load_all(result.stdout)
            if doc and doc["kind"] in ("StatefulSet", "Deployment")]
    workload = next(p for p in pods if p["metadata"]["name"].endswith("-fleet"))
    assert workload["kind"] == ("StatefulSet" if persistent == "true" else "Deployment")
    assert workload["spec"]["revisionHistoryLimit"] >= 2
    container = workload["spec"]["template"]["spec"]["containers"][0]
    assert container["image"].endswith(":r2")
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["DD_FLEET_IMAGE"] == container["image"]
    assert any(p["spec"]["template"]["spec"]["containers"][0]["image"].endswith(":r1")
               for p in pods if p is not workload)
