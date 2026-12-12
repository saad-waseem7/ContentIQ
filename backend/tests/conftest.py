"""Give each suite its own migrated schema in the disposable PostgreSQL database."""
import uuid

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event


@pytest.fixture(scope="session", autouse=True)
def isolated_schema():
    from app.database import engine

    schema = f"contentiq_test_{uuid.uuid4().hex}"
    with engine.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
    engine.dispose()

    def select_schema(dialect, connection_record, args, params):
        params["options"] = f"-c search_path={schema},public"

    event.listen(engine, "do_connect", select_schema)
    try:
        with engine.begin() as conn:
            config = Config("alembic.ini")
            config.attributes.update(connection=conn, version_table_schema=schema)
            command.upgrade(config, "head")
        yield
    finally:
        event.remove(engine, "do_connect", select_schema)
        engine.dispose()
        with engine.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
