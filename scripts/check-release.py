"""Select reviewed source files and check their contents without displaying secrets."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy.package_client import MAX_UNCOMPRESSED_BYTES, regular_bytes, web_files


def source_files():
    manifest = regular_bytes(ROOT, 'scripts/release-files.txt').decode().splitlines()
    if len(manifest) != len(set(manifest)) or 'scripts/release-files.txt' not in manifest:
        raise ValueError('Manifesto de fontes inválido.')
    # Keep the relative names for validation before any filesystem access.
    return [ROOT / name for name in manifest]


def checked_source(path, remaining=MAX_UNCOMPRESSED_BYTES):
    name = path.relative_to(ROOT).as_posix()
    lower = path.name.lower()
    if (lower.startswith('.env') and name != '.env.example'
            or lower in {'config.json', 'device.json'} or path.suffix.lower() in {
                '.pem', '.key', '.p12', '.pfx', '.db', '.sqlite', '.sqlite3', '.log', '.bak'}):
        raise ValueError(name + ': arquivo de execução ou credencial não permitido')
    data = regular_bytes(ROOT, name, remaining)
    if name == 'package-lock.json':
        packages = json.loads(data).get('packages', {})
        for package, entry in packages.items():
            resolved = str(entry.get('resolved', ''))
            if ((package and not package.startswith('node_modules/')) or entry.get('link')
                    or resolved.startswith(('../', '/', 'file:'))):
                raise ValueError('package-lock.json: dependência local não distribuível')
    if name == '.env.example':
        for line in data.decode().splitlines():
            key, _, value = line.partition('=')
            if key.strip() in {'OPENAI_API_KEY', 'ADMIN_TOKEN', 'ADMIN_PASSWORD', 'DEVICE_TOKEN'} and value.strip():
                raise ValueError('.env.example: campo sensível deve ficar vazio')
    if name == 'raspberry/config.example.json':
        config = json.loads(data)
        if not isinstance(config, dict) or set(config) - {'server_url', 'gpio_pin'}:
            raise ValueError('raspberry/config.example.json: campos inesperados')
    return data


def inspect(files):
    failures = []
    selected = set(files)
    for name in ('package-lock.json', '.env.example', 'raspberry/config.example.json'):
        if (ROOT / name).exists():
            selected.add(ROOT / name)
    for path in sorted(selected):
        try:
            checked_source(path)
        except (OSError, ValueError) as error:
            failures.append(str(error))
    return failures


if __name__ == '__main__':
    try:
        files = source_files()
        for directory in ('dist', 'raspberry/web'):
            web = ROOT / directory
            if web.exists():
                files.extend(web / name for name in web_files(web))
        failures = inspect(files)
    except (OSError, ValueError) as error:
        sys.exit(str(error))
    if failures:
        sys.exit('\n'.join(failures))
    print(f'PASS: {len(files)} entradas de distribuição verificadas.')
