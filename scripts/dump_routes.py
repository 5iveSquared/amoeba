#!/usr/bin/env python3
"""Dump every mounted Amoeba API route, and check PRD.md against it.

The PRD API Surface tables are hand-maintained prose that drifts away from the
mounted router within a couple of sessions. This script is the source of truth:
it imports the FastAPI app, walks the real route tree, and prints one markdown
table row per route.

Usage (from the repo root, or anywhere — paths are resolved from this file):

    backend/.venv/bin/python scripts/dump_routes.py            # markdown tables
    backend/.venv/bin/python scripts/dump_routes.py --format=list
    backend/.venv/bin/python scripts/dump_routes.py --check    # CI drift gate

``--check`` exits non-zero when a mounted ``/v1`` route is absent from the
PRD.md API Surface tables, or when a PRD row names a route the app does not
serve. It is deliberately tolerant of the PRD's compact notation:

    GET/POST/PATCH  `/v1/businesses/{id}/customers[/{id}]`

expands to six (method, path) pairs, and every ``{placeholder}`` is compared
positionally rather than by name, so the PRD may keep readable ``{id}`` where
the code says ``{business_id}``.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_SRC = REPO_ROOT / "backend" / "src"
PRD_PATH = REPO_ROOT / "PRD.md"

# Methods FastAPI adds for free; never interesting for documentation.
IMPLICIT_METHODS = {"HEAD", "OPTIONS"}

# Dependency callables that decide which PRD table a route belongs in.
PRINCIPAL_DEPENDENCIES = {"get_principal", "get_token_claims"}
SCHEDULER_DEPENDENCIES = {"_scheduler_auth", "_pubsub_auth"}


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    name: str
    tags: tuple[str, ...]
    audience: str  # "authenticated" | "public" | "internal"

    @property
    def key(self) -> tuple[str, str]:
        return (self.method, normalize_path(self.path))


def normalize_path(path: str) -> str:
    """Compare paths positionally, ignoring placeholder names."""
    return re.sub(r"\{[^}]*\}", "{}", path.rstrip("/") or "/")


# --------------------------------------------------------------------------
# Route discovery
# --------------------------------------------------------------------------


def _dependency_names(route) -> set[str]:
    """Every callable reachable from the route's dependency tree."""
    names: set[str] = set()
    dependant = getattr(route, "dependant", None)
    if dependant is None:
        return names
    stack = [dependant]
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        call = getattr(node, "call", None)
        if call is not None:
            names.add(getattr(call, "__name__", ""))
        stack.extend(getattr(node, "dependencies", []) or [])
    return names


def _classify(route, path: str) -> str:
    names = _dependency_names(route)
    if names & PRINCIPAL_DEPENDENCIES:
        return "authenticated"
    if names & SCHEDULER_DEPENDENCIES:
        return "internal"
    # Scheduler/webhook endpoints that verify credentials inside the handler
    # body rather than via a dependency still belong in Internal / System.
    if path.startswith("/v1/connectors/"):
        return "internal"
    if path.startswith("/v1/storefront/") or path.startswith("/v1/public/"):
        return "public"
    return "public"


def _walk(node, prefix: str, out: list[Route]) -> None:
    """Recursively flatten FastAPI's route tree.

    FastAPI >= 0.140 keeps `include_router` results as nested `_IncludedRouter`
    objects instead of flattening them into `app.routes`, so this handles both
    shapes.
    """
    for route in getattr(node, "routes", []) or []:
        context = getattr(route, "include_context", None)
        if context is not None:
            child = getattr(context, "included_router", None) or getattr(
                route, "original_router", None
            )
            _walk(child, prefix + (getattr(context, "prefix", "") or ""), out)
            continue

        original = getattr(route, "original_router", None)
        if original is not None:
            _walk(original, prefix + (getattr(route, "prefix", "") or ""), out)
            continue

        path = getattr(route, "path", None)
        if path is None:
            _walk(route, prefix, out)
            continue

        full_path = prefix + path
        methods = sorted(set(getattr(route, "methods", None) or []) - IMPLICIT_METHODS)
        audience = _classify(route, full_path)
        for method in methods:
            out.append(
                Route(
                    method=method,
                    path=full_path,
                    name=getattr(route, "name", "") or "",
                    tags=tuple(getattr(route, "tags", ()) or ()),
                    audience=audience,
                )
            )


def collect_routes() -> list[Route]:
    if str(BACKEND_SRC) not in sys.path:
        sys.path.insert(0, str(BACKEND_SRC))
    from amoeba_api.core.config import Settings  # noqa: PLC0415
    from amoeba_api.main import create_app  # noqa: PLC0415

    # A bare local Settings() keeps the dump independent of backend/.env.
    app = create_app(Settings(AMOEBA_ENV="local"))
    routes: list[Route] = []
    _walk(app, "", routes)
    routes.sort(key=lambda r: (r.path, r.method))
    return routes


