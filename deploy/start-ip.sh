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

# Check host listeners AND Swarm ingress before making changes.
python3 - <<'PY'
import re
import subprocess

ports = {80, 8443}
listeners = subprocess.check_output(['ss', '-H', '-ltn'], text=True)
for line in listeners.splitlines():
    address = line.split()[3]
    if int(address.rsplit(':', 1)[1]) in ports:
        raise SystemExit('Porta 80 ou 8443 em uso. Preserve o serviço existente e confira o guia de acesso por IP.')
state = subprocess.check_output(['docker', 'info', '--format', '{{.Swarm.LocalNodeState}}'], text=True).strip()
if state == 'active':
    services = subprocess.check_output(['docker', 'service', 'ls', '--format', '{{.Name}} {{.Ports}}'], text=True)
    if re.search(r'\*:(?:80|8443)->', services):
        raise SystemExit('Porta 80 ou 8443 reservada no Swarm. Nenhum serviço foi alterado.')
print('Portas 80 e 8443 disponíveis nas verificações locais.')
PY

python3 - <<'PY'
import os
import re
from datetime import datetime, timezone
from pathlib import Path

os.umask(0o077)
path = Path('.env')
original = path.read_bytes()
backup = path.with_name('.env.before-ip-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
with backup.open('xb') as stream:
    stream.write(original)
backup.chmod(0o600)
text = original.decode('utf-8')
for name, value in {
    'PUBLIC_BASE_URL': 'https://192.0.2.10:8443',
    'MESA_DEVELOPMENT': '0',
    'BRASA_IP': '192.0.2.10',
}.items():
    pattern = re.compile(rf'^{name}=.*$', re.MULTILINE)
    if pattern.search(text):
        text = pattern.sub(lambda match: f'{name}={value}', text)
    else:
        text = text.rstrip('\n') + f'\n{name}={value}\n'
path.chmod(0o600)
path.write_text(text, encoding='utf-8')
print('Origem HTTPS por IP configurada; backup protegido criado e demais variáveis preservadas.')
PY

brasa_compose=(docker compose -f compose.yaml -f compose.ip.yaml)
"${brasa_compose[@]}" config --quiet
"${brasa_compose[@]}" pull caddy_ip
"${brasa_compose[@]}" run --rm --no-deps caddy_ip caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
"${brasa_compose[@]}" up -d --wait --wait-timeout 120

# Trust only this reverse proxy when interpreting visitor IPs.
python3 - <<'PY'
import ipaddress
import json
import re
import subprocess
from pathlib import Path

command = ['docker', 'compose', '-f', 'compose.yaml', '-f', 'compose.ip.yaml']
container = subprocess.check_output(command + ['ps', '-q', 'caddy_ip'], text=True).strip()
networks = json.loads(subprocess.check_output(
    ['docker', 'inspect', '--format', '{{json .NetworkSettings.Networks}}', container], text=True))
addresses = [str(ipaddress.ip_address(value['IPAddress'])) for value in networks.values() if value.get('IPAddress')]
if len(addresses) != 1:
    raise SystemExit('Confira o IP interno do proxy conforme o guia; nenhum endereço amplo foi autorizado.')
path = Path('.env')
text = path.read_text(encoding='utf-8')
value = 'FORWARDED_ALLOW_IPS=127.0.0.1,::1,' + addresses[0]
pattern = re.compile(r'^FORWARDED_ALLOW_IPS=.*$', re.MULTILINE)
text = pattern.sub(lambda match: value, text) if pattern.search(text) else text.rstrip('\n') + '\n' + value + '\n'
path.write_text(text, encoding='utf-8')
path.chmod(0o600)
print('Somente o IP interno do proxy deste projeto foi autorizado.')
PY
"${brasa_compose[@]}" up -d --no-deps --wait --wait-timeout 120 app
"${brasa_compose[@]}" ps
"${brasa_compose[@]}" logs --tail=40 caddy_ip
printf '\nApós a emissão do certificado, acesse https://192.0.2.10:8443\n'
printf 'A porta TCP 80 precisa continuar acessível para a renovação automática.\n'
