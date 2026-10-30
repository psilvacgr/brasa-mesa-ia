"""Behavioral checks for the offline database helper; no Docker is required."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


HELPER = Path(__file__).resolve().parents[1] / 'db_tasks.py'
spec = importlib.util.spec_from_file_location('installer_db_tasks', HELPER)
db_tasks = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(db_tasks)


class DatabaseTasksTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='brasa-db-helper-test-')
        self.root = Path(self.directory.name)
        self.database = self.root / 'mesa.sqlite3'

    def tearDown(self):
        self.directory.cleanup()

    def create_database(self, path=None, *, orders=(), calls=(), admins=0, wal=False):
        path = path or self.database
        connection = sqlite3.connect(path)
        if wal:
            connection.execute('PRAGMA journal_mode=WAL')
        connection.executescript('''
            CREATE TABLE sessions (id TEXT PRIMARY KEY, customer_name TEXT, updated_at TEXT);
            CREATE TABLE orders (number INTEGER PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE calls (id INTEGER PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE auth_admins (id INTEGER PRIMARY KEY);
        ''')
        connection.execute('INSERT INTO sessions VALUES(?,?,?)',
                           ('session-1', 'PRIVATE_CUSTOMER_SENTINEL', '2026-10-30T12:00:00Z'))
        for status in orders:
            connection.execute('INSERT INTO orders(data) VALUES(?)',
                               (json.dumps({'status': status, 'customer_name': 'PRIVATE_ORDER_SENTINEL'}),))
        for status in calls:
            connection.execute('INSERT INTO calls(data) VALUES(?)', (json.dumps({'status': status}),))
        for _ in range(admins):
            connection.execute('INSERT INTO auth_admins DEFAULT VALUES')
        connection.commit()
        return connection

    def helper_command(self, *arguments):
        return subprocess.run([sys.executable, str(HELPER), *map(str, arguments)],
                              capture_output=True, text=True, check=False)

    @staticmethod
    def order_states(path):
        connection = sqlite3.connect(path)
        try:
            return [json.loads(row[0])['status'] for row in connection.execute('SELECT data FROM orders ORDER BY number')]
        finally:
            connection.close()

    def test_inspect_missing_database_does_not_create_a_file(self):
        result = db_tasks.inspect(self.database)
        self.assertEqual(result, {'exists': False, 'admins': 0, 'active_orders': 0,
                                  'open_calls': 0, 'tracking_available': False, 'ready': False})
        self.assertFalse(self.database.exists())

    def test_inspect_counts_active_and_unknown_states_without_exposing_rows(self):
        connection = self.create_database(orders=['received', 'preparing', 'ready', 'delivered', 'unknown', 'cancelled'],
                                          calls=['pending', 'attending', 'done', 'unknown'], admins=2)
        connection.close()
        result = db_tasks.inspect(self.database)
        self.assertEqual(result['active_orders'], 5)
        self.assertEqual(result['open_calls'], 3)
        self.assertEqual(result['admins'], 2)
        self.assertFalse(result['tracking_available'])
        self.assertFalse(result['ready'])
        command = self.helper_command('inspect', '--db', self.database)
        self.assertEqual(command.returncode, 0, command.stderr)
        self.assertEqual(json.loads(command.stdout), result)
        self.assertNotIn('PRIVATE_', command.stdout + command.stderr)

    def test_inspect_without_auth_schema_reports_zero_admins(self):
        connection = self.create_database()
        connection.execute('DROP TABLE auth_admins')
        connection.commit()
        connection.close()
        self.assertEqual(db_tasks.inspect(self.database)['admins'], 0)

    def test_inspect_malformed_business_record_blocks_instead_of_reporting_idle(self):
        connection = self.create_database()
        connection.execute('INSERT INTO orders(data) VALUES(?)', ('not-json',))
        connection.commit()
        connection.close()
        with self.assertRaises(json.JSONDecodeError):
            db_tasks.inspect(self.database)
        result = self.helper_command('inspect', '--db', self.database)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('not-json', result.stdout + result.stderr)

    def test_snapshot_includes_committed_wal_records_and_passes_integrity_check(self):
        connection = self.create_database(orders=['received'], wal=True)
        try:
            connection.execute('INSERT INTO orders(data) VALUES(?)', (json.dumps({'status': 'ready'}),))
            connection.commit()
            self.assertTrue(Path(str(self.database) + '-wal').exists())
            backup = self.root / 'backups' / 'snapshot.sqlite3'
            db_tasks.snapshot(self.database, backup)
            self.assertEqual(self.order_states(backup), ['received', 'ready'])
            with sqlite3.connect(backup) as saved:
                self.assertEqual(saved.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.order_states(self.database), ['received', 'ready'])
        finally:
            connection.close()

    def test_snapshot_refuses_overwriting_an_existing_file(self):
        self.create_database(orders=['received']).close()
        backup = self.root / 'existing.sqlite3'
        original = b'PREVIOUS_BACKUP_SENTINEL'
        backup.write_bytes(original)
        with self.assertRaises(FileExistsError):
            db_tasks.snapshot(self.database, backup)
        self.assertEqual(backup.read_bytes(), original)

    def test_snapshot_and_restore_reject_same_file(self):
        self.create_database(orders=['received']).close()
        original = self.database.read_bytes()
        for operation in (db_tasks.snapshot, db_tasks.restore):
            with self.subTest(operation=operation.__name__):
                with self.assertRaises(ValueError):
                    operation(self.database, self.database)
                self.assertEqual(self.database.read_bytes(), original)

    def test_restore_rejects_invalid_or_unrelated_source_without_changing_target(self):
        self.create_database(orders=['received']).close()
        before = self.database.read_bytes()
        malformed = self.root / 'malformed.sqlite3'
        malformed.write_text('not a sqlite database')
        unrelated = self.root / 'unrelated.sqlite3'
        with sqlite3.connect(unrelated) as connection:
            connection.execute('CREATE TABLE other (id INTEGER)')
        for source in (malformed, unrelated, self.root / 'missing.sqlite3'):
            with self.subTest(source=source.name):
                with self.assertRaises((ValueError, sqlite3.Error)):
                    db_tasks.restore(source, self.database)
                self.assertEqual(self.database.read_bytes(), before)

    def test_restore_replaces_target_from_valid_snapshot_with_private_permissions(self):
        self.create_database(orders=['received']).close()
        backup = self.root / 'snapshot.sqlite3'
        db_tasks.snapshot(self.database, backup)
        with sqlite3.connect(self.database) as connection:
            connection.execute('INSERT INTO orders(data) VALUES(?)', (json.dumps({'status': 'ready'}),))
        self.assertEqual(self.order_states(self.database), ['received', 'ready'])
        self.database.chmod(0o644)
        db_tasks.restore(backup, self.database)
        self.assertEqual(self.order_states(self.database), ['received'])
        self.assertEqual(self.database.stat().st_mode & 0o777, 0o600)
        self.assertFalse(list(self.root.glob('.brasa-installer-restore-*')))
        db_tasks.validate(self.database)

    def test_symlink_source_and_target_are_rejected(self):
        self.create_database(orders=['received']).close()
        linked_source = self.root / 'linked-source.sqlite3'
        linked_source.symlink_to(self.database)
        with self.assertRaises(ValueError):
            db_tasks.readonly(linked_source)
        with self.assertRaises(ValueError):
            db_tasks.snapshot(linked_source, self.root / 'new.sqlite3')
        with self.assertRaises(ValueError):
            db_tasks.restore(linked_source, self.root / 'restored.sqlite3')
        backup = self.root / 'backup.sqlite3'
        db_tasks.snapshot(self.database, backup)
        linked_target = self.root / 'linked-target.sqlite3'
        linked_target.symlink_to(self.database)
        for operation in (db_tasks.snapshot, db_tasks.restore):
            with self.subTest(operation=operation.__name__):
                with self.assertRaises(ValueError):
                    operation(backup, linked_target)
        self.assertTrue(linked_target.is_symlink())
        self.assertEqual(self.order_states(self.database), ['received'])

    def test_cli_requires_offline_ack_for_backup_and_restore(self):
        self.create_database(orders=['received']).close()
        for task in ('backup', 'restore'):
            with self.subTest(task=task):
                result = self.helper_command(task, '--db', self.database, '--snapshot', 'safe.sqlite3')
                self.assertEqual(result.returncode, 2)
                self.assertIn('--offline', result.stderr)
                self.assertFalse((self.root / 'backups').exists())

    def test_cli_rejects_snapshot_path_traversal_before_writing(self):
        self.create_database(orders=['received']).close()
        for name in ('../escape.sqlite3', '/tmp/escape.sqlite3', 'x/y.sqlite3', 'bad name.sqlite3', '.sqlite3'):
            with self.subTest(name=name):
                result = self.helper_command('backup', '--db', self.database, '--snapshot', name, '--offline')
                self.assertEqual(result.returncode, 2)
                self.assertFalse((self.root / 'backups').exists())

    def test_cli_backup_and_restore_operate_on_named_snapshot(self):
        self.create_database(orders=['received']).close()
        backup = self.helper_command('backup', '--db', self.database, '--snapshot', 'before-update.sqlite3', '--offline')
        self.assertEqual(backup.returncode, 0, backup.stderr)
        self.assertEqual(json.loads(backup.stdout), {'ok': True, 'snapshot': 'before-update.sqlite3'})
        with sqlite3.connect(self.database) as connection:
            connection.execute('DELETE FROM orders')
        result = self.helper_command('restore', '--db', self.database, '--snapshot', 'before-update.sqlite3', '--offline')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.order_states(self.database), ['received'])
        self.assertNotIn('PRIVATE_', backup.stdout + backup.stderr + result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
