"""Build a reproducible, credential-free Raspberry client archive using only stdlib."""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

PACKAGE_ROOT = 'brasa-mesa-ia-cliente'
CLIENT_FILES = (
    'README.md', 'brasa-mesa-cliente.service.example', 'client.py', 'config.example.json',
    'install.sh', 'kiosk.sh', 'requirements.txt', 'start.sh', 'updater.py', 'install-managed.sh',
)
PUBLIC_EXTENSIONS = {'.html', '.js', '.css', '.svg', '.png', '.jpg', '.jpeg', '.webp',
                     '.gif', '.avif', '.ico', '.woff', '.woff2', '.ttf', '.txt', '.md'}
PRIVATE_PARTS = {'data', 'backups', 'node_modules', '__pycache__', 'server', 'tests', 'secrets'}
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
MAX_FILES = 5000
SECRET_PATTERN = re.compile(rb'\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{20,}|brasa_(?:device|admin)_[A-Za-z0-9_-]{32,})')


def is_public_path(name: str) -> bool:
    path = PurePosixPath(name)
    if not name or '\\' in name or path.is_absolute() or name != path.as_posix():
        return False
    if any(part.startswith('.') or part.lower() in PRIVATE_PARTS for part in path.parts):
        return False
    lower = path.name.lower()
    if any(word in lower for word in ('secret', 'credential', 'device.json', 'config.json', 'password', 'token')):
        return False
    return path.suffix.lower() in PUBLIC_EXTENSIONS


def _contents(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError('O pacote aceita somente arquivos regulares: ' + path.name)
    if path.stat().st_size > limit:
        raise ValueError('Um arquivo excede o tamanho máximo permitido: ' + path.name)
    value = path.read_bytes()
    if len(value) > limit:
        raise ValueError('Um arquivo excede o tamanho máximo permitido: ' + path.name)
    if SECRET_PATTERN.search(value):
        raise ValueError('Foi detectado um possível segredo; o pacote não foi criado: ' + path.name)
    return value


def build_package(client_source: Path, web_dist: Path, output: Path) -> dict:
    client_source, web_dist, output = Path(client_source).resolve(), Path(web_dist).resolve(), Path(output)
    if not (web_dist / 'index.html').is_file():
        raise ValueError('A interface compilada precisa conter index.html.')
    entries = {}
    total_bytes = 0
    for name in CLIENT_FILES:
        entries[name] = _contents(client_source / name, MAX_UNCOMPRESSED_BYTES - total_bytes)
        total_bytes += len(entries[name])
    for path in sorted(web_dist.rglob('*')):
        if path.is_symlink():
            raise ValueError('Links simbólicos não são permitidos na interface compilada.')
        if not path.is_file():
            continue
        name = path.relative_to(web_dist).as_posix()
        if is_public_path(name):
            entries['web/' + name] = _contents(path, MAX_UNCOMPRESSED_BYTES - total_bytes)
            total_bytes += len(entries['web/' + name])
            if len(entries) > MAX_FILES:
                raise ValueError('O cliente excede o limite de arquivos.')
    if 'web/index.html' not in entries or len(entries) > MAX_FILES:
        raise ValueError('A interface compilada não é válida para o cliente.')
    if sum(len(value) for value in entries.values()) > MAX_UNCOMPRESSED_BYTES:
        raise ValueError('O cliente excede o limite de arquivos descompactados.')
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix='.client-package-', suffix='.zip', dir=output.parent)
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name, data in sorted(entries.items()):
                info = zipfile.ZipInfo(PACKAGE_ROOT + '/' + name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                mode = 0o755 if name.endswith('.sh') else 0o644
                info.external_attr = (stat.S_IFREG | mode) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        if temporary.stat().st_size > MAX_ARCHIVE_BYTES:
            raise ValueError('O pacote compactado excede o limite de 32 MiB.')
        temporary.chmod(0o644)
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)
    return {'sha256': hashlib.sha256(output.read_bytes()).hexdigest(), 'size_bytes': output.stat().st_size,
            'filename': 'brasa-mesa-ia-cliente.zip', 'files': len(entries)}


def main(argv=None):
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description='Gera o pacote público do cliente Raspberry sem credenciais.')
    parser.add_argument('--client-source', type=Path, default=root / 'raspberry')
    parser.add_argument('--web-dist', type=Path, default=root / 'dist')
    parser.add_argument('--output', type=Path, default=Path('/opt/brasa-updates/client.zip'))
    args = parser.parse_args(argv)
    try:
        result = build_package(args.client_source, args.web_dist, args.output)
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        parser.exit(1, str(error) + '\n')
    print('Cliente Raspberry empacotado: %s arquivos; SHA256 %s' % (result['files'], result['sha256']))


if __name__ == '__main__':
    main()
