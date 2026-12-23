"""Repair statistics use only reviewed work in the requested tenant and source."""
import pytest
from fastapi.testclient import TestClient

from data_dog.service.app import create_app
from data_dog.storage.db import reset_engine
from data_dog.storage.migrations import upgrade_head

ROOT = "/v1/fleet"
STATS = ROOT + "/maintenance/stats"
ORDERS = ROOT + "/orders"


@pytest.fixture()
def api(tmp_path, monkeypatch):
    url = "sqlite:///" + (tmp_path / "repair.db").as_posix()
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    reset_engine()
    upgrade_head(url)
    try:
        with TestClient(create_app(), headers={"X-Tenant-Id": "alpha"}) as client:
            for tenant in ("alpha", "other"):
                profiles = [dict(serial="A", source=source, channel="file")
                            for source in ("simulation", "live")]
                assert client.post(ROOT + "/devices", headers={"X-Tenant-Id": tenant},
                                   json={"devices": profiles}).is_success
            yield client
    finally:
        reset_engine()


def ticket(api, source="simulation"):
    r = api.post(ORDERS, json={"device_id": f"fleet.{source}.A", "component": "motor",
                              "title": "inspect", "owner": "operator"})
    return r.json()["order"]


def transition(api, order, action, **fields):
    response = api.post(ORDERS + "/" + order["id"], json=dict(action=action, note="checked",
                                                               revision=order["revision"], **fields))
    assert response.is_success, response.text
    return response.json()["order"]


def stats(api, source="simulation"):
    r = api.get(STATS, params={"source": source})
    assert r.is_success, r.text
    return r.json()


def test_final_review_overrides_returned_values_and_keeps_history(api):
    first = transition(api, ticket(api), "repair", repair_cost_fen=500,
                       repair_minutes=20, failure_hours=80, interval_hours=10)
    assert stats(api)["closed"] == 0
    returned = transition(api, first, "return")
    assert stats(api)["total_fen"] is None
    final = transition(api, returned, "repair", repair_cost_fen=1099, repair_minutes=45,
                       failure_hours=120, interval_hours=100)
    saved = transition(api, final, "pass")
    assert [h["repair_cost_fen"] for h in saved["history"] if h["action"] == "repair"] == [500, 1099]
    assert saved["repair_cost_fen"] == 1099
    result = stats(api)
    assert (result["closed"], result["priced"], result["total_fen"]) == (1, 1, 1099)
    assert result["mttr_minutes"] == 45 and result["mtbf_hours"] == 100
    assert stats(api, "live")["closed"] == 0
    api.headers["X-Tenant-Id"] = "other"
    assert stats(api)["closed"] == 0


def test_zero_cost_unknown_samples_and_preventive_repairs(api):
    assert api.get(STATS).status_code == 422
    assert api.get(STATS, params={"source": "all"}).status_code == 422
    for data in (dict(failure_hours=10), dict(repair_minutes=300, repair_cost_fen=0), {}):
        transition(api, transition(api, ticket(api), "repair", **data), "pass")
    initial = stats(api)
    assert initial["closed"] == 3 and initial["priced"] == 1 and initial["total_fen"] == 0
    assert initial["mttr_minutes"] is None and initial["mtbf_hours"] is None
    for i in (1, 2):
        repaired = transition(api, ticket(api), "repair", repair_minutes=i * 10,
                              interval_hours=i * 24.5, repair_cost_fen=i)
        transition(api, repaired, "pass")
    result = stats(api)
    assert result["total_fen"] == 3 and result["mttr_minutes"] == 15
    assert result["mtbf_hours"] == 36.75 and result["failures"] == 3
    assert result["timed"] == result["intervals"] == 2


def test_only_repair_accepts_valid_measurements(api):
    order = ticket(api)
    for invalid in (dict(repair_cost_fen=-1), dict(repair_cost_fen=.5),
                    dict(repair_cost_fen=True), dict(repair_minutes=0),
                    dict(interval_hours=-5), dict(interval_hours=True)):
        response = api.post(ORDERS + "/" + order["id"], json={
            "action": "repair", "revision": 1, "note": "check", **invalid})
        assert response.status_code == 422
    review = transition(api, order, "repair", repair_cost_fen=150)
    assert api.post(ORDERS + "/" + order["id"], json={
        "action": "pass", "revision": review["revision"], "note": "x",
        "repair_cost_fen": 10}).status_code == 422
    returned = transition(api, review, "return")
    transition(api, transition(api, returned, "repair"), "pass")
    assert stats(api)["total_fen"] is None
