"""Build a reproducible, credential-free Raspberry client archive using only stdlib."""
from __future__ import annotations

import argparse
import hashlib
import json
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
SOURCE_MANIFEST = Path(__file__).resolve().parents[1] / 'scripts/release-files.txt'
SECRET_PATTERN = re.compile(
    rb'\b(?:sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}|brasa_(?:device|admin)_[A-Za-z0-9_-]{32,}'
    rb'|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})'
    rb'|-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----'
)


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


def regular_bytes(root: Path, name: str, limit: int = MAX_UNCOMPRESSED_BYTES) -> bytes:
    relative = PurePosixPath(name)
    if (not relative.parts or relative.is_absolute() or name != relative.as_posix()
            or '..' in relative.parts or '\\' in name or ':' in name):
        raise ValueError('Nome de arquivo inválido no pacote.')
    path = root
    if root.is_symlink():
        raise ValueError('A pasta de entrada não pode ser um link simbólico.')
    for part in relative.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError('Link simbólico não permitido no pacote: ' + name)
    if not path.is_file() or path.stat().st_size > limit:
        raise ValueError('Arquivo ausente, irregular ou muito grande: ' + name)
    with path.open('rb') as source:
        value = source.read(limit + 1)
    if len(value) > limit:
        raise ValueError('Arquivo muito grande: ' + name)
    if SECRET_PATTERN.search(value):
        raise ValueError('Possível credencial em ' + name + '; valor omitido.')
    return value


def web_files(root: Path) -> list[str]:
    # Vite does not list index.html or publicDir in its chunk manifest.
    # Never classify arbitrary files already in dist/ as compiler output.
    manifest = json.loads(regular_bytes(root, '.vite/manifest.json', 1024 * 1024))
    if not isinstance(manifest, dict) or 'index.html' not in manifest:
        raise ValueError('Manifesto Vite inválido; recompile a interface.')
    # Text under web/ is accepted by already deployed Raspberry updaters.
    names = {'index.html', 'LICENSE.txt', 'THIRD-PARTY-NOTICES.md', 'TAILWIND-LICENSE.txt'}
    for source in SOURCE_MANIFEST.read_text(encoding='utf-8').splitlines():
        if source.startswith('public/'):
            name = source.removeprefix('public/')
            if not is_public_path(name):
                raise ValueError('Caminho público inválido no manifesto de fontes.')
            if (root / name).exists():
                names.add(name)
    for chunk in manifest.values():
        if not isinstance(chunk, dict) or not isinstance(chunk.get('file'), str):
            raise ValueError('Entrada inválida no manifesto Vite.')
        for field in ('css', 'assets'):
            if not isinstance(chunk.get(field, []), list):
                raise ValueError('Lista de ativos inválida no manifesto Vite.')
        for name in [chunk['file'], *chunk.get('css', []), *chunk.get('assets', [])]:
            if not isinstance(name, str) or not name.startswith('assets/') or not is_public_path(name):
                raise ValueError('Ativo inesperado no manifesto Vite.')
            names.add(name)
    return sorted(names)


def check_device_template(data: bytes) -> None:
    if json.loads(data) != {'server_url': '', 'gpio_pin': None}:
        raise ValueError('O modelo do totem deve ter origem vazia e GPIO desativado.')


def client_entries(client_source: Path, web_dist: Path) -> dict[str, bytes]:
    entries = {}
    total_bytes = 0
    for name in CLIENT_FILES:
        data = regular_bytes(client_source, name, MAX_UNCOMPRESSED_BYTES - total_bytes)
        if name == 'config.example.json':
            check_device_template(data)
        entries[name] = data
        total_bytes += len(data)
    for name in web_files(web_dist):
        data = regular_bytes(web_dist, name, MAX_UNCOMPRESSED_BYTES - total_bytes)
        if name == 'LICENSE.txt' and data != regular_bytes(SOURCE_MANIFEST.parent.parent, 'LICENSE'):
            raise ValueError('A licença da interface precisa corresponder ao arquivo LICENSE do projeto.')
        if name in {'THIRD-PARTY-NOTICES.md', 'TAILWIND-LICENSE.txt'} and not data.strip():
            raise ValueError('A lista de licenças de dependências está vazia.')
        entries['web/' + name] = data
        total_bytes += len(data)
        if len(entries) > MAX_FILES:
            raise ValueError('O cliente excede o limite de arquivos.')
    return entries


def write_archive(output: Path, prefix: str, entries: dict[str, bytes]) -> None:
    """Create a ZIP from the exact byte snapshots checked before publication."""
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix='.client-package-', suffix='.zip', dir=output.parent)
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name, data in sorted(entries.items()):
                info = zipfile.ZipInfo(prefix + '/' + name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                mode = 0o755 if name.endswith('.sh') else 0o644
                info.external_attr = (stat.S_IFREG | mode) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        with zipfile.ZipFile(temporary) as completed:
            if completed.testzip() is not None:
                raise ValueError('Falha de integridade no arquivo ZIP.')
        if temporary.stat().st_size > MAX_ARCHIVE_BYTES:
            raise ValueError('O pacote compactado excede o limite de 32 MiB.')
        temporary.chmod(0o644)
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


def build_package(client_source: Path, web_dist: Path, output: Path) -> dict:
    entries = client_entries(Path(client_source), Path(web_dist))
    write_archive(output, PACKAGE_ROOT, entries)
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
