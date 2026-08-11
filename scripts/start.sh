#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

mode="${1:-dev}"
worker="false"
if [[ "${2:-}" == "--worker" ]]; then
  worker="true"
fi

require_command() {
  command -v "$1" >/dev/null 2>&1 || {
    printf 'Required command %s was not found on PATH.\n' "$1" >&2
    exit 127
  }
}

case "$mode" in
  dev)
    require_command python
    export ENVIRONMENT="${ENVIRONMENT:-development}"
    export IMAGE2_APP_MODE="${IMAGE2_APP_MODE:-modular}"
    if [[ "$worker" == "true" ]]; then
      [[ "${IMAGE2_QUEUE_BACKEND:-inprocess}" == "redis" ]] || {
        printf '%s\n' 'Development worker mode requires IMAGE2_QUEUE_BACKEND=redis.' >&2
        exit 2
      }
      exec python -m backend.workers.serve
    fi
    exec python -m backend.serve
    ;;
  production)
    require_command python
    export ENVIRONMENT=production
    # Production startup checks the schema but never silently runs migrations.
    python -m backend.db.migrate check
    if [[ "$worker" == "true" ]]; then
      exec python -m backend.workers.serve
    fi
    exec python -m backend.serve
    ;;
  compose)
    [[ "$worker" == "false" ]] || {
      printf '%s\n' '--worker cannot be combined with compose.' >&2
      exit 2
    }
    require_command docker
    docker compose config --quiet
    exec docker compose up -d --build
    ;;
  *)
    printf 'Usage: %s [dev|production|compose] [--worker]\n' "$0" >&2
    exit 2
    ;;
esac
