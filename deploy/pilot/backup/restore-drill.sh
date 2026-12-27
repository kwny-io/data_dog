#!/bin/sh
# Only for pilot_backup.py drill, inside a disposable postgres:16-alpine container.
set -eu
umask 077
# Reserve the archive stream for pg_restore. Never use a supplied database URL.
exec 3<&0 </dev/null 4>&1 >/dev/null
unset PGHOSTADDR PGSERVICE PGDATABASE PGPASSWORD
PGDATA="$(mktemp -d /var/lib/postgresql/data/drill.XXXXXX)"
PGHOST="$(mktemp -d /tmp/pilot-socket.XXXXXX)"
export PGDATA PGHOST PGUSER=pilot_admin PGPORT=5432
initdb -D "$PGDATA" -U pilot_admin -E UTF8 --auth-local=trust --auth-host=scram-sha-256
pg_ctl -D "$PGDATA" -l "$PGDATA/server.log" -o "-c listen_addresses='' -k $PGHOST" -w start
trap 'pg_ctl -D "$PGDATA" -m fast -w stop' EXIT

# Bootstrap the same roles and grants as an empty pilot installation. The
# bootstrap SQL names "pilot" explicitly. Rename this new DB before restoring.
createdb --template=template0 pilot
PILOT_DB_MIGRATOR_PASSWORD="$(cat /proc/sys/kernel/random/uuid)" \
PILOT_DB_APP_PASSWORD="$(cat /proc/sys/kernel/random/uuid)" \
    psql -X -v ON_ERROR_STOP=1 -d pilot -f /roles.sql
psql -X -v ON_ERROR_STOP=1 -d postgres -c 'ALTER DATABASE pilot RENAME TO pilot_drill'
pg_restore --exit-on-error --single-transaction --dbname=pilot_drill <&3
exec 3<&-

psql -X -v ON_ERROR_STOP=1 -d pilot_drill <<'SQL'
BEGIN READ ONLY;
DO $check$
BEGIN
    IF current_database() <> 'pilot_drill'
       OR NOT EXISTS (SELECT FROM public.alembic_version WHERE length(version_num) > 0)
       OR (SELECT count(*) FROM pg_tables WHERE schemaname = 'public'
           AND tablename IN ('fleet_devices', 'fleet_orders')
           AND tableowner = 'pilot_migrator' AND rowsecurity) <> 2
       OR EXISTS (SELECT FROM pg_roles WHERE rolname = 'pilot_app'
                  AND (rolsuper OR rolbypassrls OR rolcreaterole))
       OR has_schema_privilege('pilot_app', 'public', 'CREATE')
       OR has_table_privilege('pilot_app', 'public.alembic_version', 'INSERT,UPDATE,DELETE')
       OR NOT has_table_privilege('pilot_app', 'public.fleet_orders', 'UPDATE')
    THEN
        RAISE EXCEPTION 'pilot schema or permissions failed validation';
    END IF;
END;
$check$;
COMMIT;
SQL
# Exercise the actual application login and read permissions without any writes.
psql -X -v ON_ERROR_STOP=1 -U pilot_app -d pilot_drill <<'SQL'
BEGIN READ ONLY;
SELECT version_num FROM public.alembic_version;
SELECT device_id FROM public.fleet_devices LIMIT 0;
SELECT order_id FROM public.fleet_orders LIMIT 0;
COMMIT;
SQL

# Only these aggregate counts are sent back to the CLI.
psql -XAt -v ON_ERROR_STOP=1 -d pilot_drill -c \
    'SELECT (SELECT count(*) FROM public.fleet_devices), (SELECT count(*) FROM public.fleet_orders)' >&4
