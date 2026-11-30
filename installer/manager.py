#!/usr/bin/env python3
"""Root-only, single-host manager for the public Brasa repository.

Only stdlib is required on the host. Docker runs exclusively against the local
Unix socket. User checkouts are imported, never reset or cleaned. Application
data and secrets are outside releases and Git. Public traffic is closed before
schema changes; an old database is never restored after traffic has reopened.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import datetime as dt
import fcntl
import getpass
import ipaddress
import json
import math
import os
import re
import stat
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

REPOSITORY = 'https://github.com/psilvacgr/brasa-mesa-ia.git'
LEGACY_REPOSITORY = 'git@github.com:psilvacgr/brasa-mesa-ia.git'
RELEASE_REF = re.compile(r'refs/tags/brasa-mesa-ia-v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})')
PROJECT = 'brasa-mesa-ia'
SHA = re.compile(r'^[0-9a-f]{40}$')
SAFE_VOLUME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,180}$')
SAFE_IMAGE = re.compile(r'^brasa-mesa-ia:(?:[0-9a-f]{40}|adopted-[0-9A-Za-z-]+)$')
RUNTIME_FILES = ('compose.yaml', 'compose.ip.yaml', 'deploy/Caddyfile.ip')
DOMAIN_FILES = ('compose.yaml', 'compose.https.yaml', 'deploy/Caddyfile')
TIMER = 'brasa-mesa-update.timer'
VOLUME_OWNER = 'com.brasa.install-id'
PROJECT_VOLUMES = {f'{PROJECT}_{name}' for name in (
    'brasa_data', 'caddy_data', 'caddy_config', 'caddy_ip_data', 'caddy_ip_config')}


class Failure(Exception):
    pass


class Busy(Failure):
    pass


def stamp():
    return dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')


def public_origin(value):
    """Accept an HTTPS DNS origin or globally routable IPv4; never resolve it here."""
    message = 'Informe uma origem HTTPS com domínio ou IPv4 público, sem credenciais nem caminho.'
    try:
        if not isinstance(value, str) or not re.fullmatch(r'https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/?', value):
            raise ValueError
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port if parts.port is not None else 443
        if port in (0, 80):
            raise ValueError
        if re.fullmatch(r'[0-9.]+', host):
            address = ipaddress.IPv4Address(host)
            if not address.is_global or address.is_multicast:
                raise ValueError
        else:
            labels = host.split('.')
            if (len(host) > 253 or len(labels) < 2 or not re.fullmatch(r'[a-z][a-z0-9-]*', labels[-1])
                    or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in labels)):
                raise ValueError
        return 'https://' + host + (f':{port}' if port != 443 else ''), host
    except (TypeError, ValueError):
        raise Failure(message) from None


def proxy_settings(origin):
    url, host = public_origin(origin)
    uses_ip = bool(re.fullmatch(r'[0-9.]+', host))
    return {'PUBLIC_BASE_URL': url, 'BRASA_DOMAIN': '' if uses_ip else host,
            'BRASA_IP': host if uses_ip else '', 'BRASA_HTTPS_PORT': str(urlsplit(url).port or 443)}


def proxy_service(generation):
    return 'caddy' if (Path(generation) / 'compose.https.yaml').is_file() else 'caddy_ip'


def runtime_files(origin):
    return DOMAIN_FILES if proxy_settings(origin)['BRASA_DOMAIN'] else RUNTIME_FILES


def read_restaurant_profile(path):
    # A FIFO, symlink or oversized file must not block the privileged manager.
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descriptor, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise Failure('Informe um arquivo JSON regular do restaurante.')
            body = stream.read(2 * 1024 * 1024 + 1)
    except OSError:
        raise Failure('O perfil precisa ser um arquivo JSON local legível, sem link simbólico.') from None
    if len(body) > 2 * 1024 * 1024:
        raise Failure('Perfil do restaurante excede 2 MiB.')
    try:
        return body.decode('utf-8')
    except UnicodeDecodeError:
        raise Failure('O perfil do restaurante deve usar UTF-8.') from None


def private_dir(path):
    if path.is_symlink():
        raise Failure('Diretório administrativo não pode ser link simbólico.')
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir() or path.stat().st_uid != os.geteuid():
        raise Failure('Diretório administrativo pertence a outro usuário.')
    path.chmod(0o700)


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def durable_unlink(path):
    path.unlink()
    sync_directory(path.parent)


def private_write(path, data):
    if path.is_symlink():
        raise Failure('Arquivo administrativo não pode ser link simbólico.')
    payload = data.encode('utf-8') if isinstance(data, str) else data
    descriptor, temporary = tempfile.mkstemp(prefix='.brasa-write-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def patch_env(text, changes):
    """Preserve unrecognized lines, secrets, and comments; no shell evaluation."""
    for name, value in changes.items():
        if not re.fullmatch(r'[A-Z][A-Z0-9_]*', name) or any(c in value for c in '\r\n'):
            raise Failure('Variável de configuração inválida.')
        pattern = re.compile(rf'^[ \t]*(?:export[ \t]+)?{name}[ \t]*=.*$', re.MULTILINE)
        if pattern.search(text):
            text = pattern.sub(lambda match: f'{name}={value}', text)
        else:
            text = text.rstrip('\n') + f'\n{name}={value}\n'
    return text


def env_value(text, key):
    matches = re.findall(rf'^[ \t]*(?:export[ \t]+)?{re.escape(key)}[ \t]*=(.*)$', text, re.MULTILINE)
    return matches[-1].strip().strip('\"\'') if matches else ''


def validate_environment(text):
    values = proxy_settings(env_value(text, 'PUBLIC_BASE_URL'))
    required = 'BRASA_IP' if values['BRASA_IP'] else 'BRASA_DOMAIN'
    fallback_port = '8443' if values['BRASA_IP'] else '443'
    if (env_value(text, required) != values[required] or env_value(text, 'MESA_DEVELOPMENT') != '0'
            or (env_value(text, 'BRASA_HTTPS_PORT') or fallback_port) != values['BRASA_HTTPS_PORT']
            or env_value(text, 'MESA_DB_PATH') != '/data/mesa.sqlite3'):
        raise Failure('Configuração de origem, porta HTTPS, proxy ou banco inconsistente em server.env.')
    contact = env_value(text, 'ACME_EMAIL')
    if (values['BRASA_DOMAIN'] and contact
            and not re.fullmatch(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+', contact)):
        raise Failure('ACME_EMAIL inválido. Informe um e-mail de contato ou deixe vazio.')
    return values['PUBLIC_BASE_URL']


@dataclass
class Paths:
    root: Path = Path('/opt/brasa-mesa-ia')
    config: Path = Path('/etc/brasa-mesa-ia')
    lock: Path = Path('/run/lock/brasa-mesa-ia.lock')
    units: Path = Path('/etc/systemd/system')

    @property
    def env(self): return self.config / 'server.env'
    @property
    def state(self): return self.root / 'state.json'
    @property
    def journal(self): return self.root / 'transaction.json'
    @property
    def runtime(self): return self.root / 'runtime'
    @property
    def mirror(self): return self.root / 'repo.git'
    @property
    def signers(self): return self.config / 'release-signers'


class Runner:
    def __call__(self, args, *, input=None, check=True, interactive=False, env=None):
        safe_env = {key: os.environ[key] for key in ('PATH', 'LANG', 'LC_ALL', 'TERM') if key in os.environ}
        safe_env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
                         'GIT_TERMINAL_PROMPT': '0', 'PYTHONNOUSERSITE': '1'})
        if env:
            safe_env.update(env)
        try:
            result = subprocess.run([str(arg) for arg in args], input=input, text=True,
                                    stdout=None if interactive else subprocess.PIPE,
                                    stderr=None if interactive else subprocess.PIPE, env=safe_env)
        except OSError:
            raise Failure('Não foi possível executar um comando necessário; confira as dependências.') from None
        if check and result.returncode:
            # Commands can include env files and remote output. Never echo their
            # stdout/stderr or arbitrary argv into journal/terminal on failure.
            raise Failure('Um comando de instalação falhou. O serviço e os backups foram preservados.')
        return result


class Manager:
    def __init__(self, paths=None, runner=None):
        self.paths = paths or Paths()
        self.run = runner or Runner()

    def prepare(self):
        for directory in (self.paths.root, self.paths.config, self.paths.root / 'releases',
                          self.paths.root / 'generations', self.paths.config / 'backups'):
            private_dir(directory)

    def read_state(self):
        if not self.paths.state.exists():
            return {'schema': 1, 'volume': 'brasa-mesa-ia_brasa_data', 'current': None,
                    'previous': None, 'trusted_revision': None}
        if self.paths.state.is_symlink():
            raise Failure('Estado administrativo inválido.')
        try:
            state = json.loads(self.paths.state.read_text())
            if state['schema'] != 1 or not SAFE_VOLUME.fullmatch(state['volume']):
                raise ValueError()
            for name in ('current', 'previous'):
                slot = state.get(name)
                if slot:
                    if not SAFE_IMAGE.fullmatch(slot['image']):
                        raise ValueError()
                    generation = Path(slot['generation']).resolve()
                    if generation.parent != (self.paths.root / 'generations').resolve():
                        raise ValueError()
            return state
        except (OSError, ValueError, KeyError, TypeError):
            raise Failure('Estado administrativo inválido; interrompido sem alterar a aplicação.') from None

    def save_state(self, state):
        private_write(self.paths.state, json.dumps(state, indent=2) + '\n')

    def docker(self, *args, **kwargs):
        return self.run(['docker', '--host', 'unix:///var/run/docker.sock', *args], **kwargs)

    def compose(self, generation, *args, **kwargs):
        directory = Path(generation)
        return self.docker('compose', '--project-name', PROJECT, '--project-directory', directory,
                           '--env-file', directory / 'server.env.snapshot', '-f', directory / 'compose.yaml',
                           '-f', directory / ('compose.https.yaml' if proxy_service(directory) == 'caddy' else 'compose.ip.yaml'),
                           '-f', directory / 'compose.installer.json',
                           *args, **kwargs)

    def check_signers(self):
        path = self.paths.signers
        try:
            info = path.lstat()
        except FileNotFoundError:
            raise Failure('Provisione a chave pública de publicação confiável em /etc/brasa-mesa-ia/release-signers. Consulte docs/ATUALIZACOES_ASSINADAS.md.') from None
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise Failure('O arquivo de signatários precisa ser regular e controlado pelo administrador.')
        lines = path.read_text().splitlines()
        if not lines or not all(re.fullmatch(r'brasa-release ssh-ed25519 [A-Za-z0-9+/]+={0,2}(?: [^\r\n]+)?', line)
                                for line in lines):
            raise Failure('Cada linha de release-signers deve conter brasa-release e uma chave pública SSH Ed25519.')

    def git(self, *args, **kwargs):
        return self.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'protocol.allow=never',
                         '-c', 'protocol.https.allow=always', '-c', 'http.followRedirects=false',
                         '-c', 'credential.helper=', '--git-dir', self.paths.mirror, *args], **kwargs)

    def fetch_release(self, state, accept_history_change=None):
        self.check_signers()
        if not self.paths.mirror.exists():
            self.run(['git', 'init', '--bare', self.paths.mirror])
            self.git('remote', 'add', 'origin', REPOSITORY)
        remote = self.git('remote', 'get-url', 'origin').stdout.strip()
        if remote == LEGACY_REPOSITORY:
            self.git('remote', 'set-url', 'origin', REPOSITORY)
        elif remote != REPOSITORY:
            raise Failure('A origem Git não corresponde ao repositório de publicação esperado.')
        advertised = self.git('ls-remote', '--refs', '--tags', 'origin', 'refs/tags/brasa-mesa-ia-v*')
        versions = {}
        for line in advertised.stdout.splitlines():
            oid, _, ref = line.partition('\t')
            match = RELEASE_REF.fullmatch(ref)
            if match and SHA.fullmatch(oid):
                versions[tuple(map(int, match.groups()))] = (oid, ref)
        if not versions:
            raise Failure('Nenhuma versão brasa-mesa-ia-vX.Y.Z foi publicada. Instalação gerenciada interrompida.')
        oid, ref = versions[max(versions)]
        self.git('fetch', '--no-tags', '--no-recurse-submodules', 'origin', ref)
        fetched = self.git('rev-parse', '--verify', 'FETCH_HEAD').stdout.strip()
        if fetched != oid or self.git('cat-file', '-t', oid).stdout.strip() != 'tag':
            raise Failure('A versão mudou durante a consulta ou não é uma tag anotada. Nenhuma versão foi executada.')
        # Trust only SSH release keys from the local, independently provisioned file.
        verified = self.git('-c', f'gpg.ssh.allowedSignersFile={self.paths.signers}',
                            '-c', 'gpg.minTrustLevel=fully', '-c', 'gpg.openpgp.program=/bin/false',
                            '-c', 'gpg.x509.program=/bin/false', 'verify-tag', oid, check=False)
        if verified.returncode:
            raise Failure('A assinatura da versão não corresponde a uma chave de publicação confiável.')
        contents = self.git('cat-file', 'tag', oid).stdout
        header = contents.split('\n\n', 1)[0].splitlines()
        tag_name = ref.removeprefix('refs/tags/')
        revision = self.git('rev-parse', '--verify', f'{oid}^{{commit}}').stdout.strip()
        if (not SHA.fullmatch(revision) or header[:3] != [f'object {revision}', 'type commit', f'tag {tag_name}']
                or not contents.rstrip().endswith('-----END SSH SIGNATURE-----')):
            raise Failure('A tag assinada não identifica a versão e o commit anunciados.')
        trusted = state.get('trusted_revision')
        if accept_history_change is not None and accept_history_change != revision:
            raise Failure('O commit assinado não corresponde ao SHA aprovado para a migração.')
        if trusted and (not SHA.fullmatch(trusted) or
                        self.git('merge-base', '--is-ancestor', trusted, revision, check=False).returncode):
            if accept_history_change != revision:
                raise Failure('O histórico divergiu. Verifique a migração antes de autorizar o SHA exato da versão assinada.')
        release = self.paths.root / 'releases' / revision
        if not release.exists():
            self.git('worktree', 'add', '--detach', release, revision)
        elif self.run(['git', '-C', release, 'rev-parse', 'HEAD']).stdout.strip() != revision:
            raise Failure('Checkout isolado não corresponde ao commit esperado.')
        if self.run(['git', '-C', release, 'status', '--porcelain', '--untracked-files=all']).stdout.strip():
            raise Failure('O checkout isolado contém alterações locais; nada foi apagado. Revise-o antes de atualizar.')
        for name in (*RUNTIME_FILES, 'Dockerfile', 'deploy/init_data.py'):
            if not (release / name).is_file() or (release / name).is_symlink():
                raise Failure('O commit não contém todos os arquivos de implantação esperados.')
        return revision, release

    def import_environment(self, source, origin, *, release, state):
        values = proxy_settings(origin)
        url = values['PUBLIC_BASE_URL']
        host_key = 'BRASA_DOMAIN' if values['BRASA_DOMAIN'] else 'BRASA_IP'
        existing = self.paths.env.exists()
        if existing:
            if self.paths.env.is_symlink():
                raise Failure('O arquivo de configuração não pode ser link simbólico.')
            original = self.paths.env.read_bytes()
        else:
            imported = source / '.env' if source is not None else None
            if imported is not None and imported.is_symlink():
                raise Failure('O .env a importar não pode ser link simbólico.')
            existing = imported is not None and imported.is_file()
            template = imported if existing else release / '.env.example'
            if not template.is_file() or template.is_symlink():
                raise Failure('Não foi encontrado o modelo .env.example da versão assinada.')
            original = template.read_bytes()
        original_text = original.decode('utf-8')
        if existing:
            configured_url = env_value(original_text, 'PUBLIC_BASE_URL').rstrip('/')
            configured_host = env_value(original_text, host_key).lower()
            if ((configured_url and public_origin(configured_url)[0] != url)
                    or configured_host not in ('', values[host_key])):
                raise Failure('A origem informada difere da configuração existente. Confira o destino antes de prosseguir.')
        if env_value(original_text, 'MESA_DB_PATH') not in ('', '/data/mesa.sqlite3'):
            raise Failure('A instalação existente usa outro caminho de banco. Adoção automática interrompida sem alterar os dados.')
        text = patch_env(original_text, {**values, 'MESA_DEVELOPMENT': '0', 'MESA_DB_PATH': '/data/mesa.sqlite3'})
        validate_environment(text)
        if not env_value(text, 'OPENAI_API_KEY') and sys.stdin.isatty():
            key = getpass.getpass('Chave OpenAI somente neste servidor (Enter para configurar depois): ').strip()
            if key:
                if not re.fullmatch(r'sk-[A-Za-z0-9_-]{16,500}', key):
                    raise Failure('Formato de chave inválido; configure depois no arquivo protegido do servidor.')
                text = patch_env(text, {'OPENAI_API_KEY': key})
        # Bind retries to the operator's choice before writing configuration or
        # creating volumes that a subsequent fresh install would otherwise claim.
        if source is None and 'volume_owner' not in state:
            state['volume_owner'] = uuid.uuid4().hex
        state['initial_install'] = self.install_request(source, url)
        self.save_state(state)
        private_write(self.paths.config / 'backups' / f'server-before-install-{stamp()}.env', original)
        private_write(self.paths.env, text)
        return original

    def containers(self):
        result = self.docker('ps', '-a', '-q', '--filter', f'label=com.docker.compose.project={PROJECT}')
        ids = result.stdout.split()
        return json.loads(self.docker('inspect', *ids).stdout) if ids else []

    @staticmethod
    def install_request(source, origin):
        return {'adopt': str(source) if source is not None else None, 'origin': origin}

    def check_install(self, source, origin, state):
        if source is not None and not source.is_dir():
            raise Failure('Informe uma pasta existente em --adopt.')
        if state.get('installation_complete'):
            if source is None:
                raise Failure('Este servidor já tem uma instalação gerenciada. Consulte brasa status ou use brasa update.')
            return
        pending = state.get('initial_install')
        if pending and pending != self.install_request(source, origin):
            raise Failure('Retome a instalação inicial com a mesma origem e a mesma opção de adoção.')
        if source is None:
            if not pending and (state.get('current') or self.paths.env.exists() or self.paths.env.is_symlink()):
                raise Failure('Configuração Brasa existente. Para adotar seus dados, informe a pasta em --adopt.')
            self.check_fresh_volumes(state)
        for container in self.containers():
            self.check_container_source(container, source, state)

    def check_fresh_volumes(self, state):
        # Docker keeps private data and Caddy keys after all containers are gone.
        names = self.docker('volume', 'ls', '--format', '{{.Name}}').stdout.splitlines()
        existing = PROJECT_VOLUMES.intersection(names)
        if existing and state.get('volume_owner'):
            label = f'label={VOLUME_OWNER}={state["volume_owner"]}'
            owned = self.docker('volume', 'ls', '--filter', label, '--format', '{{.Name}}').stdout.splitlines()
            existing.difference_update(owned)
        if existing:
            raise Failure('Volume de dados ou de certificados Brasa existente. Para adotá-lo, informe a pasta em --adopt.')

    def check_container_source(self, container, source, state):
        labels = container.get('Config', {}).get('Labels') or {}
        working_dir = labels.get('com.docker.compose.project.working_dir')
        if working_dir and Path(working_dir).is_absolute():
            project_dir = Path(working_dir).resolve()
            if project_dir == source:
                return
            # A retry may encounter stopped containers from its own generation.
            if ((state.get('initial_install') or state.get('current'))
                    and project_dir.parent == (self.paths.root / 'generations').resolve()
                    and (project_dir / 'compose.installer.json').is_file()):
                return
        if source is None:
            raise Failure('Contêiner Brasa existente. Para adotar a instalação, informe a pasta em --adopt.')
        raise Failure('O contêiner Brasa existente não corresponde à pasta indicada em --adopt.')

    def ensure_network(self, state):
        """Reserve only the project's proxy address; Docker chooses the subnet."""
        name = f'{PROJECT}_managed'
        result = self.docker('network', 'inspect', name, check=False)
        if result.returncode:
            # Static container addresses require an explicitly configured pool.
            # Ask Docker for a conflict-free pool using an empty network owned
            # by this operation; never remove or alter an existing network.
            probe_name = f'{PROJECT}-probe-{stamp()}'
            probe_id = self.docker('network', 'create', '--label', f'com.docker.compose.project={PROJECT}',
                                   '--label', 'com.brasa.allocation-probe=true', probe_name).stdout.strip()
            if not re.fullmatch(r'[0-9a-f]{64}', probe_id):
                raise Failure('O Docker não retornou uma rede de alocação válida.')
            probe = json.loads(self.docker('network', 'inspect', probe_id).stdout)[0]
            if (probe.get('Containers') or probe.get('Name') != probe_name
                    or (probe.get('Labels') or {}).get('com.brasa.allocation-probe') != 'true'):
                raise Failure('A rede temporária não está vazia ou não pertence a esta operação; nada foi removido.')
            pools = [item for item in probe['IPAM']['Config'] if ':' not in item.get('Subnet', ':')]
            if len(pools) != 1:
                raise Failure('Não foi possível obter uma faixa IPv4 disponível do Docker.')
            subnet = ipaddress.IPv4Network(pools[0]['Subnet'])
            gateway = ipaddress.IPv4Address(pools[0]['Gateway'])
            if gateway not in subnet:
                raise Failure('O Docker retornou um gateway inválido.')
            self.docker('network', 'rm', probe_id)
            # A competing allocation between rm/create fails safely in Docker;
            # it never causes replacement of another network or its pool.
            self.docker('network', 'create', '--subnet', str(subnet), '--gateway', str(gateway),
                        '--label', f'com.docker.compose.project={PROJECT}',
                        '--label', 'com.docker.compose.network=default',
                        '--label', 'com.brasa.ipam.explicit=true', name)
            result = self.docker('network', 'inspect', name)
        try:
            network = json.loads(result.stdout)[0]
            if (network.get('Driver') != 'bridge'
                    or (network.get('Labels') or {}).get('com.docker.compose.project') != PROJECT
                    or (network.get('Labels') or {}).get('com.brasa.ipam.explicit') != 'true'):
                raise ValueError()
            subnets = [ipaddress.ip_network(item['Subnet']) for item in network['IPAM']['Config'] if ':' not in item.get('Subnet', ':')]
            if len(subnets) != 1:
                raise ValueError()
            subnet = subnets[0]
            occupied = {ipaddress.ip_interface(item['IPv4Address']).ip
                        for item in (network.get('Containers') or {}).values() if item.get('IPv4Address')}
            occupied.update(ipaddress.ip_address(item['Gateway']) for item in network['IPAM']['Config'] if item.get('Gateway') and ':' not in item['Gateway'])
            proxy = None
            for container in self.containers():
                if container['Config']['Labels'].get('com.docker.compose.service') in ('caddy_ip', 'caddy'):
                    value = container.get('NetworkSettings', {}).get('Networks', {}).get(name, {}).get('IPAddress')
                    if value:
                        proxy = ipaddress.ip_address(value)
            if proxy is None:
                prior = state.get('proxy_ip')
                if prior and ipaddress.ip_address(prior) in subnet and ipaddress.ip_address(prior) not in occupied:
                    proxy = ipaddress.ip_address(prior)
                else:
                    # Select from the high end to avoid the gateway/app address.
                    for offset in range(2, min(subnet.num_addresses, 1024)):
                        candidate = subnet.broadcast_address - offset
                        if candidate in subnet and candidate != subnet.network_address and candidate not in occupied:
                            proxy = candidate
                            break
            if proxy is None or proxy not in subnet:
                raise ValueError()
        except (ValueError, TypeError, KeyError, IndexError):
            raise Failure('Não foi possível reservar um endereço seguro na rede exclusiva do projeto.') from None
        state.update(network=name, proxy_ip=str(proxy))
        # Stage this change; apply it only inside the offline transaction after
        # preserving the old environment and database. No live env mutation.
        return patch_env(self.paths.env.read_text(), {'FORWARDED_ALLOW_IPS': f'127.0.0.1,::1,{proxy}'})

    def make_generation(self, source, image, revision, state, *, proxy=True, app=True, environment=None):
        if not SAFE_IMAGE.fullmatch(image):
            raise Failure('Nome de imagem inválido.')
        directory = self.paths.root / 'generations' / f'{stamp()}-{revision[:12]}'
        private_dir(directory)
        private_dir(directory / 'deploy')
        config = self.paths.env.read_text() if environment is None else environment
        files = runtime_files(env_value(config, 'PUBLIC_BASE_URL'))
        for name in files:
            candidate = source / name
            if not candidate.is_file() or candidate.is_symlink():
                raise Failure('Arquivo de execução ausente ou inválido.')
            private_write(directory / name, candidate.read_bytes())
        override = {'services': {'app': {'image': image}},
                    'volumes': {'brasa_data': {'external': True, 'name': state['volume']}}}
        if state.get('volume_owner'):
            for suffix in ('data', 'config'):
                volume = f'{proxy_service(directory)}_{suffix}'
                override['volumes'][volume] = {'external': True, 'name': f'{PROJECT}_{volume}'}
        if state.get('proxy_ip'):
            override['networks'] = {'default': {'external': True, 'name': state['network']}}
            override['services'][proxy_service(directory)] = {'networks': {'default': {'ipv4_address': state['proxy_ip']}}}
        private_write(directory / 'compose.installer.json', json.dumps(override))
        (directory / '.env').symlink_to(directory / 'server.env.snapshot')
        private_write(directory / 'server.env.snapshot', self.paths.env.read_bytes() if environment is None else environment)
        return {'revision': revision, 'image': image, 'generation': str(directory),
                'proxy_enabled': proxy, 'app_enabled': app, 'created_at': stamp()}

    def point_runtime(self, slot):
        path = self.paths.runtime
        if path.exists() and not path.is_symlink():
            raise Failure('O caminho runtime já existe e não é um link administrado.')
        temporary = self.paths.root / f'.runtime-{stamp()}'
        temporary.symlink_to(slot['generation'])
        os.replace(temporary, path)
        sync_directory(path.parent)

    def inspect_adoption(self, source, release, state):
        containers = self.containers()
        for container in containers:
            self.check_container_source(container, source, state)
        services = {item['Config']['Labels'].get('com.docker.compose.service'): item for item in containers}
        files = runtime_files(env_value(self.paths.env.read_text(), 'PUBLIC_BASE_URL'))
        proxy = 'caddy_ip' if files == RUNTIME_FILES else 'caddy'
        if set(services) - {'app', proxy}:
            raise Failure('O proxy atual difere da origem selecionada. Planeje a migração antes de prosseguir.')
        app = services.get('app')
        if not app:
            return None
        actual_env = dict(item.split('=', 1) for item in app['Config'].get('Env', []) if '=' in item)
        if actual_env.get('MESA_DB_PATH', '/data/mesa.sqlite3') != '/data/mesa.sqlite3':
            raise Failure('O contêiner existente usa outro banco; adoção automática interrompida para preservar os dados.')
        for bindings in (app.get('HostConfig', {}).get('PortBindings') or {}).values():
            for binding in bindings or []:
                if binding.get('HostIp') not in ('127.0.0.1', '::1'):
                    raise Failure('O backend existente está publicado fora do loopback. Adoção interrompida para preservar o controle de tráfego.')
        mounts = [item for item in app.get('Mounts', []) if item.get('Destination') == '/data']
        if len(mounts) != 1 or mounts[0].get('Type') != 'volume' or not SAFE_VOLUME.fullmatch(mounts[0].get('Name', '')):
            raise Failure('O volume de dados existente não pôde ser identificado com segurança.')
        state['volume'] = mounts[0]['Name']
        image = f'brasa-mesa-ia:adopted-{stamp()}'
        self.docker('image', 'tag', app['Image'], image)
        config_source = source if all((source / name).is_file() for name in files) else release
        # The original generation keeps its original default network. Only new
        # managed releases move onto the explicitly allocated bridge.
        adopted_state = {key: value for key, value in state.items() if key not in ('network', 'proxy_ip')}
        slot = self.make_generation(config_source, image, 'adopted', adopted_state,
                                    proxy=bool(services.get(proxy, {}).get('State', {}).get('Running')),
                                    app=bool(app.get('State', {}).get('Running')))
        slot['image_id'] = app['Image']
        return slot

    def image_task(self, image, state, args, *, writable=False, script=False, check=True, interactive=False, stdin_text=None):
        mount = f'type=volume,source={state["volume"]},target=/data' + ('' if writable else ',readonly')
        command = ['run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
                   '--security-opt', 'no-new-privileges:true', '--user', '10001:10001',
                   '--mount', mount, '--tmpfs', '/tmp:rw,noexec,nosuid,size=32m,mode=1777']
        if interactive:
            command.append('-it')
        elif script or stdin_text is not None:
            command.append('-i')
        command.extend([image, 'python', *args])
        payload = Path(__file__).with_name('db_tasks.py').read_text() if script else stdin_text
        return self.docker(*command, input=payload, check=check, interactive=interactive)

    def database_info(self, image, state):
        # SQL remains mode=ro. A writable volume allows SQLite to maintain WAL
        # lock/SHM metadata after a clean stop; immutable=1 would miss live WAL.
        output = self.image_task(image, state, ['-', 'inspect'], script=True, writable=True).stdout
        try:
            return json.loads(output)
        except ValueError:
            raise Failure('Não foi possível verificar o banco com segurança.') from None

    def deployment_status(self, image, state):
        info = self.database_info(image, state)
        if not info['exists']:
            return {**info, 'ready': False, 'tracking_available': False}
        result = self.image_task(image, state, ['-m', 'server.manage', 'deployment-status'], check=False, writable=True)
        if result.returncode == 0:
            try:
                status = json.loads(result.stdout)
                if not isinstance(status, dict):
                    raise ValueError()
                for key in ('ready', 'tracking_available'):
                    if type(status.get(key)) is not bool:
                        raise ValueError()
                for key in ('active_orders', 'open_calls'):
                    if type(status.get(key)) is not int or status[key] < 0:
                        raise ValueError()
                if status['tracking_available']:
                    quiet = status.get('quiet_for_seconds')
                    required = status.get('quiet_required_seconds')
                    if (type(quiet) not in (int, float) or not math.isfinite(quiet) or quiet < 0
                            or type(required) is not int or required < 600):
                        raise ValueError()
                    if status['ready'] and quiet < required:
                        raise ValueError()
                elif status['ready']:
                    raise ValueError()
                return {**info, **status,
                        'active_orders': max(info['active_orders'], status['active_orders']),
                        'open_calls': max(info['open_calls'], status['open_calls'])}
            except (ValueError, TypeError):
                raise Failure('Resposta de prontidão inválida; a atualização foi bloqueada.') from None
        return info

    def guard(self, image, state, *, automatic=False, allow_busy=False, initial=False):
        status = self.deployment_status(image, state)
        occupied = status.get('active_orders', 0) or status.get('open_calls', 0)
        if occupied and not allow_busy:
            raise Busy('Há pedidos ou chamados em aberto. Atualização adiada; manualmente use --allow-busy somente após combinar a interrupção.')
        if automatic and (not status.get('tracking_available') or not status.get('ready')):
            raise Busy('Atualização automática adiada: não foi confirmada uma janela sem atendimento de pelo menos 10 minutos.')
        if not automatic and not initial and not allow_busy and not status.get('ready'):
            raise Busy('Há atendimento recente ou rastreamento indisponível. Aguarde a janela tranquila ou use --allow-busy conscientemente.')
        return status

    def audit_ports(self, origin=None):
        settings = proxy_settings(origin or env_value(self.paths.env.read_text(), 'PUBLIC_BASE_URL'))
        ports = {'80', settings['BRASA_HTTPS_PORT']}
        all_ids = self.docker('ps', '-q').stdout.split()
        own_ports = set()
        if all_ids:
            for item in json.loads(self.docker('inspect', *all_ids).stdout):
                labels = item.get('Config', {}).get('Labels') or {}
                own = labels.get('com.docker.compose.project') == PROJECT and labels.get('com.docker.compose.service') in ('caddy_ip', 'caddy')
                for bindings in (item.get('HostConfig', {}).get('PortBindings') or {}).values():
                    for binding in bindings or []:
                        port = binding.get('HostPort')
                        if port in ports:
                            if not own:
                                raise Failure('Uma porta necessária ao proxy pertence a outro contêiner. Nenhum serviço existente foi removido.')
                            own_ports.add(port)
        info = json.loads(self.docker('info', '--format', '{{json .Swarm}}').stdout)
        if info.get('LocalNodeState') == 'active':
            if not info.get('ControlAvailable'):
                raise Failure('Swarm ativo em nó sem gerência: confira as portas publicadas no gerente antes da instalação.')
            services = self.docker('service', 'ls', '-q').stdout.split()
            if services:
                for service in json.loads(self.docker('service', 'inspect', *services).stdout):
                    for port in service.get('Endpoint', {}).get('Spec', {}).get('Ports', []) or []:
                        if str(port.get('PublishedPort')) in ports:
                            raise Failure('Uma porta necessária ao proxy reservada pelo Swarm. Nenhum serviço existente foi removido.')
        listeners = self.run(['ss', '-H', '-ltn']).stdout.splitlines()
        for line in listeners:
            fields = line.split()
            if len(fields) >= 4:
                port = fields[3].rsplit(':', 1)[-1]
                if port in ports and port not in own_ports:
                    raise Failure('Uma porta necessária ao proxy já está ocupada no host. Ajuste o serviço responsável antes de continuar.')

    def build(self, revision, release):
        image = f'brasa-mesa-ia:{revision}'
        print('Construindo a nova versão; o atendimento atual continua disponível.', flush=True)
        self.docker('build', '--build-arg', f'BRASA_REVISION={revision}', '--label',
                    f'org.opencontainers.image.revision={revision}', '-t', image, release)
        return image

    def initialize_volume(self, image, state):
        if state.get('volume_owner'):
            config = proxy_settings(env_value(self.paths.env.read_text(), 'PUBLIC_BASE_URL'))
            proxy = 'caddy_ip' if config['BRASA_IP'] else 'caddy'
            volumes = [state['volume'], f'{PROJECT}_{proxy}_data', f'{PROJECT}_{proxy}_config']
            for volume in volumes:
                self.docker('volume', 'create', '--label', f'{VOLUME_OWNER}={state["volume_owner"]}', volume)
            # create is idempotent on name collisions. Verify actual ownership
            # before running the data initializer or allowing Compose to mount keys.
            self.check_fresh_volumes(state)
        else:
            self.docker('volume', 'create', state['volume'])
        self.docker('run', '--rm', '--network', 'none', '--read-only', '--user', '0:0',
                    '--cap-drop', 'ALL', '--cap-add', 'CHOWN', '--cap-add', 'FOWNER', '--cap-add', 'DAC_OVERRIDE',
                    '--security-opt', 'no-new-privileges:true', '--mount', f'type=volume,source={state["volume"]},target=/data',
                    image, 'python', 'deploy/init_data.py')

    def ensure_admin(self, image, state):
        if self.database_info(image, state)['admins']:
            return
        if not sys.stdin.isatty():
            raise Failure('Não há administrador. Execute a instalação em terminal interativo para cadastrar a senha.')
        print('Crie a conta administrativa; a senha não será exibida ou gravada em comandos.', flush=True)
        username = input('Usuário administrativo desta instalação: ').strip()
        if not re.fullmatch(r'[A-Za-z0-9_.@-]{1,64}', username):
            raise Failure('Informe um usuário administrativo de 1 a 64 caracteres, sem espaços.')
        self.image_task(image, state, ['-m', 'server.manage', 'admin', 'create', f'--username={username}'],
                        writable=True, interactive=True)

    def offline(self, slot):
        if slot:
            # No dependencies are started by stop, and no volume is removed.
            self.compose(slot['generation'], 'stop', '-t', '30', proxy_service(slot['generation']), 'app')

    def assert_offline(self):
        for item in self.containers():
            if item.get('State', {}).get('Running'):
                raise Failure('Ainda há serviço deste projeto em execução. O banco não foi restaurado.')

    def backup(self, image, state, label):
        self.assert_offline()
        if not self.database_info(image, state)['exists']:
            return None
        name = f'{label}-{stamp()}.sqlite3'
        self.image_task(image, state, ['-', 'backup', '--snapshot', name, '--offline'], writable=True, script=True)
        return name

    def restore(self, image, state, name):
        self.assert_offline()
        self.image_task(image, state, ['-', 'restore', '--snapshot', name, '--offline'], writable=True, script=True)

    def health(self, slot, timeout=150):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ids = self.compose(slot['generation'], 'ps', '-q', 'app').stdout.split()
            if ids:
                info = json.loads(self.docker('inspect', ids[0]).stdout)[0]
                health = info.get('State', {}).get('Health', {}).get('Status')
                if health == 'healthy':
                    return
                if not info.get('State', {}).get('Running') or health == 'unhealthy':
                    break
            time.sleep(2)
        raise Failure('A versão candidata não ficou saudável; o proxy permanece fechado.')

    def start_app(self, slot):
        self.compose(slot['generation'], 'up', '-d', '--no-deps', '--no-build', 'app')
        self.health(slot)

    def start_proxy(self, slot):
        if slot.get('proxy_enabled'):
            self.compose(slot['generation'], 'up', '-d', '--no-deps', '--no-build', proxy_service(slot['generation']))

    def tls_status(self, timeout=90):
        url, _ = public_origin(env_value(self.paths.env.read_text(), 'PUBLIC_BASE_URL'))
        deadline = time.monotonic() + timeout
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, request, fp, code, message, headers, new_url):
                return None
        while True:
            try:
                # Default TLS validation is mandatory. No self-signed fallback.
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
                with opener.open(url + '/healthz', timeout=5) as response:
                    if response.status == 200 and json.loads(response.read(4096)) == {'status': 'ok'}:
                        return True
            except (OSError, ValueError, urllib.error.URLError):
                pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(3)

    def resume_traffic(self, state):
        """Only resume a recorded incomplete transition, never operator stops."""
        if not state.get('traffic_pending'):
            return
        slot = state.get('current')
        if slot and slot.get('app_enabled'):
            self.start_app(slot)
            self.start_proxy(slot)
            if slot.get('proxy_enabled') and not self.tls_status():
                raise Failure('Aplicação saudável e banco preservado, mas HTTPS público ainda não confirmado. Confira as portas configuradas, o firewall e o proxy. Execute brasa update para retomar; nenhum banco antigo será restaurado após abrir o proxy.')
        state['traffic_pending'] = False
        state['https_verified'] = bool(slot and slot.get('proxy_enabled'))
        self.save_state(state)

    def recover_pending(self, state):
        if not self.paths.journal.exists():
            self.resume_traffic(state)
            return
        pending = json.loads(self.paths.journal.read_text())
        old = pending['old']
        candidate = pending['candidate']
        self.offline(candidate)
        self.assert_offline()
        if pending.get('snapshot'):
            self.restore(pending['backup_image'], state, pending['snapshot'])
        if old:
            private_write(self.paths.env, Path(old['generation'], 'server.env.snapshot').read_bytes())
            self.point_runtime(old)
            if old.get('app_enabled'):
                self.start_app(old)
        original = pending['state_before']
        original['traffic_pending'] = bool(old and old.get('app_enabled'))
        state.clear()
        state.update(original)
        self.save_state(state)
        # Once the journal disappears no future recovery can restore this DB
        # snapshot. Traffic may reopen only after that durable boundary.
        durable_unlink(self.paths.journal)
        self.resume_traffic(state)
        print('Uma transição interrompida foi recuperada antes de continuar.', flush=True)

    def activate(self, state, candidate, *, rollback=False, automatic=False, allow_busy=False, initial=False,
                 state_before=None, environment_before=None, environment_after=None, restaurant_profile=None):
        old = state.get('current')
        backup_image = old['image'] if old else candidate['image']
        # Capture the exact current server config, including operator edits.
        if old and not old.get('preserve_adopted_environment'):
            private_write(Path(old['generation']) / 'server.env.snapshot',
                          self.paths.env.read_bytes() if environment_before is None else environment_before)
        journal = {'old': old, 'candidate': candidate, 'snapshot': None,
                   'backup_image': backup_image, 'state_before': copy.deepcopy(state if state_before is None else state_before)}
        private_write(self.paths.journal, json.dumps(journal))
        try:
            self.offline(old)
            self.assert_offline()
            # Final check after graceful drain closes the check/stop race.
            self.guard(backup_image, state, automatic=automatic, allow_busy=allow_busy, initial=initial)
            journal['snapshot'] = self.backup(backup_image, state, 'pre-rollback' if rollback else 'pre-update')
            private_write(self.paths.journal, json.dumps(journal))
            if environment_after is not None:
                private_write(self.paths.env, environment_after)
            self.point_runtime(candidate)
            if initial:
                self.ensure_admin(candidate['image'], state)
            if restaurant_profile is not None:
                self.profile_task(candidate['image'], state, 'import', restaurant_profile)
            self.start_app(candidate)
            # Schema/integrity validation occurs while public traffic is closed.
            self.database_info(candidate['image'], state)
        except Exception as error:
            self.recover_pending(state)
            if isinstance(error, Busy):
                raise
            raise Failure('A candidata falhou antes da abertura do proxy. Código, configuração e snapshot anterior foram recuperados.') from None
        previous = old.copy() if old else None
        if previous:
            previous['database_snapshot'] = journal['snapshot']
            previous.pop('preserve_adopted_environment', None)
        if initial:
            state.pop('initial_install', None)
        state.update(current=candidate, previous=previous, last_backup=journal['snapshot'],
                     traffic_pending=True, installation_complete=True)
        if SHA.fullmatch(candidate['revision']):
            trusted = state.get('trusted_revision')
            if not rollback or not trusted:
                state['trusted_revision'] = candidate['revision']
        self.save_state(state)
        # Commit and remove the recovery journal BEFORE opening traffic. A crash
        # here leaves a healthy app closed; rerunning update safely opens proxy.
        durable_unlink(self.paths.journal)
        self.resume_traffic(state)
        print('Versão saudável e HTTPS com certificado válido confirmados.', flush=True)

    def refresh_installer(self, slot):
        if not SHA.fullmatch(slot['revision']):
            return
        source = self.paths.root / 'releases' / slot['revision'] / 'installer'
        destination = self.paths.root / 'installer'
        private_dir(destination)
        names = ('db_tasks.py', 'install.sh', 'manager.py')
        if not all((source / name).is_file() and not (source / name).is_symlink() for name in names):
            raise Failure('Aplicação saudável; arquivos do gerenciador ausentes no commit. O gerenciador anterior foi mantido.')
        # The process already loaded its own source. Replace manager.py last,
        # only after the candidate and its publicly verified proxy succeeded.
        for name in names:
            private_write(destination / name, (source / name).read_bytes())

    def profile_task(self, image, state, operation, contents):
        result = self.image_task(image, state, ['-m', 'server.manage', 'restaurant', operation, '--file', '-'],
                                 writable=operation == 'import', check=False, stdin_text=contents)
        if result.returncode:
            raise Failure('Perfil do restaurante inválido ou incompatível. Confira o JSON antes de importar.')

    def configure_restaurant(self, profile):
        contents = read_restaurant_profile(profile)
        state = self.read_state()
        self.recover_pending(state)
        if not state.get('current'):
            raise Failure('Instale a central antes de importar o perfil.')
        image = state['current']['image']
        self.profile_task(image, state, 'validate', contents)
        self.guard(image, state)
        self.profile_task(image, state, 'import', contents)
        print('Perfil do restaurante importado.')

    def install(self, source, origin, *, allow_busy=False, profile=None):
        origin, _ = public_origin(origin)
        self.prepare()
        source = source.resolve() if source is not None else None
        state = self.read_state()
        self.check_install(source, origin, state)
        self.recover_pending(state)
        if state.get('installation_complete'):
            if profile is not None:
                raise Failure('Instalação já configurada. Para alterar o perfil, use brasa restaurant --file CAMINHO.')
            if public_origin(origin)[0] != env_value(self.paths.env.read_text(), 'PUBLIC_BASE_URL'):
                raise Failure('A origem já está configurada. Alterações de endereço exigem manutenção explícita no arquivo protegido.')
            self.update(automatic=False, allow_busy=allow_busy)
            if not self.tls_status():
                raise Failure('HTTPS público ainda não confirmado; confira a emissão do certificado antes de ativar o timer.')
            return
        restaurant_profile = read_restaurant_profile(profile) if profile is not None else None
        self.audit_ports(origin)
        revision, release = self.fetch_release(state)
        for name in runtime_files(origin):
            if not (release / name).is_file() or (release / name).is_symlink():
                raise Failure('A versão assinada não inclui o proxy para a origem informada.')
        original_environment = self.import_environment(source, origin, release=release, state=state)
        prior_state = copy.deepcopy(state)
        candidate_environment = self.ensure_network(state)
        old = state.get('current')
        if not old and source is not None:
            old = self.inspect_adoption(source, release, state)
        if old and not state.get('current'):
            # Preserve the imported configuration from before origin changes.
            old_text = patch_env(original_environment.decode('utf-8'), proxy_settings(origin))
            private_write(Path(old['generation']) / 'server.env.snapshot', old_text)
            old['preserve_adopted_environment'] = True
            state['current'] = old
            self.save_state(state)
            prior_state = copy.deepcopy(state)
        image = self.build(revision, release)
        self.initialize_volume(image, state)
        if restaurant_profile is not None:
            self.profile_task(image, state, 'validate', restaurant_profile)
        self.guard(old['image'] if old else image, state, initial=True, allow_busy=allow_busy)
        candidate = self.make_generation(release, image, revision, state, environment=candidate_environment)
        self.compose(candidate['generation'], 'config', '--quiet')
        self.compose(candidate['generation'], 'pull', proxy_service(candidate['generation']))
        self.audit_ports()
        self.guard(old['image'] if old else image, state, initial=True, allow_busy=allow_busy)
        self.activate(state, candidate, initial=True, allow_busy=allow_busy, state_before=prior_state,
                      environment_before=original_environment, environment_after=candidate_environment,
                      restaurant_profile=restaurant_profile)
        self.refresh_installer(candidate)

    def update(self, *, automatic=False, allow_busy=False, accept_history_change=None):
        self.prepare()
        state = self.read_state()
        if automatic and (accept_history_change is not None or not state.get('signed_updates_opt_in')):
            return
        self.recover_pending(state)
        old = state.get('current')
        if not old:
            raise Failure('Execute primeiro sudo brasa install --public-url ORIGEM.')
        revision, release = self.fetch_release(state, accept_history_change)
        applied_environment = Path(old['generation'], 'server.env.snapshot').read_bytes()
        edited_environment = self.paths.env.read_bytes()
        validate_environment(edited_environment.decode('utf-8'))
        original_proxy = runtime_files(env_value(applied_environment.decode(), 'PUBLIC_BASE_URL'))
        if original_proxy != runtime_files(env_value(edited_environment.decode(), 'PUBLIC_BASE_URL')):
            raise Failure('Mudança entre proxy por IP e domínio exige migração explícita em uma janela de manutenção.')
        source_changed = revision != old['revision']
        configuration_changed = applied_environment != edited_environment
        if not source_changed and (automatic or not configuration_changed):
            if not automatic:
                print('A versão assinada mais recente já está instalada.')
            if state.get('https_verified') and not state.get('traffic_pending'):
                self.refresh_installer(old)
            return
        self.guard(old['image'], state, automatic=automatic, allow_busy=allow_busy)
        image = self.build(revision, release) if source_changed else old['image']
        prior_state = copy.deepcopy(state)
        # Preserve what the running version actually used, rather than an
        # operator's new, not-yet-applied key or origin in server.env.
        prior_environment = applied_environment
        private_write(self.paths.config / 'backups' / f'server-before-change-{stamp()}.env', edited_environment)
        candidate_environment = self.ensure_network(state)
        candidate = self.make_generation(release, image, revision, state, environment=candidate_environment)
        self.compose(candidate['generation'], 'config', '--quiet')
        self.compose(candidate['generation'], 'pull', proxy_service(candidate['generation']))
        self.audit_ports()
        # Check a second time after potentially lengthy build/pull operations.
        self.guard(old['image'], state, automatic=automatic, allow_busy=allow_busy)
        self.activate(state, candidate, automatic=automatic, allow_busy=allow_busy, state_before=prior_state,
                      environment_before=prior_environment, environment_after=candidate_environment)
        self.refresh_installer(candidate)

    def rollback(self, *, allow_busy=False):
        state = self.read_state()
        self.recover_pending(state)
        current, previous = state.get('current'), state.get('previous')
        if not current or not previous:
            raise Failure('Não há versão anterior administrada disponível para rollback.')
        self.guard(current['image'], state, allow_busy=allow_busy)
        self.audit_ports()
        # Keep current env and DB; do not restore an old order history.
        private_write(Path(previous['generation']) / 'server.env.snapshot', self.paths.env.read_bytes())
        self.activate(state, previous.copy(), rollback=True, allow_busy=allow_busy)
        try:
            self.auto_update(False)
        except Failure:
            raise Failure('Rollback de código concluído, mas não foi possível pausar o timer. Execute sudo brasa auto-update off antes da próxima janela.') from None

    def auto_update(self, enabled, at=None):
        state = self.read_state()
        if enabled and not state.get('current'):
            raise Failure('Instale e valide a aplicação antes de habilitar atualização automática.')
        if enabled:
            self.check_signers()
            directory = self.paths.units / (TIMER + '.d')
            override = directory / '30-restaurant-window.conf'
            if at is None and not override.is_file():
                if not sys.stdin.isatty():
                    raise Failure('Escolha o horário local do servidor com auto-update on --at HH:MM.')
                at = input('Horário diário no fuso local do servidor (HH:MM): ').strip()
            if at is not None:
                if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', at):
                    raise Failure('O horário local precisa estar no formato HH:MM.')
                private_dir(directory)
                private_write(override, f'[Timer]\nOnCalendar=\nOnCalendar=*-*-* {at}:00\n')
                self.run(['systemctl', 'daemon-reload'])
        else:
            if at is not None:
                raise Failure('O horário se aplica apenas a auto-update on.')
            state['signed_updates_opt_in'] = False
            self.save_state(state)
        self.run(['systemctl', 'enable' if enabled else 'disable', '--now', TIMER])
        if enabled:
            if at is not None:
                self.run(['systemctl', 'restart', TIMER])
            state['signed_updates_opt_in'] = True
            self.save_state(state)
        print('Atualização automática ' + ('ativada no horário configurado, com até 15 min de variação.' if enabled else 'desativada.'))

    def status(self):
        state = self.read_state()
        current = state.get('current')
        timer = self.run(['systemctl', 'is-enabled', 'brasa-mesa-update.timer'], check=False).returncode == 0
        result = {'installed': bool(current), 'revision': current['revision'] if current else None,
                  'previous_revision': state['previous']['revision'] if state.get('previous') else None,
                  'auto_update': timer and bool(state.get('signed_updates_opt_in')), 'pending_recovery': self.paths.journal.exists(),
                  'traffic_pending': state.get('traffic_pending', False),
                  'https_verified_at_last_change': state.get('https_verified', False)}
        if current:
            result['deployment'] = self.deployment_status(current['image'], state)
            result['services'] = [{'service': (item['Config'].get('Labels') or {}).get('com.docker.compose.service'),
                                   'running': bool(item.get('State', {}).get('Running')),
                                   'health': item.get('State', {}).get('Health', {}).get('Status')}
                                  for item in self.containers()]
        print(json.dumps(result, ensure_ascii=False, indent=2))


