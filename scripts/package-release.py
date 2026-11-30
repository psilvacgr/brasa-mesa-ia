"""Package only reviewed source files and the assets emitted by the frontend build."""
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy.package_client import MAX_UNCOMPRESSED_BYTES, PACKAGE_ROOT, client_entries, regular_bytes, web_files, write_archive

spec = importlib.util.spec_from_file_location('release_check', ROOT / 'scripts/check-release.py')
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def build_release():
    root = check.ROOT
    # Validate both snapshots before replacing either published file.
    client = client_entries(root / 'raspberry', root / 'raspberry/web')
    server = {}
    remaining = MAX_UNCOMPRESSED_BYTES
    for path in check.source_files():
        name = path.relative_to(root).as_posix()
        data = check.checked_source(path, remaining)
        server[name] = data
        remaining -= len(data)

    dist = root / 'dist'
    names = web_files(dist)
    client_ui = {name[4:] for name in client if name.startswith('web/')}
    if client_ui != set(names):
        raise ValueError('As interfaces diferem; execute npm run build:raspberry.')
    for name in ['.vite/manifest.json', *names]:
        data = regular_bytes(dist, name, remaining)
        if name in client_ui and data != client['web/' + name]:
            raise ValueError('As interfaces diferem; execute npm run build:raspberry.')
        server['dist/' + name] = data
        remaining -= len(data)
    output = root / 'outputs'
    if output.is_symlink():
        raise ValueError('A pasta de saída não pode ser um link simbólico.')
    output.mkdir(exist_ok=True)
    archives = [('brasa_mesa_ia_linux_v2.zip', 'brasa-mesa-ia', server),
                ('brasa_mesa_ia_raspberry_cliente_v2.zip', PACKAGE_ROOT, client)]
    with TemporaryDirectory(dir=output) as staging:
        for filename, prefix, entries in archives:
            write_archive(Path(staging) / filename, prefix, entries)
        for filename, _, _ in archives:
            target = output / filename
            os.replace(Path(staging) / filename, target)
            print(json.dumps({'file': str(target), 'bytes': target.stat().st_size,
                              'sha256': hashlib.sha256(target.read_bytes()).hexdigest()}))


if __name__ == '__main__':
    try:
        build_release()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
