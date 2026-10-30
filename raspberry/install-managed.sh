#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
if [ "$(id -u)" -eq 0 ]; then
    printf 'Execute como o usuário da sessão gráfica do Raspberry, sem sudo.\n' >&2
    exit 1
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else "Use Python 3.10 ou superior.")'
exec python3 updater.py install --source "$PWD" "$@"