@contextlib.contextmanager
def operation_lock(path):
    if path.is_symlink():
        raise Failure('Arquivo de trava inválido.')
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy('Outra instalação ou atualização está em execução.') from None
        yield
    finally:
        os.close(descriptor)


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description='Instalação e atualização assinada do Brasa · Mesa IA')
    commands = parser.add_subparsers(dest='command', required=True)
    check_origin = commands.add_parser('check-origin', help='Valida a origem HTTPS sem acessar a rede.')
    check_origin.add_argument('url')
    install = commands.add_parser('install')
    preflight = commands.add_parser('check-install', help='Confere os recursos locais antes de instalar o gerenciador.')
    for action in (install, preflight):
        action.add_argument('--adopt', type=Path)
        action.add_argument('--public-url', required=True)
    install.add_argument('--allow-busy', action='store_true')
    install.add_argument('--restaurant-profile', type=Path)
    restaurant = commands.add_parser('restaurant', help='Importa um perfil local do restaurante durante uma janela tranquila.')
    restaurant.add_argument('--file', type=Path, required=True)
    update = commands.add_parser('update')
    group = update.add_mutually_exclusive_group()
    group.add_argument('--automatic', action='store_true')
    group.add_argument('--allow-busy', action='store_true')
    group.add_argument('--accept-history-change', metavar='SHA', help='Aprova a migração para este commit assinado exato.')
    rollback = commands.add_parser('rollback')
    rollback.add_argument('--allow-busy', action='store_true')
    commands.add_parser('status')
    auto = commands.add_parser('auto-update')
    auto.add_argument('setting', choices=['on', 'off'])
    auto.add_argument('--at', metavar='HH:MM', help='Horário no fuso local do servidor.')
    args = parser.parse_args(argv)
    if args.command == 'check-origin':
        try:
            public_origin(args.url)
        except Failure as error:
            parser.exit(1, str(error) + '\n')
        return 0
    if os.geteuid() != 0:
        parser.exit(1, 'Execute este comando com sudo ou em um terminal root.\n')
    manager = Manager()
    try:
        if args.command == 'check-install':
            # Called while the shell bootstrap holds the shared operation lock.
            source = args.adopt.resolve() if args.adopt is not None else None
            manager.check_install(source, public_origin(args.public_url)[0], manager.read_state())
            return 0
        with operation_lock(manager.paths.lock):
            if args.command == 'install':
                manager.install(args.adopt, args.public_url, allow_busy=args.allow_busy, profile=args.restaurant_profile)
            elif args.command == 'restaurant':
                manager.configure_restaurant(args.file)
            elif args.command == 'update':
                manager.update(automatic=args.automatic, allow_busy=args.allow_busy, accept_history_change=args.accept_history_change)
            elif args.command == 'rollback':
                manager.rollback(allow_busy=args.allow_busy)
            elif args.command == 'auto-update':
                manager.auto_update(args.setting == 'on', args.at)
            else:
                manager.status()
    except Busy as error:
        print(str(error), file=sys.stderr)
        return 0 if args.command == 'update' and args.automatic else 2
    except (Failure, OSError, ValueError, KeyError, sqlite3.Error, KeyboardInterrupt) as error:
        print(str(error) if isinstance(error, Failure) else 'Operação interrompida. Execute sudo brasa status antes de tentar novamente; configurações e backups foram preservados.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
