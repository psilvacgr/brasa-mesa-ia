# Acesso HTTPS por IP e porta

O IP `192.0.2.10` neste guia é reservado para documentação. Substitua-o pelo IPv4 do seu servidor em todos os comandos.

Esta opção publica o sistema em `https://192.0.2.10:8443`, sem domínio, com certificado público para o IPv4. O backend continua em loopback, a chave OpenAI fica no servidor e o cliente Raspberry usa a mesma origem HTTPS. O Site do ChatGPT permanece ativo e com banco independente.

O Caddy 2.11.7 usa explicitamente o perfil `shortlived` do Let's Encrypt. Esses certificados duram 160 horas; a porta TCP 80 precisa continuar acessível para emissão e renovação automáticas. A porta 80 atende desafios ACME e responde 404 nas demais requisições. O site e o login ficam na porta TCP 8443.

Para a primeira inicialização de uma instalação já preparada com banco e administrador, o pacote de ajuste fornece `compose.ip.yaml`, `deploy/Caddyfile.ip` e `deploy/start-ip.sh`. Conclua a configuração local descrita na seção 2 e execute `sudo bash deploy/start-ip.sh`. O script confere portas do host e do Swarm, cria backup protegido do `.env`, valida a origem já configurada, valida o Caddy antes de subir os serviços e autoriza somente o IP interno desse proxy para os limites de tentativas. Ele interrompe se as portas já estiverem ocupadas; para manutenção de uma instalação já em execução, use os comandos Compose abaixo. A emissão e o acesso externo ainda precisam ser conferidos pelos logs e pelo navegador.

## 1. Conferir as portas

Execute no servidor. Se necessário, use `sudo` nos comandos Docker; em um terminal já aberto como root, execute sem `sudo`.

```bash
cd /caminho/da/instalacao/brasa-mesa-ia
sudo ss -ltnp '( sport = :80 or sport = :8443 )'
docker ps --format 'table {{.Names}}\t{{.Ports}}'
docker info --format '{{.Swarm.LocalNodeState}}'
docker service ls --format 'table {{.Name}}\t{{.Ports}}'
```

Se o Swarm estiver ativo, consulte a última listagem em um nó gerente: portas reservadas pelo Swarm podem não aparecer no `ss` ou na lista de contêineres locais. Não inicie esta opção se outro serviço reservar 80 ou 8443. Preserve os serviços existentes do Portainer e de outros sistemas.

Confira também as regras do provedor, NAT e firewall do host: TCP 80 e TCP 8443 devem alcançar este servidor. Não desative o firewall nem substitua suas regras gerais. A porta 443 não é necessária nesta opção; o desafio TLS-ALPN está desativado.

## 2. Ajustar apenas as variáveis desta origem

Com o `.env` já existente, o comando abaixo cria um backup com permissão 600 e preserva as demais variáveis, incluindo `OPENAI_API_KEY` e `ACME_EMAIL`. O e-mail de contato pode ser configurado depois no Caddy; ele não é pré-requisito para esta opção. Informe o IPv4 público da instalação quando solicitado.

```bash
read -r -p 'IPv4 público da sua instalação: ' BRASA_INSTALL_IP
export BRASA_INSTALL_IP
python3 - <<'PY'
import ipaddress
import os
import re
import tempfile
from pathlib import Path

path = Path('.env')
original = path.read_bytes()
text = original.decode('utf-8')
ip = str(ipaddress.IPv4Address(os.environ['BRASA_INSTALL_IP']))
if not ipaddress.IPv4Address(ip).is_global:
    raise SystemExit('Informe o IPv4 público da sua instalação.')
descriptor, backup = tempfile.mkstemp(prefix='.env.before-ip-', dir='.')
with os.fdopen(descriptor, 'wb') as stream:
    os.fchmod(stream.fileno(), 0o600)
    stream.write(original)
    stream.flush()
    os.fsync(stream.fileno())
updates = {
    'PUBLIC_BASE_URL': f'https://{ip}:8443',
    'MESA_DEVELOPMENT': '0',
    'BRASA_IP': ip,
}
for name, value in updates.items():
    pattern = re.compile(rf'^{name}=.*$', re.MULTILINE)
    if pattern.search(text):
        text = pattern.sub(lambda match: f'{name}={value}', text)
    else:
        text = text.rstrip('\n') + f'\n{name}={value}\n'
path.chmod(0o600)
path.write_text(text, encoding='utf-8')
print(f'Backup protegido: {Path(backup).name}')
print('Origem HTTPS configurada; as demais variáveis foram preservadas.')
PY
```

