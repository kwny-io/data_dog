"""The scheduled rollup purge is opt-in and binds every deletion parameter."""
import shutil
import subprocess

import pytest
import yaml

pytestmark = pytest.mark.skipif(not shutil.which("helm"), reason="requires Helm")


def render(*options):
    cmd = ["helm", "template", "demo", "helm/data-dog", "--set",
           "secret.existingSecret=shared,config.DD_STATE_BACKEND=postgres"]
    for opt in options:
        cmd.extend(["--set", "fleetRetention." + opt])
    return subprocess.run(cmd, capture_output=True, encoding="utf-8")


def job(*options):
    result = render(*options)
    assert result.returncode == 0, result.stderr
    return next((d["spec"] for d in yaml.safe_load_all(result.stdout) if d
                 and d["kind"] == "CronJob" and d["metadata"]["name"].endswith("-fleet-retention")), None)


def test_preview_by_default_and_confirm_exact_parameters():
    assert job() is None
    scope = ["enabled=true", "tenant=alpha", "source=simulation"]
    preview = job(*scope)
    assert preview["concurrencyPolicy"] == "Forbid"
    template = preview["jobTemplate"]["spec"]
    assert template["backoffLimit"] == 0
    container = template["template"]["spec"]["containers"][0]
    assert container["command"][-1] == "data_dog.fleet_retention"
    assert "--apply" not in container["args"]
    assert render(*scope, "apply=true").returncode != 0
    assert render(*scope, "apply=true", "confirm=alpha:live:30:200:5").returncode != 0
    active = job(*scope, "apply=true", "confirm=alpha:simulation:30:200:5")
    args = active["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["args"]
    assert args[-3:] == ["--apply", "--confirm", "alpha:simulation:30:200:5"]
    assert render("enabled=true", "tenant=alpha").returncode != 0
