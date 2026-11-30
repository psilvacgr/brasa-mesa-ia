"""Managed, per-user Brasa kiosk releases downloaded from the paired server.

This updater never accesses GitHub. The revocable device credential is read only
from the existing private pairing file, and is sent only to that HTTPS origin.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

PACKAGE_ROOT = 'brasa-mesa-ia-cliente'
PACKAGE_NAME = 'brasa-mesa-ia-cliente.zip'
SERVICE = 'brasa-mesa-cliente.service'
UPDATE_SERVICE = 'brasa-mesa-cliente-update.service'
TIMER = 'brasa-mesa-cliente-update.timer'
MAX_PACKAGE = 32 * 1024 * 1024
MAX_EXPANDED = 128 * 1024 * 1024
MAX_FILE = MAX_EXPANDED
MAX_FILES = 5000
ROOT_FILES = {
    'client.py', 'requirements.txt', 'install.sh', 'start.sh', 'kiosk.sh',
    'config.example.json', 'brasa-mesa-cliente.service.example', 'README.md',
    'updater.py', 'install-managed.sh',
}
REQUIRED = {'client.py', 'requirements.txt', 'updater.py', 'install-managed.sh', 'web/index.html'}
VERSION = re.compile(r'(?:[a-f0-9]{40}|[a-f0-9]{64})\Z')
PUBLIC_EXTENSIONS = {'.html', '.js', '.css', '.svg', '.png', '.jpg', '.jpeg', '.webp',
                     '.gif', '.avif', '.ico', '.woff', '.woff2', '.ttf', '.txt', '.md'}
PRIVATE_PARTS = {'data', 'backups', 'node_modules', '__pycache__', 'server', 'tests', 'secrets'}


class UpdateError(Exception):
    """An error safe to show without response bodies or private configuration."""


def default_base() -> Path:
    return Path.home() / '.local' / 'share' / 'brasa-mesa-ia'


def default_config() -> Path:
    return Path.home() / '.config' / 'brasa-mesa-ia' / 'device.json'


def private_directory(path: Path) -> None:
    if path.is_symlink():
        raise UpdateError('O diretório gerenciado não pode ser um link simbólico.')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.stat().st_uid != os.getuid():
        raise UpdateError('O diretório gerenciado pertence a outro usuário.')
    path.chmod(0o700)


@contextlib.contextmanager
def locked(base: Path):
    private_directory(base)
    path = base / '.update.lock'
    if path.is_symlink():
        raise UpdateError('Arquivo de bloqueio inválido.')
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise UpdateError('Outra instalação ou atualização já está em andamento.')
        yield
    finally:
        os.close(descriptor)


def public_origin(value: object) -> str:
    if not isinstance(value, str) or len(value) > 500 or value != value.strip() or '\\' in value or any(ord(c) < 33 for c in value):
        raise UpdateError('Configure a origem HTTPS válida do restaurante.')
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError:
        raise UpdateError('Origem do restaurante inválida.')
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment
            or port is not None and not 1 <= port <= 65535):
        raise UpdateError('O atualizador exige HTTPS válido, sem caminho ou credenciais na URL.')
    return value.rstrip('/')


def pairing(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise UpdateError('Pareie este usuário do Raspberry antes de atualizar.')
    metadata = path.stat()
    if metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_size > 8192:
        raise UpdateError('Proteja o pareamento com permissão 600 e o usuário do serviço.')
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (ValueError, UnicodeError):
        raise UpdateError('Pareamento inválido; configure novamente no administrador.')
    if not isinstance(value, dict):
        raise UpdateError('Pareamento inválido.')
    origin = public_origin(value.get('server_url'))
    token = value.get('device_token')
    if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{32,512}', token):
        raise UpdateError('Credencial do dispositivo inválida; pareie novamente.')
    return {'server_url': origin, 'device_token': token}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        return None


class Downloader:
    def __init__(self, config: dict, opener=None):
        self.origin = public_origin(config['server_url'])
        self.token = config['device_token']
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()))

    @contextlib.contextmanager
    def response(self, endpoint: str, accept: str):
        if endpoint not in ('manifest', 'package'):
            raise UpdateError('Rota de atualização inválida.')
        request = urllib.request.Request(self.origin + '/api/client-update/' + endpoint,
            headers={'Authorization': 'Bearer ' + self.token, 'Accept': accept})
        try:
            response = self.opener.open(request, timeout=60)
            if response.status != 200 or response.geturl() != request.full_url:
                response.close()
                raise UpdateError('O servidor não aceitou a atualização direta por HTTPS.')
            try:
                yield response
            finally:
                response.close()
        except (urllib.error.URLError, OSError):
            raise UpdateError('Não foi possível obter a atualização. Confira rede, certificado e pareamento.') from None

    def manifest(self) -> dict:
        with self.response('manifest', 'application/json') as response:
            data = response.read(16385)
        if len(data) > 16384:
            raise UpdateError('Manifesto de atualização muito grande.')
        try:
            result = json.loads(data)
        except (ValueError, UnicodeError):
            raise UpdateError('Manifesto de atualização inválido.')
        return validate_manifest(result)

    def package(self, manifest: dict, destination: Path) -> None:
        digest, size = hashlib.sha256(), 0
        with self.response('package', 'application/zip') as response, destination.open('xb') as output:
            header = response.headers.get('Content-Length')
            if header is not None and (not header.isdecimal() or int(header) != manifest['size_bytes']):
                raise UpdateError('Tamanho anunciado do pacote é inválido.')
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > manifest['size_bytes'] or size > MAX_PACKAGE:
                    raise UpdateError('O pacote ultrapassou o tamanho permitido.')
                digest.update(chunk)
                output.write(chunk)
        if size != manifest['size_bytes'] or digest.hexdigest() != manifest['sha256']:
            raise UpdateError('A integridade do pacote não foi confirmada; a versão atual foi preservada.')


def validate_manifest(value: object) -> dict:
    if (not isinstance(value, dict) or type(value.get('protocol')) is not int or value['protocol'] != 1
            or not isinstance(value.get('version'), str) or not VERSION.fullmatch(value['version'])
            or not isinstance(value.get('sha256'), str) or not re.fullmatch(r'[a-f0-9]{64}', value['sha256'])
            or type(value.get('size_bytes')) is not int or not 1 <= value['size_bytes'] <= MAX_PACKAGE
            or value.get('filename') != PACKAGE_NAME):
        raise UpdateError('Manifesto incompatível ou inválido.')
    return {key: value[key] for key in ('protocol', 'version', 'sha256', 'size_bytes', 'filename')}


def allowed_name(name: str) -> bool:
    path = PurePosixPath(name)
    if (not name or path.is_absolute() or path.as_posix() != name or '\\' in name or ':' in name
            or any(part in ('', '.', '..') or part.startswith('.') for part in path.parts)
            or any(ord(character) < 32 for character in name)):
        return False
    if name in ROOT_FILES:
        return True
    return (name.startswith('web/') and len(path.parts) > 1
            and not any(part.lower() in PRIVATE_PARTS for part in path.parts[1:])
            and not any(word in path.name.lower() for word in ('secret', 'credential', 'device.json', 'config.json', 'password', 'token'))
            and path.suffix.lower() in PUBLIC_EXTENSIONS)


def extract_package(archive_path: Path, target: Path) -> None:
    target.mkdir(mode=0o700)
    try:
        with zipfile.ZipFile(archive_path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_FILES:
                raise UpdateError('O pacote contém arquivos demais.')
            seen, names, total = set(), set(), 0
            for item in entries:
                if item.filename in seen or item.flag_bits & 1:
                    raise UpdateError('O pacote contém entradas duplicadas ou criptografadas.')
                seen.add(item.filename)
                kind = stat.S_IFMT(item.external_attr >> 16)
                if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise UpdateError('Links e arquivos especiais não são aceitos no pacote.')
                if not item.filename.startswith(PACKAGE_ROOT + '/'):
                    raise UpdateError('Estrutura do pacote inválida.')
                name = item.filename[len(PACKAGE_ROOT) + 1:]
                if item.is_dir():
                    directory = name.rstrip('/')
                    parts = PurePosixPath(directory)
                    if directory and (not directory.startswith('web') or '\\' in directory or parts.is_absolute()
                                      or directory != parts.as_posix() or any(part.startswith('.') or part.lower() in PRIVATE_PARTS for part in parts.parts)):
                        raise UpdateError('Diretório não permitido no pacote.')
                    continue
                if not allowed_name(name):
                    raise UpdateError('O pacote contém arquivo não permitido no cliente.')
                total += item.file_size
                if item.file_size > MAX_FILE or total > MAX_EXPANDED:
                    raise UpdateError('O conteúdo descompactado ultrapassa o limite permitido.')
                names.add(name)
                destination = target / name
                destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with archive.open(item) as incoming, destination.open('xb') as outgoing:
                    size = 0
                    while chunk := incoming.read(65536):
                        size += len(chunk)
                        if size > item.file_size or size > MAX_FILE:
                            raise UpdateError('Arquivo descompactado inválido.')
                        outgoing.write(chunk)
                destination.chmod(0o755 if name.endswith('.sh') else 0o600)
            if not REQUIRED.issubset(names):
                raise UpdateError('O pacote não contém todos os arquivos necessários.')
    except (zipfile.BadZipFile, RuntimeError, OSError):
        raise UpdateError('O pacote não pôde ser validado ou extraído.') from None


def copy_source(source: Path, target: Path) -> str:
    source = source.resolve()
    selected = []
    for name in sorted(ROOT_FILES):
        path = source / name
        if path.is_symlink():
            raise UpdateError('O pacote inicial não pode conter links simbólicos.')
        if path.is_file():
            selected.append((name, path))
    web = source / 'web'
    if web.is_symlink():
        raise UpdateError('A interface inicial não pode ser um link simbólico.')
    for path in sorted(web.rglob('*')):
        name = path.relative_to(source).as_posix()
        if path.is_symlink():
            raise UpdateError('A interface inicial não pode conter links simbólicos.')
        if path.is_file():
            if not allowed_name(name):
                raise UpdateError('A interface inicial contém arquivo não permitido.')
            selected.append((name, path))
    if not REQUIRED.issubset({name for name, path in selected}):
        raise UpdateError('Use o pacote completo do cliente Raspberry, incluindo a interface compilada.')
    target.mkdir(mode=0o700)
    digest = hashlib.sha256()
    for name, path in selected:
        content = path.read_bytes()
        digest.update(name.encode() + b'\0' + len(content).to_bytes(8, 'big') + content)
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination.write_bytes(content)
        destination.chmod(0o755 if name.endswith('.sh') else 0o600)
    return digest.hexdigest()


def run(command: list[str], **kwargs) -> None:
    try:
        subprocess.run(command, check=True, **kwargs)
    except (subprocess.CalledProcessError, OSError):
        raise UpdateError('Uma etapa local falhou; confira o serviço e as dependências do Raspberry.') from None


def build_venv(release: Path) -> None:
    requirements = (release / 'requirements.txt').read_text(encoding='utf-8')
    lines = [line.strip() for line in requirements.splitlines() if line.strip() and not line.lstrip().startswith('#')]
    if not lines or len(lines) > 30 or any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*==[A-Za-z0-9][A-Za-z0-9_.+-]*', line) for line in lines):
        raise UpdateError('As dependências do cliente precisam ter versões fixas e não podem conter URLs ou opções.')
    run([sys.executable, '-m', 'venv', '--system-site-packages', str(release / '.venv')])
    environment = {key: value for key, value in os.environ.items() if key not in ('OPENAI_API_KEY', 'GITHUB_TOKEN', 'GH_TOKEN')}
    environment.update(PIP_CONFIG_FILE=os.devnull, PIP_INDEX_URL='https://pypi.org/simple', PIP_EXTRA_INDEX_URL='')
    run([str(release / '.venv/bin/python'), '-m', 'pip', '--disable-pip-version-check',
         'install', '--no-input', '-r', str(release / 'requirements.txt')], env=environment)
    run([str(release / '.venv/bin/python'), '-m', 'py_compile', str(release / 'client.py'), str(release / 'updater.py')])


def current_release(base: Path) -> Path | None:
    current = base / 'current'
    if not current.exists() and not current.is_symlink():
        return None
    if not current.is_symlink():
        raise UpdateError('O caminho current precisa ser o link gerenciado do cliente.')
    target = current.resolve(strict=True)
    releases = (base / 'releases').resolve()
    if target.parent != releases or target.is_symlink() or not target.is_dir():
        raise UpdateError('O link da versão atual aponta para um destino inválido.')
    return target


def set_current(base: Path, release: Path) -> None:
    if release.resolve().parent != (base / 'releases').resolve():
        raise UpdateError('Destino da versão inválido.')
    temporary = base / ('.current-' + uuid.uuid4().hex)
    try:
        temporary.symlink_to(Path('releases') / release.name, target_is_directory=True)
        os.replace(temporary, base / 'current')
    finally:
        temporary.unlink(missing_ok=True)


def local_health_url() -> str:
    port = os.getenv('MESA_LOCAL_PORT', '8080')
    if not re.fullmatch(r'[0-9]{1,5}', port) or not 1024 <= int(port) <= 65535:
        raise UpdateError('MESA_LOCAL_PORT precisa estar entre 1024 e 65535.')
    return f'http://127.0.0.1:{int(port)}/healthz'


def wait_healthy(version: str, timeout: float = 45, opener=None) -> bool:
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            request = urllib.request.Request(local_health_url())
            with opener.open(request, timeout=2) as response:
                data = response.read(2048)
                payload = json.loads(data)
                if response.status == 200 and payload.get('status') == 'ok' and payload.get('revision') == version:
                    return True
        except (OSError, urllib.error.URLError, ValueError):
            pass
        time.sleep(0.5)
    return False


def quiet_client(opener=None) -> bool:
    """Fail closed when a kiosk is active or its activity signal is unavailable."""
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(local_health_url(), timeout=2) as response:
            payload = json.loads(response.read(2048))
            age = payload.get('last_activity_age_seconds')
            return response.status == 200 and payload.get('status') == 'ok' and (
                'last_activity_age_seconds' in payload and
                (age is None or type(age) in (int, float) and math.isfinite(age) and age >= 600))
    except (OSError, urllib.error.URLError, ValueError, AttributeError):
        return False


def activate(base: Path, release: Path, version: str, *, restart=None, healthy=None) -> None:
    previous = current_release(base)
    restart = restart or (lambda: run(['systemctl', '--user', 'restart', SERVICE]))
    healthy = healthy or wait_healthy
    set_current(base, release)
    try:
        restart()
        if not healthy(version):
            raise UpdateError('A nova versão não respondeu à verificação local.')
    except Exception:
        if previous is not None:
            set_current(base, previous)
            restart()
            old_version = (previous / 'REVISION').read_text().strip()
            if not healthy(old_version):
                raise UpdateError('A atualização falhou e o serviço anterior também precisa de verificação.') from None
        else:
            run(['systemctl', '--user', 'stop', SERVICE])
            (base / 'current').unlink(missing_ok=True)
        raise UpdateError('Atualização não aplicada; a versão anterior foi preservada e reativada.') from None


def unit_quote(value: Path | str) -> str:
    text = str(value)
    if any(ord(c) < 32 for c in text):
        raise UpdateError('Caminho de instalação inválido.')
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'


def update_time(value: str) -> str:
    if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', value):
        raise UpdateError('Escolha o horário local no formato HH:MM, entre 00:00 e 23:59.')
    return value


def set_auto_update(enabled: bool, at: str | None = None, units: Path | None = None) -> None:
    directory = units or Path.home() / '.config/systemd/user'
    path = directory / TIMER
    if path.is_symlink():
        raise UpdateError('O arquivo de agendamento não pode ser um link simbólico.')
    if at is not None:
        if not enabled:
            raise UpdateError('Use --at apenas para habilitar ou alterar o horário.')
        update_time(at)
        directory.mkdir(parents=True, exist_ok=True)
        unit = f'''[Unit]
Description=Verificar atualizacao do cliente Brasa diariamente

[Timer]
OnCalendar=*-*-* {at}:00
Persistent=false
RandomizedDelaySec=300
Unit={UPDATE_SERVICE}

[Install]
WantedBy=timers.target
'''
        with tempfile.NamedTemporaryFile('w', dir=directory, delete=False, encoding='utf-8') as output:
            temporary = Path(output.name)
            try:
                output.write(unit)
                output.flush()
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        run(['systemctl', '--user', 'daemon-reload'])
    if not path.is_file():
        if enabled:
            raise UpdateError('Informe o horário local na primeira ativação: auto-update on --at HH:MM.')
        return
    if enabled:
        run(['systemctl', '--user', 'enable', TIMER])
        run(['systemctl', '--user', 'restart', TIMER])
    else:
        run(['systemctl', '--user', 'disable', '--now', TIMER])


def install_units(base: Path, config: Path, directory: Path | None = None, bin_directory: Path | None = None) -> None:
    units = directory or Path.home() / '.config/systemd/user'
    units.mkdir(parents=True, exist_ok=True)
    python = unit_quote(base / 'current/.venv/bin/python')
    client = unit_quote(base / 'current/client.py')
    updater = unit_quote(base / 'current/updater.py')
    cfg, root = unit_quote(config), unit_quote(base)
    values = {
        SERVICE: f'''[Unit]
Description=Brasa Mesa IA - cliente de mesa
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart={python} {client} --config {cfg} serve
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
UMask=0077
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
''',
        UPDATE_SERVICE: f'''[Unit]
Description=Atualizar cliente Brasa pelo servidor pareado
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart={python} {updater} --base {root} --config {cfg} update
NoNewPrivileges=true
PrivateTmp=true
UMask=0077
''',
    }
    for name, value in values.items():
        path = units / name
        if path.is_symlink():
            raise UpdateError('O arquivo de serviço não pode ser um link simbólico.')
        path.write_text(value, encoding='utf-8')
        path.chmod(0o600)
    bins = bin_directory or Path.home() / '.local/bin'
    bins.mkdir(parents=True, exist_ok=True)
    wrapper = bins / 'brasa-cliente'
    if wrapper.is_symlink():
        raise UpdateError('O atalho brasa-cliente não pode ser um link simbólico.')
    wrapper.write_text('#!/bin/sh\nexec ' + ' '.join(shlex.quote(str(v)) for v in
        [base / 'current/.venv/bin/python', base / 'current/updater.py', '--base', base, '--config', config]) + ' "$@"\n')
    wrapper.chmod(0o700)


def receipt(release: Path) -> dict:
    try:
        value = json.loads((release / 'release.json').read_text())
        if not isinstance(value, dict) or not VERSION.fullmatch(value.get('version', '')):
            raise ValueError()
        return value
    except (OSError, ValueError, TypeError):
        raise UpdateError('Metadados da versão instalada inválidos.')


def finish_release(base: Path, stage: Path, metadata: dict) -> Path:
    destination = base / 'releases' / metadata['sha256']
    if destination.exists() or destination.is_symlink():
        if destination.is_symlink() or not destination.is_dir() or current_release(base) == destination:
            raise UpdateError('Destino da versão inválido ou em uso.')
        # A failed health check must not prevent a safe retry of the same hash.
        destination.rename(destination.with_name('.previous-attempt-' + destination.name + '-' + uuid.uuid4().hex))
    (stage / 'REVISION').write_text(metadata['version'] + '\n')
    (stage / 'release.json').write_text(json.dumps({**metadata, 'installed_at': datetime.now(timezone.utc).isoformat()}) + '\n')
    stage.rename(destination)
    # Build at the final inactive path: venv shebangs contain absolute paths.
    try:
        build_venv(destination)
    except Exception:
        destination.rename(destination.with_name('.failed-build-' + destination.name + '-' + uuid.uuid4().hex))
        raise
    return destination


def prepare_release(base: Path, archive: Path, metadata: dict) -> Path:
    private_directory(base / 'releases')
    stage = base / ('.staging-' + uuid.uuid4().hex)
    try:
        extract_package(archive, stage)
        return finish_release(base, stage, metadata)
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def update(base: Path, config_path: Path, *, downloader=None, activate_release=None,
           check_only=False, allow_busy=False, idle_checker=None) -> bool:
    with locked(base):
        installed = current_release(base)
        if installed is None:
            raise UpdateError('Instale o cliente gerenciado antes de atualizar.')
        idle_checker = idle_checker or quiet_client
        if not allow_busy and not idle_checker():
            print('O totem está em uso ou sem sinal de quietude; atualização adiada.')
            return False
        config = pairing(config_path)
        downloader = downloader or Downloader(config)
        metadata = validate_manifest(downloader.manifest())
        if receipt(installed).get('sha256') == metadata['sha256']:
            print('O cliente já está atualizado.')
            return False
        if check_only:
            print('Há uma atualização disponível: ' + metadata['version'])
            return True
        with tempfile.TemporaryDirectory(prefix='.download-', dir=base) as temporary:
            archive = Path(temporary) / 'client.zip'
            downloader.package(metadata, archive)
            # Validate the bytes even when a custom downloader is supplied.
            if archive.stat().st_size != metadata['size_bytes'] or hashlib.sha256(archive.read_bytes()).hexdigest() != metadata['sha256']:
                raise UpdateError('A integridade do pacote não foi confirmada.')
            target = prepare_release(base, archive, metadata)
        if not allow_busy and not idle_checker():
            print('O atendimento começou durante a preparação; a versão atual foi preservada.')
            return False
        (activate_release or activate)(base, target, metadata['version'])
        print('Cliente atualizado: ' + metadata['version'])
        return True


def install(base: Path, config_path: Path, source: Path, server: str | None, auto_update_at: str | None = None) -> None:
    if auto_update_at is not None:
        update_time(auto_update_at)
    with locked(base):
        previous = current_release(base)
        if previous is not None:
            raise UpdateError('O cliente gerenciado já está instalado. Use brasa-cliente update.')
        private_directory(base / 'releases')
        stage = base / ('.staging-' + uuid.uuid4().hex)
        try:
            digest = copy_source(source, stage)
            target = finish_release(base, stage, {'protocol': 1, 'version': digest, 'sha256': digest,
                                                 'size_bytes': 0, 'filename': PACKAGE_NAME})
        finally:
            if stage.exists():
                shutil.rmtree(stage)
        if config_path.exists():
            configured = pairing(config_path)
            if server is not None and public_origin(server) != configured['server_url']:
                raise UpdateError('O pareamento existente aponta para outro servidor. Use pair --replace conscientemente.')
        elif server is not None:
            run([str(target / '.venv/bin/python'), str(target / 'client.py'), '--config', str(config_path),
                 'pair', '--server', public_origin(server)])
        install_units(base, config_path)
        run(['systemctl', '--user', 'daemon-reload'])
        try:
            activate(base, target, digest)
        except Exception:
            run(['systemctl', '--user', 'disable', SERVICE])
            raise
        run(['systemctl', '--user', 'enable', SERVICE])
        if auto_update_at is not None:
            set_auto_update(True, auto_update_at)
        print('Cliente gerenciado instalado. Use kiosk.sh para abrir o Chromium neste equipamento.')
        if not config_path.exists():
            print('Conclua o pareamento com brasa-cliente pair --server https://IP:PORTA.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, default=default_base())
    parser.add_argument('--config', type=Path, default=default_config())
    commands = parser.add_subparsers(dest='command', required=True)
    install_parser = commands.add_parser('install')
    install_parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parent)
    install_parser.add_argument('--server')
    schedule = install_parser.add_mutually_exclusive_group()
    schedule.add_argument('--auto-update-at', metavar='HH:MM', help='Ativar verificação diária nesse horário local.')
    schedule.add_argument('--no-auto-update', action='store_true', help=argparse.SUPPRESS)
    update_parser = commands.add_parser('update')
    update_parser.add_argument('--check-only', action='store_true')
    update_parser.add_argument('--allow-busy', action='store_true', help='Interromper atendimento somente por decisão explícita do operador.')
    commands.add_parser('status')
    pair_parser = commands.add_parser('pair')
    pair_parser.add_argument('--server', required=True)
    pair_parser.add_argument('--replace', action='store_true')
    auto_parser = commands.add_parser('auto-update')
    auto_parser.add_argument('state', choices=('on', 'off'))
    auto_parser.add_argument('--at', metavar='HH:MM')
    args = parser.parse_args(argv)
    try:
        if os.geteuid() == 0:
            raise UpdateError('Execute como o usuário da sessão gráfica do Raspberry, sem sudo.')
        base, config = args.base.absolute(), args.config.absolute()
        if args.command == 'install':
            install(base, config, args.source, args.server, args.auto_update_at)
        elif args.command == 'update':
            update(base, config, check_only=args.check_only, allow_busy=args.allow_busy)
        elif args.command == 'status':
            active = current_release(base)
            print(json.dumps({'installed': active is not None, 'release': receipt(active) if active else None,
                              'paired': config.is_file()}, ensure_ascii=False))
        elif args.command == 'auto-update':
            set_auto_update(args.state == 'on', args.at)
        else:
            active = current_release(base)
            if active is None:
                raise UpdateError('Instale o cliente gerenciado primeiro.')
            command = [str(active / '.venv/bin/python'), str(active / 'client.py'), '--config', str(config),
                       'pair', '--server', public_origin(args.server)]
            if args.replace:
                command.append('--replace')
            run(command)
            run(['systemctl', '--user', 'restart', SERVICE])
    except (UpdateError, OSError) as error:
        print(str(error) if isinstance(error, UpdateError) else 'Falha local de instalação ou atualização.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