Mantenha `MESA_DEVELOPMENT=0`. Não imprima o `.env` nem compartilhe capturas que mostrem a chave.

Se ainda não preparou o volume e o administrador, execute esta etapa uma vez. Se o administrador já existir, preserve o banco e continue para a próxima etapa.

```bash
docker compose run --rm --no-deps --user 0:0 --cap-add CHOWN --cap-add FOWNER --cap-add DAC_OVERRIDE app python deploy/init_data.py
docker compose run --rm --no-deps app python -m server.manage admin create --username admin
```

## 3. Validar e iniciar

Use somente `compose.yaml` com `compose.ip.yaml`; não combine com a opção de domínio `compose.https.yaml`.

```bash
docker compose -f compose.yaml -f compose.ip.yaml config --quiet
docker compose -f compose.yaml -f compose.ip.yaml pull caddy_ip
docker compose -f compose.yaml -f compose.ip.yaml run --rm --no-deps caddy_ip caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
docker compose -f compose.yaml -f compose.ip.yaml up -d
docker compose -f compose.yaml -f compose.ip.yaml ps
docker compose -f compose.yaml -f compose.ip.yaml logs --tail=80 caddy_ip
```

O backend precisa ficar saudável antes de iniciar o proxy. A validação da configuração não confirma emissão nem conectividade pública; confira os logs até a emissão ter sucesso. Depois, de outro computador, execute:

```bash
curl --fail --show-error https://192.0.2.10:8443/healthz
```

Abra `https://192.0.2.10:8443` no navegador, confira o certificado válido, entre com o administrador e teste uma conversa com microfone. Não ignore avisos de certificado e não use `curl -k`. A renovação automática só poderá ser confirmada após ocorrer no servidor; mantenha os volumes `caddy_ip_data` e `caddy_ip_config` e a porta 80 disponíveis, acompanhe os logs e confira a nova validade do certificado depois da renovação. Não remova volumes para forçar nova emissão.

Para os limites de tentativas identificarem cada visitante, consulte o IP interno do proxy:

```bash
docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$(docker compose -f compose.yaml -f compose.ip.yaml ps -q caddy_ip)"
```

Inclua apenas esse IP em `FORWARDED_ALLOW_IPS` no `.env`, junto de `127.0.0.1,::1`, e aplique:

```bash
docker compose -f compose.yaml -f compose.ip.yaml up -d --no-deps app
```

Não use `*`. Se o IP do proxy mudar após sua recriação, atualize essa variável. Sem esse ajuste, visitantes do mesmo proxy compartilham o limite de tentativas de login.

## Diagnóstico e Raspberry

- Se o contêiner não iniciar, confira portas ocupadas, reservas do Swarm e `docker compose -f compose.yaml -f compose.ip.yaml logs --tail=80 app caddy_ip`.
- Se a emissão falhar, confira IPv4 público correto, acesso externo à porta 80, saída HTTPS do servidor e horário do sistema. Se os logs indicarem limite da autoridade certificadora, respeite o prazo informado; não reinicie repetidamente nem apague os volumes.
- Se o certificado for válido, mas houver erro de endereço ou origem na aplicação, confira `PUBLIC_BASE_URL=https://192.0.2.10:8443`, sem caminho ou barra final, e recrie o serviço `app`.
- Para manutenção, use sempre a mesma dupla de arquivos Compose deste guia. Não misture os proxies de domínio e IP nas portas públicas.

No Raspberry, siga [RASPBERRY.md](RASPBERRY.md) e use o endereço com IP e porta no pareamento:

```bash
./.venv/bin/python client.py pair --server https://192.0.2.10:8443
```

O código temporário é solicitado sem exibição. Não é necessário desativar a verificação TLS nem colocar a chave OpenAI no Raspberry.

Referências: [certificados de IP do Let's Encrypt](https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability/), [issuer ACME e perfil no Caddy](https://caddyserver.com/docs/caddyfile/directives/tls#acme) e [desafios ACME](https://caddyserver.com/docs/automatic-https#acme-challenges).
