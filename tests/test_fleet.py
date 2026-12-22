"""Isolated fleet integration checks. No network or hardware required."""
import json
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from data_dog.alerting.outbox import make_device_ref
from data_dog.fleet_worker import Collector, low_state
from data_dog.maintenance import lifetime
from data_dog.service.app import create_app
from data_dog.service.fleet import claim, ingest
from data_dog.storage import repository as repo
from data_dog.storage.db import reset_engine, session_scope
from data_dog.storage.migrations import upgrade_head
from data_dog.stream.base import QueueSource, StreamMessage

root = "/v1/fleet"
key = "fleet.simulation.A"
part = "joint_motor.front_left_hip"
profile = dict(serial="A", source="simulation", channel="file", enabled=True, torque=6)
headers = {"X-Device-Sn": key}


@pytest.fixture()
def api(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'fleet.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    reset_engine()
    upgrade_head(url)
    with TestClient(create_app(), headers={"X-Tenant-Id": "local"}) as client:
        response = client.post(root+"/devices", json={"devices": [profile, dict(profile, source="live")]})
        assert response.status_code == 200, response.text
        yield client
    reset_engine()


def event(i):
    stamp = f"2026-10-01T10:00:{i:02d}Z"
    return dict(event_id=str(i), device_sn="A", vendor="unitree", model="go2",
                protocol_version="motor-log-v2", firmware="3.2.1", sequence=i, occurred_at=stamp,
                received_at=stamp, component_hint=part,
                payload_inline=json.dumps({"temperature": 92+i, "torque": -8, "q": .2}))


@pytest.mark.parametrize("event_id,payload", [
    ("arbitrary", {"simulation": True}),
    ("sim1-serial-recipe-3", {"operating_condition": "sim_walk"}),
    ("joint_motor.front_left_hip-0", {"operating_condition": "sim_walk"}),
])
def test_same_serial_live_device_rejects_generated_logs_atomically(api, event_id, payload):
    live = "fleet.live.A"
    marked = dict(event(1), event_id=event_id,
                  payload_inline=json.dumps({"temperature": 52, **payload}))
    result = api.post(root + "/collect", headers={"X-Device-Sn": live},
                      json={"events": [event(0), marked]})
    assert result.status_code == 422 and "仿真" in result.text
    assert not api.get(root + "/devices/" + live + "/history").json()["items"]
    assert api.post(root + "/collect", headers=headers, json={"events": [marked]}).is_success


def test_browser_scenario_through_fleet_history_and_risk(api, tmp_path):
    """Run the actual browser generator against the API on an isolated database."""
    web = Path(__file__).resolve().parents[1] / "web"
    if not shutil.which("node") or not (web / "node_modules/typescript").is_dir():
        pytest.skip("requires Node and installed web dependencies")
    spec = dict(profile, serial="SIM-TOUR", firmware="3.2.1", temperature=95,
                current=15, torque=20, revision=0)
    preview = api.post(root + "/setup/check", json=spec).json()
    assert preview["state"] == "configured"
    simulation = preview["id"]
    assert api.get(root + "/devices", params={"device_id": simulation}).json()["total"] == 0
    registered = api.post(root + "/devices", json={"devices": [spec, dict(spec, source="live")]})
    assert registered.json()["items"][0]["revision"] == 1
    assert api.post(root + "/devices", json={"devices": [spec]}).status_code == 409
    upload = {"X-Device-Sn": simulation}
    js = """
      const ts = require('typescript'), fs = require('fs'), path = require('path');
      for (const name of ['telemetry-replay', 'fault-scenario']) {
        const file = name + '.ts';
        const src = fs.readFileSync('lib/' + file, 'utf8');
        const out = ts.transpileModule(src, {fileName: file, compilerOptions: {
          module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022
        }}).outputText;
        fs.writeFileSync(path.join(process.argv[1], name + '.js'), out);
      }
      const {createScenario} = require(path.join(process.argv[1], 'fault-scenario.js'));
      const run = createScenario({serial:'SIM-TOUR',source:'simulation',channel:'file',firmware:'3.2.1'},
        {fullBody:true, mode:'friction', part:'joint_motor.front_left_knee', condition:'sim_walk',
         start:Date.now()-120000, normalMinutes:1, injectionMinutes:1, seconds:5, seed:17, strength:100});
      process.stdout.write(JSON.stringify(run.rows.map(r => JSON.parse(r.raw))));
    """
    output = subprocess.run(["node", "-e", js, str(tmp_path)], cwd=web, capture_output=True,
                            text=True, check=True, timeout=40)
    rows = json.loads(output.stdout)
    assert len(rows) == 288
    for i in range(0, len(rows), 96):
        batch = {"events": rows[i:i+96]}
        reply = api.post(root + "/collect", headers=upload, json=batch)
        assert reply.is_success and reply.json()["accepted"] == 96, reply.text
    assert api.post(root + "/collect", headers=upload, json=batch).json()["duplicates"] == 96
    path = root + "/devices/" + simulation
    check = api.get(path + "/connection").json()
    assert check["state"] == "imported" and len(check["samples"]) == 12
    history = api.get(path + "/history", params={"limit": 12}).json()["items"]
    assert len({r["component_ref"] for r in history}) == 12
    assert all({"q", "roll", "pitch", "yaw"} <= set(r["metrics"]) for r in history)
    devices = api.get(root + "/monitor", params={"source": "simulation"}).json()["items"]
    monitor = next(d["monitor"] for d in devices if d["device"]["id"] == simulation)
    assert monitor["quality"]["coverage"] == 100 and monitor["quality"]["replayed"]
    assert not monitor["quality"]["fresh"] and monitor["score"] is not None
    risks = api.get(root + "/monitor/risks?source=simulation").json()["items"]
    assert len(risks) == 1 and risks[0]["replay"] > 0 and risks[0]["live"] == 0
    assert {row["component"] for row in risks[0]["clues"]} == {"joint_motor.front_left_knee"}
    assert not api.get(root + "/monitor/risks?source=live").json()["items"]
    assert api.post(root + "/collect", headers={"X-Device-Sn": "fleet.live.SIM-TOUR"},
                    json=batch).status_code == 422


def test_single_joint_simulation_carries_axis_convention(api):
    knee = "joint_motor.front_left_knee"
    single = dict(event(0), component_hint=knee, payload_inline=json.dumps({
        "temperature": 50, "operating_condition": "sim_walk", "axis_convention": "standard"}))
    assert api.post(root + "/collect", headers=headers, json={"events": [single]}).is_success
    path = root + "/devices/" + key
    assert api.get(path + "/benchmarks").json()["axes"] == [knee]
    invalid = dict(event(1), payload_inline=json.dumps({"temperature": 50, "axis_convention": "other"}))
    assert api.post(root + "/collect", headers=headers, json={"events": [invalid]}).status_code == 422


def test_first_batch_monitor_replay_and_warning_order(api):
    data = api.post(root + "/collect", headers=headers, json={"events": [event(4)]})
    assert data.status_code == 200, data.text
    assert data.json()["warnings_created"] == 2
    assert api.get(root + "/overview").json()["unread"] == 2
    warning = api.get(root + "/warnings").json()["items"][0]
    path = root + "/warnings/" + warning["id"]
    body = {"note": "inspect motor", "peak_event": "obsolete"}
    assert api.post(path + "/order", json=body).status_code == 409
    body["peak_event"] = warning["peak_event"]
    order = api.post(path + "/order", json=body).json()["order"]
    assert order["history"][-1]["warning_id"] == warning["id"]
    assert api.post(path + "/order", json=body).status_code == 409
    assert api.get(root + "/orders", params={"order_id": order["id"]}).json()["items"] == [order]
    assert api.get(path + "/review").json()["blocked"]
    assert api.get(root + "/overview").json()["unread"] == 1
    assert api.get(path + "/review", headers={"X-Tenant-Id": "foreign"}).status_code == 404


def test_label_without_alert_and_cycle_replacement(api):
    from datetime import datetime

    start = datetime.fromisoformat(event(0)["occurred_at"].replace("Z", "+00:00")).timestamp()
    sample = dict(event(0), payload_inline=json.dumps({"temperature": 42, "operating_condition": "walk"}))
    assert api.post(root + "/collect", headers=headers, json={"events": [sample]}).is_success
    path = root + "/devices/" + key
    label = dict(component=part, started=start, ended=start + 1, kind="fault", note="field record")
    assert api.post(path + "/labels", json=label).is_success
    assert api.post(path + "/labels", json=label).status_code == 409
    report = api.get(path + "/evaluation", params={"export": True}).json()
    assert report["rule"]["fn"] == 1 and report["paired"] == 0
    assert report["items"][0]["ai"] is None and report["runs"]["mean_usd"] is None
    install = dict(component=part, hours=0, serial="first", at=start)
    cycle = api.post(path + "/cycles", json=install).json()["cycle"]
    change = dict(action="preventive", revision=1, replacement="second", note="planned",
                  hours=10, at=start + 36000)
    result = api.post(path + "/cycles/" + cycle["id"], json=change).json()
    assert result["replacement"]["id"] == result["cycle"]["next_cycle_id"]
    assert result["replacement"]["hours"] == 0
    life = api.get(path + "/prognostics").json()["result"]["life"]
    assert life["censored"] == 1 and life["failed"] == 0 and life["median_h"] is None


def test_ingest_replay_and_plan(api):
    for batch in ([event(i) for i in range(6)], [event(6)]):
        output = api.post(root+"/collect", headers=headers, json={"events": batch})
        assert output.status_code == 200, output.text
        assert output.json()["accepted"] == len(batch)
    assert api.post(root+"/collect", headers=headers, json={"events": batch}).json()["duplicates"] == 1
    bad = dict(event(7), device_sn="B")
    assert api.post(root+"/collect", headers=headers, json={"events": [bad]}).status_code == 422
    path = root+"/devices/"+key
    first = api.get(path+"/history", params={"limit": 4}).json()
    assert len(first["items"]) == 4 and first["items"][0]["metrics"]["q"] == .2
    assert first["health"][0]["combined"] and first["health"][0]["level"] == "urgent"
    older = api.get(path+"/history", params={"before": first["before"]}).json()
    assert len(older["items"]) == 3 and older["before"] is None
    assert len(api.get(path+"/history", params={"start": "2026-10-01T18:00:06+08:00"}).json()["items"]) == 1
    assert not api.get(root+"/devices/fleet.live.A/history").json()["items"]
    assert api.get(path+"/history", headers={"X-Tenant-Id": "other"}).status_code == 404
    plan = api.post(path+"/plan").json()["items"]
    assert plan[0]["urgent"] and plan == api.post(path+"/plan").json()["items"]
    assert api.get(root+"/overview").json()["pending"] == 1


def test_reviewed_dispatch_requires_live_fresh_evidence_and_one_confirmation(api, monkeypatch):
    from datetime import datetime, timezone

    from data_dog.service.routes import fleet_response

    sent = []

    def record(tenant, event_id):
        sent.append((tenant, event_id))
        return {"dispatched": True}

    monkeypatch.setattr(fleet_response, "notify_alert", record)
    monkeypatch.setattr(fleet_response.settings, "notify_enabled", lambda: True)
    live = "fleet.live.A"
    spec = dict(profile, source="live", channel="http", revision=1)
    assert api.post(root + "/devices", json={"devices": [spec]}).is_success
    now = datetime.now(timezone.utc).isoformat()
    e = dict(event(4), occurred_at=now, received_at=now)
    assert api.post(root + "/collect", headers={"X-Device-Sn": live}, json={"events": [e]}).is_success
    warning = api.get(root + "/warnings", params={"source": "live"}).json()["items"][0]
    path = root + "/warnings/" + warning["id"]
    with session_scope(tenant_id="local") as s:
        repo.save_alert(s, dict(event_id="alert", state="confirmed", component_ref=part,
                               detected_at=now, device_ref=make_device_ref(live)), tenant_id="local")
    option = api.get(path + "/review").json()["options"][0]
    link = dict(event_id="alert", alert_revision=option["revision"], peak_event=warning["peak_event"])
    order = api.post(path + "/order", json={**link, "note": "same event"}).json()["order"]
    request = dict(link, order_id=order["id"], confirm=True)
    for change in ({"confirm": False}, {"confirm": "true"}, {"peak_event": "stale"},
                   {"order_id": "wrong"}, {"alert_revision": -1}):
        assert api.post(path + "/notify", json={**request, **change}).status_code in (409, 422)
    assert not sent
    assert api.post(path + "/notify", json=request).json()["dispatched"]
    assert api.post(path + "/notify", json=request).status_code == 409
    assert sent == [("local", "alert")]


def test_atomic_configuration(api):
    response = api.post(root+"/devices", json={"devices": [dict(profile, serial="B"), profile]})
    assert response.status_code == 409
    assert api.get(root+"/devices").json()["total"] == 2
    update = dict(profile, revision=1, enabled=False)
    assert api.post(root+"/devices", json={"devices": [update]}).json()["items"][0]["revision"] == 2
    assert api.post(root+"/collect", headers=headers, json={"events": [event(0)]}).status_code == 409


def test_work_order_and_lifetime(api):
    with session_scope(tenant_id="local") as s:
        repo.save_alert(s, dict(event_id="alert", state="confirmed", component_ref=part,
                               device_ref=make_device_ref(key)), tenant_id="local")
    payload = dict(device_id="ignored", component=part, event_id="alert", title="repair")
    path = root+"/orders"
    order = api.post(path, json=payload).json()["order"]
    assert order["device_id"] == key == api.post(path, json=payload).json()["order"]["device_id"]
    assert api.post("/v1/feedback", json={"event_id": "alert", "kind": "repaired"}).status_code == 409
    for action in ("assign", "repair", "return", "repair", "pass"):
        body = dict(action=action, revision=order["revision"], note="check", owner="tech")
        if action == "repair":
            body["failure_hours"] = 210
        uri = path+"/"+order["id"]
        result = api.post(uri, json=body)
        assert result.status_code == 200, result.text
        order = result.json()["order"]
        assert api.post(uri, json=body).status_code == 409
    assert order["state"] == "closed" and len(order["history"]) == 6
    with session_scope(tenant_id="local") as s:
        assert repo.get_alert(s, "alert", tenant_id="local")["state"] == "closed"
    for k, n in [(key, 1), ("fleet.live.A", 0)]:
        life = api.get(root+"/devices/"+k+"/lifetime", params={"component": part, "age": 100}).json()
        assert life["eligible"] == n and life["median_h"] is None
    result = lifetime([10, 80, 90, 100, 110, 120, 130], 50)
    assert result["eligible"] == 6 and result["median_h"] == 55 and result["mae_h"] == 30


def test_collectors_and_takeover(api, monkeypatch):
    monkeypatch.setenv("DD_FLEET_DDS_DEVICE", key)
    config = dict(profile, revision=1, channel="dds")
    api.post(root+"/devices", json={"devices": [config]}).raise_for_status()
    monkeypatch.setattr(Collector, "open", lambda self, spec: QueueSource())
    first, second = Collector("local", "node1"), Collector("local", "node2")
    first.sync()
    second.sync()
    assert key in first.sources and not second.sources
    frame = SimpleNamespace(imu_state=SimpleNamespace(rpy=[.1, .2, .3]), tick=2,
                            motor_state=[SimpleNamespace(temperature=60+i, tau_est=i, q=.2)
                                         for i in range(12)])
    messages = low_state(frame, "3.2.1", "2026-12-01T00:00:00Z")
    assert len(messages) == 12
    for message in messages:
        first.sources[key][1].push(StreamMessage(message, None))
    first.consume()
    assert first.accepted == 12, first.errors
    assert len(api.get(root+"/nodes").json()["items"]) == 2
    with session_scope(tenant_id="local") as s:
        assert claim(s, "local", key, "node2", 2, time.time()+31)
    second.sync()
    assert key in second.sources
    with session_scope(tenant_id="local") as s, pytest.raises(Exception, match="租约"):
        ingest(s, "local", key, messages, auth={}, node="node1", revision=2)
    first.sync()
    assert not first.sources
