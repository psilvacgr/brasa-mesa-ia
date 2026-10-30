"""Check selected release files without printing any matching secret values."""
from pathlib import Path
import json
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRS = ('app', 'lib', 'web', 'public', 'server', 'raspberry', 'deploy', 'docs', 'scripts', 'tests', 'installer')
ROOT_FILES = ('.gitignore', '.dockerignore', '.env.example', 'README.md', 'SECURITY.md', 'Dockerfile',
              'compose.yaml', 'compose.https.yaml', 'compose.ip.yaml', 'package.json', 'package-lock.json',
              'tsconfig.json', 'vite.config.ts', 'postcss.config.mjs')
EXCLUDED = {'.git', 'node_modules', '.venv', '__pycache__', '.pytest_cache', 'data', 'backups', 'outputs'}
PATTERNS = [re.compile(rb'sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{32,}'),
            re.compile(rb'gh[pousr]_[A-Za-z0-9]{30,}'), re.compile(rb'github_pat_[A-Za-z0-9_]{40,}'),
            re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----')]

def source_files():
    result = [ROOT / name for name in ROOT_FILES if (ROOT / name).is_file()]
    for directory in SOURCE_DIRS:
        for path in (ROOT / directory).rglob('*'):
            relative = path.relative_to(ROOT)
            if not path.is_file() or path.is_symlink() or any(part in EXCLUDED for part in relative.parts):
                continue
            if relative.parts[:2] == ('raspberry', 'web'):
                continue
            if path.suffix in {'.pyc', '.log'}:
                continue
            result.append(path)
    return sorted(set(result))

def inspect(files):
    failures = []
    lock = ROOT / 'package-lock.json'
    if lock.is_file():
        packages = json.loads(lock.read_text()).get('packages', {})
        for name, entry in packages.items():
            resolved = str(entry.get('resolved', ''))
            if (name and not name.startswith('node_modules/')) or entry.get('link') or resolved.startswith(('../', '/', 'file:')):
                failures.append('package-lock.json: dependência local não distribuível: ' + name)
    for path in files:
        name = path.name
        relative = path.relative_to(ROOT)
        if (name.startswith('.env') and name != '.env.example') or name in {'config.json', 'device.json'} or path.suffix in {'.pem', '.key', '.sqlite', '.sqlite3', '.db'}:
            failures.append(str(relative) + ': arquivo de execução ou credencial não permitido')
        data = path.read_bytes()
        if any(pattern.search(data) for pattern in PATTERNS):
            failures.append(str(relative) + ': padrão de credencial detectado; valor omitido')
    example = ROOT / '.env.example'
    if example.is_file():
        for line in example.read_text().splitlines():
            key, separator, value = line.partition('=')
            if separator and key.strip() in {'OPENAI_API_KEY', 'ADMIN_TOKEN', 'ADMIN_PASSWORD', 'DEVICE_TOKEN'} and value.strip():
                failures.append('.env.example: campo sensível deve ficar vazio')
    config = ROOT / 'raspberry/config.example.json'
    if config.is_file() and any(key in json.loads(config.read_text()) for key in ['device_token', 'password', 'OPENAI_API_KEY']):
        failures.append('raspberry/config.example.json: modelo deve conter apenas configuração pública')
    return failures

if __name__ == '__main__':
    files = source_files()
    failures = inspect(files + list((ROOT / 'dist').rglob('*.js')))
    if failures:
        print('\n'.join(failures), file=sys.stderr)
        raise SystemExit(1)
    print(f'PASS: {len(files)} arquivos de fonte selecionados; nenhum segredo reconhecido ou estado de execução incluído.')
