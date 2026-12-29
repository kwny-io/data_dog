-- Synthetic records for tools/ready_deploy.py. Run only on its disposable cluster.
BEGIN;
INSERT INTO fleet_devices
  (tenant_id, device_id, serial, source, channel, config, enabled, revision, last_seen, owner, lease_until)
  SELECT t, 'dog', 'SIM-' || t, 'simulation', 'file', '{}', 0, 1, 0, '', 0
  FROM (VALUES ('north'), ('south')) AS sites(t);
INSERT INTO telemetry_events
  (tenant_id, event_id, created_day, device_sn, occurred_at, component_ref, metrics, status_codes,
   operating_condition, operator_id, operator_version, binding_revision, raw_log_ref, created_at)
  SELECT tenant_id, 'sample', 0, device_id, '1970-01-01T00:00:01Z', 'knee', '{"temperature":105}',
         '[]', 'walk', '', '', '', '', 1
  FROM fleet_devices;
INSERT INTO alerts
  (tenant_id, event_id, idempotency_key, device_ref, component_ref, event_type, state, severity,
   confidence, detected_at, event_revision, summary, recommended_actions, investigation_id,
   policy_version, history, created_at, updated_at)
  SELECT tenant_id, 'hot', 'once', device_id, 'knee', 'overheat', 'open', 'critical',
         1, '1970-01-01T00:00:01Z', 1, 'hot', '[]', '', 'test', '[{"sample":"sample"}]', 1, 1
  FROM fleet_devices;
INSERT INTO fleet_orders
  (tenant_id, order_id, device_id, component, event_id, state, revision, details, updated)
  SELECT tenant_id, 'repair', device_id, 'knee', 'hot', 'open', 1, '{"title":"inspect"}', 2
  FROM fleet_devices;
INSERT INTO audit_log (tenant_id, audit_id, ts, actor, action, target, outcome, detail)
  SELECT tenant_id, 'record', 3, 'dispatcher', 'create', 'repair', 'allowed', '{}'
  FROM fleet_devices;
COMMIT;
