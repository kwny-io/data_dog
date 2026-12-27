"""Run once per release as the schema owner. Never run this in the API."""

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from data_dog.storage.db import database_url
from data_dog.storage.migrations import current_revision, upgrade_head


def main() -> None:
    target = database_url()
    url = make_url(target)
    if url.get_backend_name() != "postgresql" or url.username != "pilot_migrator":
        raise RuntimeError("The pilot migration requires the pilot_migrator PostgreSQL role")
    upgrade_head(target)
    revision = current_revision(target)
    if not revision:
        raise RuntimeError("Alembic did not record a revision")

    # Reapply on every upgrade, including retries after a failed grant. The
    # transaction never exposes write access to Alembic's bookkeeping table.
    with create_engine(target).begin() as conn:
        conn.exec_driver_sql(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO pilot_app"
        )
        conn.exec_driver_sql(
            "REVOKE INSERT, UPDATE, DELETE ON TABLE public.alembic_version FROM pilot_app"
        )
        conn.exec_driver_sql("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO pilot_app")
    print(f"Pilot schema ready at {revision}")


if __name__ == "__main__":
    main()
