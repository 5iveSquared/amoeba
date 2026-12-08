"""Worker agents: the ones that take tasks off the queue and do a job.

Each worker lives in its own module here, which defines `AGENT` (a
`SystemAgent`) and registers the tools only it needs when imported. Adding a
worker is adding a module and naming it below — no shared file to edit.

A module listed here that does not exist yet is skipped, so the queue can name
an agent before it is built (its tasks are recorded as skipped until then). Any
other import error is raised: a worker that fails to load must not vanish.
"""

from __future__ import annotations

import importlib
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from amoeba_api.services.agent_runtime.system_agents import SystemAgent

WORKER_MODULES = ("ap_clerk", "collections", "month_end_close")


def _load(name: str) -> ModuleType | None:
    qualified = f"{__name__}.{name}"
    try:
        return importlib.import_module(qualified)
    except ModuleNotFoundError as error:
        if error.name == qualified:
            return None
        raise


def load_tools() -> None:
    """Import every worker module so its tools are registered."""
    for name in WORKER_MODULES:
        _load(name)


def definitions() -> list[SystemAgent]:
    return [module.AGENT for name in WORKER_MODULES if (module := _load(name)) is not None]
