"""Use synthetic work orders and an isolated database to check case boundaries."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from data_dog.service.routes.fleet_cases import router
from data_dog.storage.db import init_db, reset_engine, session_scope
from data_dog.storage.models import FleetDevice, WorkOrderRow

ROOT = "/v1/fleet"
CASES = ROOT + "/repair-cases"
PART = "joint_motor.front_left_hip"


def history(signal="temperature"):
    return [{"action": "warning", "signal": signal, "note": "old symptom"},
            {"action": "repair", "note": "rejected fix"},
            {"action": "return", "note": "failed check"},
            {"action": "repair", "note": "清理散热口"},
            {"action": "pass", "note": "温度复检正常", "at": 120}]


@pytest.fixture()
def api(tmp_path, monkeypatch):
    url = "sqlite:///" + (tmp_path / "cases.db").as_posix()
    monkeypatch.setenv("DD_DATABASE_URL", url)
    reset_engine()
    init_db(url)
    app = FastAPI()
    app.include_router(router)
    try:
        for tenant in ("alpha", "beta"):
            with session_scope(tenant_id=tenant) as s:
                for dev in ("simulation.A", "simulation.B", "live.A"):
                    source, serial = dev.split(".")
                    s.add(FleetDevice(tenant_id=tenant, device_id="fleet." + dev, serial=serial,
                                      source=source, channel="file", config={}))

                def order(oid, dev="simulation.A", steps=None, at=120, part=PART, state="closed",
                          tenant=tenant):
                    s.add(WorkOrderRow(tenant_id=tenant, order_id=oid, device_id="fleet." + dev,
                                       component=part, state=state, updated=at, details={
                                           "title": tenant + " " + oid, "notice": {"token": "private"},
                                           "history": history() if steps is None else steps}))

                order("first")
                order("second", "simulation.B", at=130)
                order("different", steps=history("current"), at=140)
                order("other", at=150, part="joint_motor.front_right_hip")
                order("invalid", steps=history()[:-1])
                order("returned", steps=history()[:3] + history()[-1:])
                order("untagged", "missing.A")
                order("live", "live.A")
                order("target", steps=history()[:1], state="open")
                if tenant == "beta":
                    order("foreign", at=555)
        with TestClient(app, headers={"X-Tenant-Id": "alpha"}) as client:
            yield client
    finally:
        reset_engine()


def test_verified_only_scoped_search_and_paging(api):
    page = api.get(CASES, params={"source": "simulation", "q": "散热", "limit": 2})
    assert page.status_code == 200
    assert "private" not in page.text and "rejected fix" not in page.text and "beta" not in page.text
    result = page.json()
    assert result["total"] == 4
    assert [r["id"] for r in result["items"]] == ["other", "different"]
    assert result["items"][0]["repair"] == "清理散热口"
    assert result["items"][0]["review"] == "温度复检正常"
    more = api.get(CASES + "?source=simulation&offset=2").json()
    assert [r["id"] for r in more["items"]] == ["second", "first"]
    assert api.get(CASES + "?source=simulation&q=rejected").json()["total"] == 0
    assert api.get(CASES + "?source=live").json()["total"] == 1
    assert api.get(CASES + "?source=all").status_code == 422


def test_recommendations_use_target_scope_and_rank_by_matching_evidence(api):
    path = ROOT + "/orders/{}/similar-repairs"
    data = api.get(path.format("target"), params={"source": "live"}).json()
    assert data["source"] == "simulation"
    assert [r["id"] for r in data["items"]] == ["first", "second", "different"]
    assert data["items"][0]["same_device"] and data["items"][0]["matched"] == ["temperature"]
    assert data["items"][-1]["matched"] == []
    assert api.get(path.format("live")).json()["items"] == []
    for oid in ("foreign", "untagged"):
        assert api.get(path.format(oid)).status_code == 404
