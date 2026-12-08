from __future__ import annotations

import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest


BACKEND_ROOT = Path(__file__).resolve().parents[2]
INTERNAL_PORT = 18080


def _run_docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        check=check,
        capture_output=True,
        cwd=BACKEND_ROOT,
        text=True,
    )


def _require_docker() -> None:
    if shutil.which("docker") is None:
        pytest.skip("Docker CLI is unavailable; Cloud Run image test cannot run")

    availability = _run_docker("info", check=False)
    if availability.returncode != 0:
        reason = availability.stderr.strip() or availability.stdout.strip()
        pytest.skip(f"Docker daemon is unavailable; Cloud Run image test cannot run: {reason}")


def _unused_host_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _wait_for_live_health(port: int) -> tuple[int, str]:
    url = f"http://127.0.0.1:{port}/health/live"
    deadline = time.monotonic() + 30
    last_error: Exception | None = None

    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                return response.status, response.read().decode("utf-8")
        except (OSError, urllib.error.URLError) as error:
            last_error = error
            time.sleep(0.25)

    raise AssertionError(f"container did not become healthy at {url}: {last_error}")


def test_cloud_run_image_honors_packaging_and_runtime_contracts() -> None:
    """Catch unsafe build contexts and images that cannot boot on Cloud Run."""
    _require_docker()

    dockerfile = BACKEND_ROOT / "Dockerfile"
    assert dockerfile.is_file(), "backend/Dockerfile must package the Cloud Run service"

    image = f"amoeba-api-packaging-test:{uuid.uuid4().hex}"
    container = f"amoeba-api-packaging-test-{uuid.uuid4().hex}"
    context_probe_image = f"amoeba-context-probe:{uuid.uuid4().hex}"
    context_probe_dockerfile = BACKEND_ROOT / f"Dockerfile.context-probe-{uuid.uuid4().hex}"
    host_port = _unused_host_port()
    sentinel_paths = (BACKEND_ROOT / ".env", BACKEND_ROOT / "source.dump")
    created_sentinels: list[Path] = []

    try:
        for sentinel in sentinel_paths:
            if not sentinel.exists():
                sentinel.write_text("must-not-enter-image\n", encoding="utf-8")
                created_sentinels.append(sentinel)

        context_probe_dockerfile.write_text(
            "\n".join(
                (
                    "FROM python:3.11-slim",
                    "COPY . /context",
                    (
                        'CMD ["sh", "-c", "test ! -e /context/.env'
                        ' && test ! -e /context/source.dump"]'
                    ),
                    "",
                )
            ),
            encoding="utf-8",
        )
        _run_docker(
            "build",
            "--file",
            str(context_probe_dockerfile),
            "--tag",
            context_probe_image,
            ".",
        )
        _run_docker("run", "--rm", context_probe_image)

        _run_docker("build", "--tag", image, ".")
        _run_docker(
            "run",
            "--detach",
            "--name",
            container,
            "--publish",
            f"127.0.0.1:{host_port}:{INTERNAL_PORT}",
            "--env",
            f"PORT={INTERNAL_PORT}",
            "--env",
            "AMOEBA_ENV=test",
            "--env",
            "AMOEBA_ENVIRONMENT=test",
            "--env",
            "AMOEBA_DATABASE_URL=postgresql+asyncpg://test:test@127.0.0.1:5432/test",
            "--env",
            "AMOEBA_SUPABASE_URL=https://example.supabase.co",
            "--env",
            "AMOEBA_SUPABASE_JWT_AUDIENCE=authenticated",
            "--env",
            "AMOEBA_GCS_BUCKET=amoeba-test",
            "--env",
            'AMOEBA_CORS_ORIGINS=["http://localhost:3000"]',
            image,
        )

        status, body = _wait_for_live_health(host_port)
        assert status == 200
        assert body == '{"status":"ok"}'

        uid = _run_docker("exec", container, "id", "-u").stdout.strip()
        assert uid != "0"
        _run_docker(
            "exec",
            container,
            "python",
            "-c",
            "import amoeba_api, amoeba_migrate",
        )
        _run_docker("exec", container, "test", "!", "-e", "/app/source.dump")
        _run_docker("exec", container, "test", "!", "-e", "/app/.env")
    finally:
        _run_docker("rm", "--force", container, check=False)
        _run_docker("image", "rm", "--force", image, check=False)
        _run_docker("image", "rm", "--force", context_probe_image, check=False)
        context_probe_dockerfile.unlink(missing_ok=True)
        for sentinel in created_sentinels:
            sentinel.unlink(missing_ok=True)
