#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else "Use Python 3.10 ou superior.")'
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements.txt
if [ ! -f web/index.html ]; then
  printf 'A interface não está nesta pasta. Use o pacote completo ou execute o build do Raspberry no projeto.\n'
fi
printf '\nInstalado. Pareie este equipamento com o código temporário criado no servidor.\n'
printf 'Execute: ./.venv/bin/python client.py pair --server https://SEU-DOMINIO\n'
