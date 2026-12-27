"""Read-only admin views with trusted test identities and a private SQLite database."""
from datetime import datetime
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from data_dog.service.routes.admin_reports import router
from data_dog.storage.db import Base, get_engine, session_scope
from data_dog.storage.models import AlertRow, AuditLogRow, FleetDevice, FleetWarning, WorkOrderRow

AUDIT, REPORTS = "/v1/admin/audit", "/v1/admin/reports"
START = datetime.fromisoformat("2024-02-29T00:00:00+08:00").timestamp()


@pytest.fixture
def admin():
    return {"username": "manager", "role": "admin", "tenant": "site"}


@pytest.fixture
def api(monkeypatch, admin):
    # A unique in-memory database shared only by this test and its TestClient threads.
    monkeypatch.setenv("DD_DATABASE_URL", f"sqlite:///file:{uuid4().hex}?mode=memory&cache=shared&uri=true")
    models = (AuditLogRow, FleetDevice, FleetWarning, AlertRow, WorkOrderRow)
    Base.metadata.create_all(get_engine(), tables=[m.__table__ for m in models])
    app = FastAPI()

    @app.middleware("http")
    async def identity(request, call_next):
        if admin:
            request.state.admin = admin
        return await call_next(request)

    app.include_router(router)
    with TestClient(app, headers={"X-Tenant-Id": "foreign", "X-Role": "admin"}) as client:
        yield client


def test_audit_selects_only_safe_fields_and_filters_before_paging(api):
    with session_scope(tenant_id="site") as s:
        for i, (tenant, actor, action, outcome, delta) in enumerate([
            ("foreign", "outsider", "admin.login", "allowed", 1),
            ("-", "system", "ops.access", "allowed", 1),
            ("site", "lee", "admin.login", "allowed", -0.01),
            ("site", "lee", "admin.login", "denied", 0),
            ("site", "lee", "admin.login", "allowed", 0),
            ("site", "lin", "alert.ack", "ok", 86399.99),
            ("site", "lee", "admin.login", "error", 86400),
            ("site", "Bearer HIDDEN", "/private/HIDDEN", "HIDDEN", 5),
        ]):
            s.add(AuditLogRow(tenant_id=tenant, audit_id=str(i), ts=START + delta, actor=actor,
                              action=action, outcome=outcome, reason="HIDDEN", key_id="HIDDEN",
                              target="HIDDEN", source_ip="HIDDEN", detail={"password": "HIDDEN"}))
    params = {"start": "2024-02-29", "end": "2024-02-29", "tenant": "foreign"}
    response = api.get(AUDIT, params=params)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    assert "HIDDEN" not in response.text and "outsider" not in response.text
    data = response.json()
    assert data["total"] == 4 and data["counts"] == {"denied": 1, "allowed": 2, "other": 1}
    assert data["items"][0]["actor"] == "lin" and data["items"][1]["actor"] == "已隐藏"
    assert set(data["items"][0]) == {"ts", "action", "actor", "outcome"}
    params.update({"actor": "lee", "action": "admin.login", "limit": 1})
    first = api.get(AUDIT, params=params).json()
    second = api.get(AUDIT, params={**params, "offset": 1}).json()
    assert first["total"] == 2 and first["has_more"] and not second["has_more"]
    assert first["items"][0]["outcome"] == "denied"
    assert second["items"][0]["outcome"] == "allowed"
    assert api.get(AUDIT, params={**params, "outcome": "denied"}).json()["total"] == 1
    assert api.get(AUDIT, params={"action": "alert.ack"}).json()["total"] == 1