def v1_routes(routes: list[Route]) -> list[Route]:
    return [r for r in routes if r.path.startswith("/v1")]


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

SECTIONS = (
    ("authenticated", "### Authenticated (requires Supabase JWT)"),
    ("public", "### Public (unauthenticated — Storefront API)"),
    ("internal", "### Internal / System"),
)


def print_markdown(routes: list[Route]) -> None:
    for audience, heading in SECTIONS:
        rows = [r for r in v1_routes(routes) if r.audience == audience]
        print(heading)
        print()
        print("| Method | Route | Description |")
        print("|---|---|---|")
        for route in rows:
            print(f"| {route.method} | `{route.path}` | {route.name} |")
        print()

    operational = [r for r in routes if not r.path.startswith("/v1")]
    print("### Operational (not part of the versioned API surface)")
    print()
    print("| Method | Route | Description |")
    print("|---|---|---|")
    for route in operational:
        print(f"| {route.method} | `{route.path}` | {route.name} |")
    print()


def print_list(routes: list[Route]) -> None:
    for route in routes:
        print(f"{route.method:7} {route.path:70} {route.audience:14} {route.name}")


# --------------------------------------------------------------------------
# PRD drift check
# --------------------------------------------------------------------------

ROW_RE = re.compile(r"^\|\s*([A-Z/]+)\s*\|\s*`([^`]+)`\s*\|")
METHOD_RE = re.compile(r"^(GET|POST|PATCH|PUT|DELETE)(/(GET|POST|PATCH|PUT|DELETE))*$")


def expand_optional(path: str) -> list[str]:
    """`/a/{id}/b[/{id}]` -> ['/a/{id}/b', '/a/{id}/b/{id}']."""
    match = re.search(r"\[([^\]]*)\]", path)
    if not match:
        return [path]
    without = path[: match.start()] + path[match.end() :]
    with_it = path[: match.start()] + match.group(1) + path[match.end() :]
    results: list[str] = []
    for variant in (without, with_it):
        results.extend(expand_optional(variant))
    return results


def parse_prd(prd_text: str) -> list[tuple[str, str]]:
    """Every (METHOD, normalized path) pair the PRD API Surface claims.

    Returned as a list, not a set, so `check` can catch a route documented in
    two different tables.
    """
    documented: list[tuple[str, str]] = []
    in_surface = False
    for line in prd_text.splitlines():
        if line.startswith("## "):
            in_surface = line.strip() == "## API Surface"
            continue
        if not in_surface:
            continue
        match = ROW_RE.match(line)
        if not match:
            continue
        methods, path = match.group(1), match.group(2)
        if not METHOD_RE.match(methods) or not path.startswith("/v1"):
            continue
        for method in methods.split("/"):
            for variant in expand_optional(path):
                documented.append((method, normalize_path(variant)))
    return documented


def check(routes: list[Route]) -> int:
    if not PRD_PATH.exists():
        print(f"error: {PRD_PATH} not found", file=sys.stderr)
        return 2

    documented_rows = parse_prd(PRD_PATH.read_text(encoding="utf-8"))
    documented = set(documented_rows)
    mounted = {r.key for r in v1_routes(routes)}

    undocumented = sorted(mounted - documented)
    phantom = sorted(documented - mounted)
    duplicated = sorted(
        {row for row in documented_rows if documented_rows.count(row) > 1}
    )

    for method, path in undocumented:
        print(f"MISSING FROM PRD: {method} {path}")
    for method, path in phantom:
        print(f"NOT MOUNTED (PRD row has no route): {method} {path}")
    for method, path in duplicated:
        print(f"DOCUMENTED TWICE (must appear in exactly one table): {method} {path}")

    if undocumented or phantom or duplicated:
        print(
            f"\n{len(undocumented)} undocumented route(s), "
            f"{len(phantom)} phantom PRD row(s), "
            f"{len(duplicated)} duplicated row(s). "
            "Update the API Surface tables in PRD.md.",
            file=sys.stderr,
        )
        return 1

    print(f"OK — {len(mounted)} mounted /v1 routes, all documented in PRD.md.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--format",
        choices=("markdown", "list"),
        default="markdown",
        help="output shape (default: markdown table rows)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare against PRD.md and exit 1 on drift",
    )
    args = parser.parse_args()

    routes = collect_routes()
    if args.check:
        return check(routes)
    if args.format == "list":
        print_list(routes)
    else:
        print_markdown(routes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
