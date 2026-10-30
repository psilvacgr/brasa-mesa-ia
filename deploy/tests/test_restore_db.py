import importlib.util
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'restore_db.py'
spec = importlib.util.spec_from_file_location('brasa_restore', SCRIPT)
restore_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(restore_module)


def database(path, label):
    with sqlite3.connect(path) as connection:
        connection.executescript('CREATE TABLE sessions(id TEXT); CREATE TABLE orders(id TEXT); CREATE TABLE calls(id TEXT);')
        connection.execute('INSERT INTO sessions VALUES (?)', (label,))


def label(path):
    with sqlite3.connect(path) as connection:
        return connection.execute('SELECT id FROM sessions').fetchone()[0]


def test_restore_preserves_old_snapshot_and_replaces_atomically(tmp_path):
    source, target = tmp_path / 'source.sqlite3', tmp_path / 'live.sqlite3'
    database(source, 'selected')
    database(target, 'original')
    restore_module.restore(source, target)
    assert label(target) == 'selected'
    previous = list(tmp_path.glob('live.sqlite3.before-restore-*'))
    assert len(previous) == 1 and label(previous[0]) == 'original'
    assert target.stat().st_mode & 0o777 == 0o600


def test_invalid_backup_never_replaces_target(tmp_path):
    source, target = tmp_path / 'invalid.sqlite3', tmp_path / 'live.sqlite3'
    source.write_bytes(b'not a sqlite database')
    database(target, 'unchanged')
    with pytest.raises(sqlite3.DatabaseError):
        restore_module.restore(source, target)
    assert label(target) == 'unchanged'


def test_unrelated_database_is_rejected(tmp_path):
    source = tmp_path / 'other.sqlite3'
    with sqlite3.connect(source) as connection:
        connection.execute('CREATE TABLE other(id INTEGER)')
    with pytest.raises(ValueError, match='Brasa application tables'):
        restore_module.validate(source)


def test_command_defaults_to_validation_and_requires_stopped_acknowledgment(tmp_path):
    source, target = tmp_path / 'source.sqlite3', tmp_path / 'live.sqlite3'
    database(source, 'selected')
    database(target, 'unchanged')
    environment = {**os.environ, 'MESA_DB_PATH': str(target)}
    validation = subprocess.run([sys.executable, str(SCRIPT), str(source)], env=environment, capture_output=True, text=True)
    assert validation.returncode == 0 and label(target) == 'unchanged'
    missing_ack = subprocess.run([sys.executable, str(SCRIPT), str(source), '--apply'], env=environment, capture_output=True, text=True)
    assert missing_ack.returncode != 0 and label(target) == 'unchanged'


def test_symlinks_and_identical_source_are_rejected(tmp_path):
    original = tmp_path / 'source.sqlite3'
    database(original, 'selected')
    link = tmp_path / 'link.sqlite3'
    link.symlink_to(original)
    with pytest.raises(ValueError, match='symlink'):
        restore_module.validate(link)
    with pytest.raises(ValueError, match='different files'):
        restore_module.restore(original, original)
