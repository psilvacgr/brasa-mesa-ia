"""Restore a validated SQLite snapshot only after the application service is stopped.

Default mode validates only. --apply and --service-stopped are both required to write.
The current database is preserved as a consistent pre-restore snapshot.
"""
import argparse
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def open_readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)


def validate(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError('Backup must be an existing regular, non-symlink file.')
    with open_readonly(path) as connection:
        if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('SQLite integrity check failed.')
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'sessions', 'orders', 'calls'}.issubset(tables):
            raise ValueError('The snapshot does not contain the Brasa application tables.')


def restore(source, target):
    validate(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise ValueError('Database target must not be a symlink.')
    if source.resolve() == target.resolve():
        raise ValueError('Source and target must be different files.')
    if target.exists():
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        saved = target.with_name(target.name + '.before-restore-' + stamp)
        with open_readonly(target) as current, sqlite3.connect(saved) as snapshot:
            current.backup(snapshot)
        saved.chmod(0o600)
    descriptor, temporary = tempfile.mkstemp(prefix='.brasa-restore-', dir=target.parent)
    os.close(descriptor)
    staging = Path(temporary)
    try:
        with open_readonly(source) as original, sqlite3.connect(staging) as destination:
            original.backup(destination)
        staging.chmod(0o600)
        validate(staging)
        for suffix in ('-wal', '-shm'):
            sidecar = Path(str(target) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        os.replace(staging, target)
    finally:
        if staging.exists():
            staging.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('backup', type=Path)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--service-stopped', action='store_true')
    args = parser.parse_args()
    validate(args.backup)
    if not args.apply:
        print('Snapshot valid. No data was changed.')
        return
    if not args.service_stopped:
        parser.error('Stop the app service, then pass --service-stopped to acknowledge it.')
    target = Path(os.environ.get('MESA_DB_PATH', '/data/mesa.sqlite3'))
    restore(args.backup, target)
    print('Snapshot restored; previous database preserved when present.')


if __name__ == '__main__':
    main()