def test_calendar_reporting_is_tenant_scoped_and_uses_distinct_business_clocks(api):
    with session_scope(tenant_id="site") as s:
        for tenant in ("site", "foreign"):
            s.add(FleetDevice(tenant_id=tenant, device_id="sim", serial="HIDDEN",
                              source="simulation", channel="file", enabled=1))
            for i, delta in enumerate((-1, 0, 86399.99, 86400)):
                stamp = START + delta
                s.add(AlertRow(tenant_id=tenant, event_id=str(i), idempotency_key="key",
                               device_ref="HIDDEN", component_ref="HIDDEN", event_type="temp",
                               state="confirmed", severity="critical" if i == 1 else "warning",
                               created_at=stamp, updated_at=START))
                s.add(FleetWarning(tenant_id=tenant, warning_id=str(i), device_id="sim",
                                   component="knee", signal="temperature", state="recovered",
                                   level="urgent" if i == 2 else "watch", started=stamp,
                                   updated=START, details={"note": "HIDDEN"}))
                s.add(WorkOrderRow(tenant_id=tenant, order_id=str(i), device_id="sim",
                                   component=str(i), state="closed" if i == 1 else "open",
                                   updated=stamp, details={"owner": "HIDDEN"}))
        s.add(FleetDevice(tenant_id="site", device_id="live", serial="HIDDEN",
                          source="live", channel="http", enabled=0))
    anchor = "2024-02-29"
    response = api.get(REPORTS, params={"anchor": anchor, "tenant": "foreign"})
    assert response.status_code == 200 and "HIDDEN" not in response.text
    day = response.json()
    assert day["timezone"] == "UTC+08:00" and day["start"] == day["end"] == anchor
    assert day["inventory"] == {"total": 2, "live": 1, "simulation": 1, "enabled": 1}
    assert day["totals"] == {"warnings": 2, "urgent": 1, "alerts": 2, "critical": 1,
                             "orders_updated": 2, "orders_closed": 1}
    assert day["days"] == [{"date": anchor, **day["totals"]}]
    week = api.get(REPORTS, params={"period": "week", "anchor": anchor}).json()
    assert (week["start"], week["end"]) == ("2024-02-26", "2024-03-03")
    assert len(week["days"]) == 7 and week["totals"]["alerts"] == 4
    assert week["days"][0]["alerts"] == 0 and week["days"][3]["alerts"] == 2
    month = api.get(REPORTS, params={"period": "month", "anchor": anchor}).json()
    assert len(month["days"]) == 29 and month["totals"]["orders_updated"] == 3
    custom = api.get(REPORTS, params={"period": "range", "start": anchor, "end": "2024-03-01"}).json()
    assert len(custom["days"]) == 2 and custom["totals"]["warnings"] == 3


@pytest.mark.parametrize("role", ["dispatcher", "technician", "reviewer", "viewer", "device", "unknown"])
def test_role_boundary_and_empty_report(api, admin, role):
    admin["role"] = role
    assert api.get(AUDIT, params={"role": "admin"}).status_code == 403
    report = api.get(REPORTS, params={"role": "admin"})
    if role in {"unknown", "device"}:
        assert report.status_code == 403
    else:
        assert report.status_code == 200
        assert report.json()["inventory"]["total"] == 0 and not any(report.json()["totals"].values())


def test_untrusted_context_and_invalid_filters(api, admin):
    for params in ({"limit": 101}, {"offset": -1}, {"outcome": "n/a"},
                   {"start": "2024-03-01", "end": "2024-02-29"}):
        assert api.get(AUDIT, params=params).status_code == 422
    for params in ({"period": "year"}, {"period": "range"}, {"anchor": "2025-02-29"},
                   {"period": "range", "start": "2024-01-01", "end": "2025-01-01"}):
        assert api.get(REPORTS, params=params).status_code == 422
    admin["tenant"] = "-"
    assert api.get(AUDIT).status_code == api.get(REPORTS).status_code == 403
    admin.clear()
    assert api.get(AUDIT).status_code == api.get(REPORTS).status_code == 401


def test_missing_tables_return_safe_errors(api):
    AuditLogRow.__table__.drop(get_engine())
    AlertRow.__table__.drop(get_engine())
    for path in (AUDIT, REPORTS):
        response = api.get(path)
        assert response.status_code == 503
        assert "SELECT" not in response.text and "admin.db" not in response.text
