#!/usr/bin/env bash
# First start of the IP deployment. Run on the Linux server, in the installed project.
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
if [ "$(id -u)" -ne 0 ]; then
    exec sudo -- bash deploy/start-ip.sh
fi
test -f compose.yaml
test -f compose.ip.yaml
test -f deploy/Caddyfile.ip
test -f .env

# Read the operator's configuration as data, without executing the .env file.
origin="$(python3 -I - <<'PYCONF'
from pathlib import Path
import sys

sys.path.insert(0, str(Path('installer').resolve()))
from manager import Failure, env_value, proxy_settings, public_origin

path = Path('.env')
if path.is_symlink():
    raise SystemExit('O .env não pode ser link simbólico.')
text = path.read_text(encoding='utf-8')
try:
    origin, address = public_origin(env_value(text, 'PUBLIC_BASE_URL'))
    settings = proxy_settings(origin)
    if not settings['BRASA_IP'] or (env_value(text, 'BRASA_HTTPS_PORT') or '8443') != settings['BRASA_HTTPS_PORT']:
        raise Failure('Confira o IPv4 e BRASA_HTTPS_PORT correspondentes à origem em .env.')
except Failure as exc:
    raise SystemExit(str(exc))
if env_value(text, 'BRASA_IP') != address or env_value(text, 'MESA_DEVELOPMENT') != '0':
    raise SystemExit('Ajuste BRASA_IP e MESA_DEVELOPMENT=0 no .env antes de iniciar o serviço.')
print(origin)
PYCONF
)"
chmod 600 -- .env
# The local .env is the authority for the three settings validated above.
unset PUBLIC_BASE_URL BRASA_IP BRASA_HTTPS_PORT MESA_DEVELOPMENT

# Check host listeners AND Swarm ingress before making changes.
python3 - "$origin" <<'PY'
import sys
from urllib.parse import urlsplit
import re
import subprocess

ports = {80, urlsplit(sys.argv[1]).port or 443}
listeners = subprocess.check_output(['ss', '-H', '-ltn'], text=True)
for line in listeners.splitlines():
    address = line.split()[3]
    if int(address.rsplit(':', 1)[1]) in ports:
        raise SystemExit('Uma das portas configuradas já está em uso. Preserve o serviço existente e confira o guia de acesso por IP.')
state = subprocess.check_output(['docker', 'info', '--format', '{{.Swarm.LocalNodeState}}'], text=True).strip()
if state == 'active':
    services = subprocess.check_output(['docker', 'service', 'ls', '--format', '{{.Name}} {{.Ports}}'], text=True)
    if any(re.search(rf'\*:{port}->', services) for port in ports):
        raise SystemExit('Porta configurada reservada no Swarm. Nenhum serviço foi alterado.')
print('As portas configuradas estão disponíveis nas verificações locais.')
PY

brasa_compose=(docker compose -f compose.yaml -f compose.ip.yaml)
"${brasa_compose[@]}" config --quiet
"${brasa_compose[@]}" pull caddy_ip
"${brasa_compose[@]}" run --rm --no-deps caddy_ip caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
"${brasa_compose[@]}" up -d --wait --wait-timeout 120

# Trust only this reverse proxy when interpreting visitor IPs.
python3 -I - <<'PY'
import ipaddress
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path('installer').resolve()))
from manager import patch_env, private_write, stamp

command = ['docker', 'compose', '-f', 'compose.yaml', '-f', 'compose.ip.yaml']
container = subprocess.check_output(command + ['ps', '-q', 'caddy_ip'], text=True).strip()
networks = json.loads(subprocess.check_output(
    ['docker', 'inspect', '--format', '{{json .NetworkSettings.Networks}}', container], text=True))
addresses = [str(ipaddress.ip_address(value['IPAddress'])) for value in networks.values() if value.get('IPAddress')]
if len(addresses) != 1:
    raise SystemExit('Confira o IP interno do proxy conforme o guia; nenhum endereço amplo foi autorizado.')
path = Path('.env')
text = path.read_text(encoding='utf-8')
trusted = '127.0.0.1,::1,' + addresses[0]
updated = patch_env(text, {'FORWARDED_ALLOW_IPS': trusted})
if updated != text:
    private_write(path.with_name('.env.before-ip-' + stamp()), text)
    private_write(path, updated)
print('Somente o IP interno do proxy deste projeto foi autorizado.')
PY
"${brasa_compose[@]}" up -d --no-deps --wait --wait-timeout 120 app
"${brasa_compose[@]}" ps
"${brasa_compose[@]}" logs --tail=40 caddy_ip
printf '\nApós a emissão do certificado, acesse %s\n' "$origin"
printf 'A porta TCP 80 precisa continuar acessível para a renovação automática.\n'
