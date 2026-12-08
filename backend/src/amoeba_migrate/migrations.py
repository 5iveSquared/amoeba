from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from psycopg2.extensions import connection as PsycopgConnection


MIGRATION_PATTERN = re.compile(r"^(?P<number>\d{4})_(?P<name>[a-z0-9_]+)\.sql$")


@dataclass(frozen=True)
class Migration:
    number: int
    name: str
    path: Path
    sha256: str


def discover_migrations(directory: Path) -> list[Migration]:
    if not directory.is_dir():
        return []
    migrations: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        match = MIGRATION_PATTERN.match(path.name)
        if match is None:
            continue
        migrations.append(
            Migration(
                number=int(match.group("number")),
                name=match.group("name"),
                path=path,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        )
    numbers = [migration.number for migration in migrations]
    if len(numbers) != len(set(numbers)):
        raise ValueError("Migration numbers must be unique")
    return migrations


def apply_migrations(
    connection: PsycopgConnection,
    directory: Path,
) -> list[int]:
    migrations = discover_migrations(directory)
    applied_now: list[int] = []

    with connection:
        with connection.cursor() as cursor:
            cursor.execute("CREATE SCHEMA IF NOT EXISTS amoeba")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS amoeba._schema_migrations (
                    number integer PRIMARY KEY,
                    name text NOT NULL,
                    sha256 text NOT NULL,
                    applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT number, sha256 FROM amoeba._schema_migrations ORDER BY number"
        )
        applied = dict(cursor.fetchall())

    for migration in migrations:
        previous_digest = applied.get(migration.number)
        if previous_digest is not None:
            if previous_digest != migration.sha256:
                raise ValueError(
                    f"Applied migration {migration.number:04d} digest changed"
                )
            continue

        sql = migration.path.read_text()
        with connection:
            with connection.cursor() as cursor:
                migration_key = os.environ.get("AMOEBA_TOKEN_ENCRYPTION_KEY", "")
                if migration_key:
                    cursor.execute(
                        "SELECT set_config('app.token_encryption_key', %s, true)",
                        (migration_key,),
                    )
                cursor.execute(sql)
                cursor.execute(
                    """
                    INSERT INTO amoeba._schema_migrations (number, name, sha256)
                    VALUES (%s, %s, %s)
                    """,
                    (migration.number, migration.name, migration.sha256),
                )
        applied_now.append(migration.number)

    return applied_now


def schema_table_names(connection: PsycopgConnection) -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'amoeba'
              AND table_type = 'BASE TABLE'
              AND table_name NOT LIKE '\\_%' ESCAPE '\\'
            """
        )
        return {row[0] for row in cursor.fetchall()}
