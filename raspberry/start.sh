#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
if [ ! -x .venv/bin/python ]; then
  printf 'Execute bash install.sh antes de iniciar.\n' >&2
  exit 1
fi
exec .venv/bin/python client.py serve
