#!/usr/bin/env bash
# A local PostgreSQL for Amoeba, kept in .localdb/ inside the repository, for
# machines without Docker. Needs PostgreSQL 16+ and pgvector installed
# (on macOS: brew install postgresql@17 pgvector).
#
#   scripts/local_db.sh start    create it on first run, then start it
#   scripts/local_db.sh stop
#   scripts/local_db.sh status
#   scripts/local_db.sh url      print the AMOEBA_DATABASE_URL for it
#   scripts/local_db.sh psql     open a SQL prompt
#
# It listens on localhost only, port $AMOEBA_LOCAL_DB_PORT (default 54320).
set -euo pipefail

root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
data_dir="${root_dir}/.localdb/data"
log_file="${root_dir}/.localdb/postgres.log"
port="${AMOEBA_LOCAL_DB_PORT:-54320}"

# PostgreSQL refuses to start under some macOS locales.
export LC_ALL="${LC_ALL:-en_US.UTF-8}"

# The newest PostgreSQL 16+ found: $AMOEBA_PG_BIN, then pg_config on the PATH,
# then Homebrew's versioned installs. An older default on the PATH is skipped.
find_bin_dir() {
  candidates=()
  [[ -n "${AMOEBA_PG_BIN:-}" ]] && candidates+=("${AMOEBA_PG_BIN}")
  if command -v brew >/dev/null 2>&1; then
    for version in 18 17 16; do
      prefix="$(brew --prefix "postgresql@${version}" 2>/dev/null || true)"
      [[ -n "${prefix}" ]] && candidates+=("${prefix}/bin")
    done
  fi
  command -v pg_config >/dev/null 2>&1 && candidates+=("$(pg_config --bindir)")
  missing_vector=""
  for dir in "${candidates[@]}"; do
    [[ -x "${dir}/pg_ctl" && -x "${dir}/pg_config" ]] || continue
    major="$("${dir}/pg_config" --version | sed -E 's/[^0-9]*([0-9]+).*/\1/')"
    [[ "${major}" -ge 16 ]] || continue
    if [[ ! -f "$("${dir}/pg_config" --sharedir)/extension/vector.control" ]]; then
      missing_vector="PostgreSQL ${major}"
      continue
    fi
    echo "${dir}"
    return
  done
  if [[ -n "${missing_vector}" ]]; then
    echo "${missing_vector} is installed but pgvector is not. On macOS: brew install pgvector" >&2
  else
    echo "PostgreSQL 16 or newer is not installed. On macOS: brew install postgresql@17 pgvector" >&2
  fi
  exit 1
}

case "${1:-}" in
  url)
    echo "postgresql+asyncpg://postgres@localhost:${port}/amoeba"
    exit 0
    ;;
esac

bin_dir="$(find_bin_dir)"

case "${1:-}" in
  start)
    if [[ ! -f "${data_dir}/PG_VERSION" ]]; then
      mkdir -p "${data_dir}"
      "${bin_dir}/initdb" -D "${data_dir}" -U postgres -A trust -E UTF8 >/dev/null
      echo "created a database cluster in ${data_dir}"
    fi
    if ! "${bin_dir}/pg_ctl" -D "${data_dir}" status >/dev/null 2>&1; then
      "${bin_dir}/pg_ctl" -D "${data_dir}" -l "${log_file}" -w start \
        -o "-h localhost -p ${port} -k ''" >/dev/null
    fi
    if ! "${bin_dir}/psql" -h localhost -p "${port}" -U postgres -tAc \
        "SELECT 1 FROM pg_database WHERE datname = 'amoeba'" postgres | grep -q 1; then
      "${bin_dir}/createdb" -h localhost -p "${port}" -U postgres amoeba
    fi
    echo "PostgreSQL is running on localhost:${port}"
    ;;
  stop)
    "${bin_dir}/pg_ctl" -D "${data_dir}" -m fast -w stop
    ;;
  status)
    "${bin_dir}/pg_ctl" -D "${data_dir}" status
    ;;
  psql)
    shift
    "${bin_dir}/psql" -h localhost -p "${port}" -U postgres -d amoeba "$@"
    ;;
  *)
    echo "Usage: $0 {start|stop|status|url|psql}" >&2
    exit 2
    ;;
esac
