#!/usr/bin/env bash
# Install Amoeba locally and connect it to Claude Code, in one command:
#
#   scripts/install.sh --email you@example.com --business "Your Business"
#
# Safe to run again: every step skips what is already done.
#
# Options:
#   --email EMAIL          the owner's email (required)
#   --business NAME        your business's name (required)
#   --database-url URL     use this PostgreSQL instead of starting one
#   --db docker|local      how to start a database when no URL is given
#                          (default: docker if it is running, otherwise local)
#   --no-claude            don't register the MCP server or plugin with Claude Code
set -euo pipefail

root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
backend_dir="${root_dir}/backend"
python_bin="${backend_dir}/.venv/bin/python"

email=""
business=""
database_url=""
db_mode=""
connect_claude=1
docker_port="${AMOEBA_DOCKER_DB_PORT:-54321}"

usage() { sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-2}"; }
step() { printf '\n==> %s\n' "$*"; }
fail() { printf '\nerror: %s\n' "$*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --email) email="${2:-}"; shift 2 ;;
    --business) business="${2:-}"; shift 2 ;;
    --database-url) database_url="${2:-}"; shift 2 ;;
    --db) db_mode="${2:-}"; shift 2 ;;
    --no-claude) connect_claude=0; shift ;;
    -h|--help) usage 0 ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done
[[ -n "${email}" && -n "${business}" ]] || usage

# ── Python ───────────────────────────────────────────────────────────────────
step "Python environment"
python_cmd=""
for candidate in python3.13 python3.12 python3.11 python3; do
  if command -v "${candidate}" >/dev/null 2>&1 &&
      "${candidate}" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    python_cmd="${candidate}"
    break
  fi
done
[[ -n "${python_cmd}" ]] || fail "Python 3.11 or newer is required. On macOS: brew install python@3.12"

if [[ ! -x "${python_bin}" ]]; then
  "${python_cmd}" -m venv "${backend_dir}/.venv"
fi
"${python_bin}" -m pip install --quiet --upgrade pip
"${python_bin}" -m pip install --quiet -e "${backend_dir}"
echo "installed into backend/.venv"

# ── Database ─────────────────────────────────────────────────────────────────
step "Database"
existing_url=""
if [[ -f "${backend_dir}/.env" ]]; then
  existing_url="$(grep -E '^AMOEBA_DATABASE_URL=' "${backend_dir}/.env" | tail -1 | cut -d= -f2- || true)"
fi
example_url="$(grep -E '^AMOEBA_DATABASE_URL=' "${backend_dir}/.env.example" | cut -d= -f2-)"

if [[ -z "${database_url}" && -n "${existing_url}" && "${existing_url}" != "${example_url}" && -z "${db_mode}" ]]; then
  echo "using AMOEBA_DATABASE_URL already in backend/.env"
elif [[ -z "${database_url}" ]]; then
  if [[ -z "${db_mode}" ]]; then
    if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
      db_mode="docker"
    else
      db_mode="local"
    fi
  fi
  case "${db_mode}" in
    docker)
      if ! docker ps -a --format '{{.Names}}' | grep -qx amoeba-db; then
        docker run -d --name amoeba-db -p "127.0.0.1:${docker_port}:5432" \
          -e POSTGRES_PASSWORD=amoeba -e POSTGRES_DB=amoeba \
          -v amoeba-db-data:/var/lib/postgresql/data \
          pgvector/pgvector:pg17 >/dev/null
        echo "started PostgreSQL in Docker (container amoeba-db)"
      else
        docker start amoeba-db >/dev/null
        docker_port="$(docker port amoeba-db 5432/tcp | head -1 | sed 's/.*://')"
      fi
      for _ in $(seq 1 60); do
        docker exec amoeba-db pg_isready -U postgres -d amoeba >/dev/null 2>&1 && break
        sleep 1
      done
      docker exec amoeba-db pg_isready -U postgres -d amoeba >/dev/null 2>&1 ||
        fail "PostgreSQL in Docker did not become ready. See: docker logs amoeba-db"
      database_url="postgresql+asyncpg://postgres:amoeba@localhost:${docker_port}/amoeba"
      ;;
    local)
      "${root_dir}/scripts/local_db.sh" start ||
        fail "Could not start a local PostgreSQL. Install Docker, or PostgreSQL 17 and pgvector (macOS: brew install postgresql@17 pgvector), or pass --database-url."
      database_url="$("${root_dir}/scripts/local_db.sh" url)"
      ;;
    *) fail "--db must be docker or local" ;;
  esac
fi

# ── Amoeba ───────────────────────────────────────────────────────────────────
step "Schema, owner and business"
setup_args=(setup --email "${email}" --business "${business}")
[[ -n "${database_url}" ]] && setup_args+=(--database-url "${database_url}")
(cd "${backend_dir}" && "${python_bin}" -m amoeba_api.cli "${setup_args[@]}")

# ── Claude Code ──────────────────────────────────────────────────────────────
launcher="${backend_dir}/scripts/amoeba-mcp"
if [[ "${connect_claude}" -eq 1 ]] && command -v claude >/dev/null 2>&1; then
  step "Claude Code"
  if claude mcp get amoeba >/dev/null 2>&1; then
    echo "an MCP server named amoeba is already registered; left as it is"
    echo "(to replace it: claude mcp remove amoeba --scope user, then run this again)"
  else
    claude mcp add amoeba --scope user -- "${launcher}"
  fi
  claude plugin marketplace add "${root_dir}" >/dev/null 2>&1 || true
  if claude plugin install amoeba@amoeba >/dev/null 2>&1; then
    echo "installed the Amoeba plugin (what-needs-me, month-end-close)"
  else
    echo "plugin not installed automatically; inside Claude Code run: /plugin install amoeba@amoeba"
  fi
elif [[ "${connect_claude}" -eq 1 ]]; then
  step "Claude Code"
  echo "Claude Code is not installed, so nothing was registered. Once it is, run the"
  echo "claude mcp add command above. For the Claude desktop app, see docs/guides/mcp-local.md."
fi

step "Done"
echo "Start Claude Code and ask: \"what needs me?\""
