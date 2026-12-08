from __future__ import annotations

import shutil
import subprocess
import os
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import psycopg2
from psycopg2.extensions import connection as PsycopgConnection


@dataclass(frozen=True)
class TemporaryPostgres:
    connection: PsycopgConnection
    data_directory: Path
    socket_directory: Path
    port: int


def required_executable(name: str) -> str:
    executable = shutil.which(name)
    if executable is None:
        raise RuntimeError(f"Required PostgreSQL executable is unavailable: {name}")
    return executable


def run_logged(command: list[str], log_path: Path) -> None:
    with log_path.open("ab") as log:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    if result.returncode != 0:
        tail = log_path.read_text(errors="replace")[-4000:]
        raise RuntimeError(
            f"Command failed with exit code {result.returncode}: {command[0]}\n{tail}"
        )


def _short_temp_root() -> str:
    """A temp directory short enough to hold a Unix socket path.

    Socket paths are capped — 104 bytes on macOS — and `tempfile.gettempdir()`
    there returns a long per-user `/var/folders/...` path that blows the budget
    once a data directory is nested inside it. `/tmp` is short on both macOS and
    Linux.

    This previously hardcoded `/private/tmp`, which is only macOS's resolution
    of `/tmp` and does not exist on Linux — so every test needing a database
    failed the first time CI ran on a Linux runner.
    """
    for candidate in ("/tmp", tempfile.gettempdir()):
        if os.path.isdir(candidate) and os.access(candidate, os.W_OK):
            return candidate
    return tempfile.gettempdir()


@contextmanager
def temporary_postgres(
    database_name: str = "amoeba_test",
) -> Iterator[TemporaryPostgres]:
    root = Path(
        tempfile.mkdtemp(prefix="amoeba-postgres.", dir=_short_temp_root())
    ).resolve()
    data_directory = root / "postgres"
    socket_directory = root / "socket"
    log_path = root / "postgres.log"
    socket_directory.mkdir(mode=0o700)
    port = 55432
    server_started = False
    connection: PsycopgConnection | None = None
    initdb = required_executable("initdb")
    pg_ctl = required_executable("pg_ctl")
    createdb = required_executable("createdb")

    try:
        run_logged(
            [
                initdb,
                "-D",
                str(data_directory),
                "--auth=trust",
                "--no-locale",
                "--encoding=UTF8",
            ],
            log_path,
        )
        run_logged(
            [
                pg_ctl,
                "-D",
                str(data_directory),
                "-l",
                str(log_path),
                "-w",
                "start",
                "-o",
                f"-F -h '' -k {socket_directory} -p {port}",
            ],
            log_path,
        )
        server_started = True
        run_logged(
            [
                createdb,
                "-h",
                str(socket_directory),
                "-p",
                str(port),
                database_name,
            ],
            log_path,
        )
        connection = psycopg2.connect(
            dbname=database_name,
            host=str(socket_directory),
            port=port,
        )
        yield TemporaryPostgres(
            connection=connection,
            data_directory=data_directory,
            socket_directory=socket_directory,
            port=port,
        )
    finally:
        if connection is not None:
            connection.close()
        if server_started:
            subprocess.run(
                [pg_ctl, "-D", str(data_directory), "-m", "fast", "-w", "stop"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        shutil.rmtree(root)
