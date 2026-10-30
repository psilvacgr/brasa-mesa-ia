"""Build explicit source/server and Raspberry client deliverables without runtime state."""
import hashlib
import importlib.util
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release_check', ROOT / 'scripts/check-release.py')
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
files = check.source_files()
problems = check.inspect(files + list((ROOT / 'raspberry/web').rglob('*.js')))
if problems:
    raise SystemExit('\n'.join(problems))
if not (ROOT / 'dist/index.html').is_file() or not (ROOT / 'raspberry/web/index.html').is_file():
    raise SystemExit('Execute npm run build:raspberry antes de empacotar.')
output = ROOT / 'outputs'
output.mkdir(exist_ok=True)
server_zip = output / 'brasa_mesa_ia_linux_v2.zip'
with zipfile.ZipFile(server_zip, 'w', zipfile.ZIP_DEFLATED) as archive:
    for path in files:
        archive.write(path, Path('brasa-mesa-ia') / path.relative_to(ROOT))
    for path in sorted((ROOT / 'dist').rglob('*')):
        if path.is_file():
            archive.write(path, Path('brasa-mesa-ia') / path.relative_to(ROOT))
client_zip = output / 'brasa_mesa_ia_raspberry_cliente_v2.zip'
allowed = {'client.py', 'requirements.txt', 'install.sh', 'start.sh', 'kiosk.sh',
           'config.example.json', 'brasa-mesa-cliente.service.example', 'README.md', 'updater.py', 'install-managed.sh'}
with zipfile.ZipFile(client_zip, 'w', zipfile.ZIP_DEFLATED) as archive:
    for name in sorted(allowed):
        path = ROOT / 'raspberry' / name
        archive.write(path, Path('brasa-mesa-ia-cliente') / name)
    for path in sorted((ROOT / 'raspberry/web').rglob('*')):
        if path.is_file():
            archive.write(path, Path('brasa-mesa-ia-cliente') / path.relative_to(ROOT / 'raspberry'))
for path in [server_zip, client_zip]:
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
    print(json.dumps({'file': str(path), 'bytes': path.stat().st_size,
                      'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}))
