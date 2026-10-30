#!/usr/bin/env bash
set -euo pipefail
browser="$(command -v chromium || command -v chromium-browser || true)"
if [ -z "$browser" ]; then
  printf 'Instale Chromium no Raspberry Pi OS com interface gráfica.\n' >&2
  exit 1
fi
port="${MESA_LOCAL_PORT:-8080}"
if ! [[ "$port" =~ ^[0-9]+$ ]] || [ "$port" -lt 1024 ] || [ "$port" -gt 65535 ]; then
  printf 'MESA_LOCAL_PORT inválida.\n' >&2
  exit 1
fi
exec "$browser" --kiosk --no-first-run --user-data-dir="$HOME/.config/brasa-mesa-ia/chromium" "http://localhost:${port}/?kiosk=1"
