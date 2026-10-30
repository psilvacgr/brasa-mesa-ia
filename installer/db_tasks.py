"""Narrow SQLite tasks executed via stdin inside the installed application image.

The manager closes public traffic and stops the app before backup/restore. This
helper never imports application code, prints rows, or changes business records.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def readonly(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('O banco deve ser um arquivo regular existente.')
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)


def validate(path):
    with readonly(path) as connection:
        if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Falha na integridade do banco.')
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'sessions', 'orders', 'calls'}.issubset(tables):
            raise ValueError('O banco não contém o esquema do Brasa.')


def inspect(path):
    if not path.exists():
        return {'exists': False, 'admins': 0, 'active_orders': 0, 'open_calls': 0,
                'tracking_available': False, 'ready': False}
    validate(path)
    with readonly(path) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        admins = connection.execute('SELECT count(*) FROM auth_admins').fetchone()[0] if 'auth_admins' in tables else 0
        # Unknown states count as busy; malformed JSON also blocks the update.
        orders = sum(json.loads(row[0]).get('status') != 'delivered'
                     for row in connection.execute('SELECT data FROM orders'))
        calls = sum(json.loads(row[0]).get('status') != 'done'
                    for row in connection.execute('SELECT data FROM calls'))
    return {'exists': True, 'admins': admins, 'active_orders': orders, 'open_calls': calls,
            'tracking_available': False, 'ready': False}


def snapshot(source, target):
    validate(source)
    if source.resolve() == target.resolve() or target.is_symlink():
        raise ValueError('Destino inválido para o backup.')
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        with readonly(source) as original, sqlite3.connect(target) as saved:
            original.backup(saved)
        target.chmod(0o600)
        validate(target)
        sync_directory(target.parent)
    except Exception:
        target.unlink(missing_ok=True)
        raise


def restore(source, target):
    validate(source)
    if source.resolve() == target.resolve() or target.is_symlink():
        raise ValueError('Destino inválido para a restauração.')
    descriptor, name = tempfile.mkstemp(prefix='.brasa-installer-restore-', dir=target.parent)
    os.close(descriptor)
    temporary = Path(name)
    try:
        with readonly(source) as original, sqlite3.connect(temporary) as saved:
            original.backup(saved)
        temporary.chmod(0o600)
        validate(temporary)
        for suffix in ('-wal', '-shm'):
            Path(str(target) + suffix).unlink(missing_ok=True)
        os.replace(temporary, target)
        sync_directory(target.parent)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument('task', choices=['inspect', 'backup', 'restore'])
    parser.add_argument('--db', type=Path, default=Path('/data/mesa.sqlite3'))
    parser.add_argument('--snapshot')
    parser.add_argument('--offline', action='store_true')
    args = parser.parse_args(argv)
    if args.task == 'inspect':
        print(json.dumps(inspect(args.db)))
        return
    if not args.offline:
        parser.error('Backup/restauração exigem o serviço parado e --offline.')
    if not args.snapshot or not re.fullmatch(r'[A-Za-z0-9_-]{1,180}\.sqlite3', args.snapshot):
        parser.error('Nome de snapshot inválido.')
    backup = args.db.parent / 'backups' / args.snapshot
    if args.task == 'backup':
        snapshot(args.db, backup)
    else:
        restore(backup, args.db)
    print(json.dumps({'ok': True, 'snapshot': args.snapshot}))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, json.JSONDecodeError):
        raise SystemExit('Não foi possível verificar ou preservar o banco; operação interrompida.')
