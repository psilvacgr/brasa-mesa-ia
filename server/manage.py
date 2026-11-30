"""Local administrative commands. Passwords are entered only through getpass."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sqlite3
from pathlib import Path

from dotenv import load_dotenv

from .auth import AuthStore
from .core import APIError, Store
from .deployment import readiness
from .restaurant import read_profile

ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    os.umask(0o077)
    load_dotenv(ROOT / '.env', override=False)
    parser = argparse.ArgumentParser(description='Administração local do Brasa · Mesa IA')
    parser.add_argument('--db', type=Path, default=Path(os.getenv('MESA_DB_PATH', str(ROOT / 'data' / 'mesa.sqlite3'))))
    commands = parser.add_subparsers(dest='command', required=True)
    admin = commands.add_parser('admin')
    admin_actions = admin.add_subparsers(dest='action', required=True)
    for name in ('create', 'reset-password'):
        sub = admin_actions.add_parser(name)
        sub.add_argument('--username', required=True)
    restaurant = commands.add_parser('restaurant', help='Gerenciar o perfil privado e o cardápio')
    restaurant_actions = restaurant.add_subparsers(dest='action', required=True)
    for action_name in ('validate', 'import'):
        sub = restaurant_actions.add_parser(action_name)
        sub.add_argument('--file', required=True, help='Perfil JSON local ou - para entrada padrão')
    backup = commands.add_parser('backup')
    backup.add_argument('--output', type=Path, required=True)
    commands.add_parser('status')
    commands.add_parser('deployment-status')
    args = parser.parse_args(argv)
    if args.command == 'deployment-status':
        print(json.dumps(readiness(args.db)))
        return
    if args.command == 'backup' and not args.db.is_file():
        parser.exit(1, 'O banco de origem não existe; nenhum backup foi criado.\n')
    if args.command == 'restaurant':
        try:
            profile = read_profile(args.file)
        except (ValueError, OSError, RecursionError) as error:
            parser.exit(1, f'Perfil inválido: {error}\n')
        if args.action == 'import':
            Store(args.db).import_restaurant(profile)
        print('Perfil válido.' if args.action == 'validate' else 'Perfil importado. Produtos no arquivo: %d.' % len(profile['products']))
        return
    Store(args.db)
    auth = AuthStore(args.db)
    try:
        if args.command == 'admin':
            password = getpass.getpass('Nova senha (mínimo 12 caracteres): ')
            repeated = getpass.getpass('Repita a senha: ')
            if password != repeated:
                raise APIError(400, 'As senhas não coincidem.')
            if args.action == 'create':
                account = auth.create_admin(args.username, password)
            else:
                account = auth.replace_admin_password(args.username, password)
            print('Conta administrativa configurada: ' + account['username'])
        elif args.command == 'backup':
            target = args.output.resolve()
            if target == args.db.resolve():
                raise APIError(400, 'O destino do backup deve ser diferente do banco em uso.')
            target.parent.mkdir(parents=True, exist_ok=True)
            # Refuse overwriting a backup silently; keep previous recovery points.
            descriptor = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
            with sqlite3.connect(str(args.db)) as source, sqlite3.connect(str(target)) as destination:
                source.backup(destination)
            print('Backup consistente criado: ' + str(target))
        else:
            with sqlite3.connect(str(args.db)) as conn:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            print(json.dumps({'database_exists': args.db.is_file(), 'business_schema_ready': 'sessions' in tables,
                              'devices_registered': len(auth.devices())}))
    except (APIError, FileExistsError) as error:
        parser.exit(1, (error.message if isinstance(error, APIError) else 'O arquivo de backup já existe.') + '\n')


if __name__ == '__main__':
    main()
