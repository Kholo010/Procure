from hashlib import sha256
from pathlib import Path

from psycopg import Connection
from psycopg.sql import SQL

from tenderpilot.infrastructure.database import DatabaseSettings, connect


def migrate(connection: Connection) -> None:
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(56321081)")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(name text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz DEFAULT now())"
        )
        for path in sorted(Path(__file__).with_name("migrations").glob("*.sql")):
            source = path.read_text(encoding="utf8")
            checksum = sha256(source.encode()).hexdigest()
            row = connection.execute(
                "SELECT checksum FROM schema_migrations WHERE name=%s", (path.name,)
            ).fetchone()
            if row:
                if row[0] != checksum:
                    message = f"Applied migration changed: {path.name}"
                    raise RuntimeError(message)
                continue
            connection.execute(SQL(source))  # ty: ignore[invalid-argument-type]
            connection.execute(
                "INSERT INTO schema_migrations(name,checksum) VALUES (%s,%s)", (path.name, checksum)
            )


if __name__ == "__main__":
    with connect(DatabaseSettings()) as database:
        migrate(database)
    from tenderpilot.infrastructure.workflows import checkpointer

    with checkpointer(DatabaseSettings()) as saver:
        saver.setup()
