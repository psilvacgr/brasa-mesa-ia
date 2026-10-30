"""Read-only deployment readiness and real customer activity, without customer data."""
from __future__ import annotations

import contextlib
import json
import math
import os
import sqlite3
import time
from pathlib import Path

QUIET_SECONDS = 600


def marker(path: Path) -> Path:
    return Path(str(path) + '.activity-unreliable')


def initialize(path: Path) -> None:
    with sqlite3.connect(str(path), timeout=15) as connection:
        connection.execute('CREATE TABLE IF NOT EXISTS deployment_activity '
                           '(id INTEGER PRIMARY KEY CHECK(id=1), last_activity REAL NOT NULL)')
        connection.execute('INSERT OR IGNORE INTO deployment_activity VALUES(1,0)')


def record_activity(path: Path, *, at: float | None = None) -> bool:
    """Do not fail an already committed order if operational tracking fails."""
    try:
        with sqlite3.connect(str(path), timeout=15) as connection:
            changed = connection.execute('UPDATE deployment_activity SET last_activity=? WHERE id=1',
                                         (time.time() if at is None else at,)).rowcount
            if changed != 1:
                raise sqlite3.DatabaseError('Activity tracking not initialized')
        with contextlib.suppress(FileNotFoundError):
            marker(path).unlink()
        return True
    except (OSError, sqlite3.Error):
        # CLI readiness fails closed until a later successful interaction repairs tracking.
        with contextlib.suppress(OSError):
            descriptor = os.open(str(marker(path)), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, 'w') as stream:
                stream.write('Operational tracking unavailable\n')
        return False


def readiness(path: Path, *, now: float | None = None, quiet_seconds: int = QUIET_SECONDS) -> dict:
    result = {'ready': False, 'active_orders': None, 'open_calls': None,
              'quiet_for_seconds': None, 'quiet_required_seconds': quiet_seconds,
              'tracking_available': False}
    try:
        if not path.is_file() or path.is_symlink():
            return result
        with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5) as connection:
            # Unknown or invalid statuses are conservatively unfinished.
            for table, field, finished in [('orders', 'active_orders', 'delivered'), ('calls', 'open_calls', 'done')]:
                result[field] = sum(json.loads(row[0]).get('status') != finished
                                    for row in connection.execute(f'SELECT data FROM {table}'))
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'deployment_activity' not in tables or marker(path).exists():
                return result
            row = connection.execute('SELECT last_activity FROM deployment_activity WHERE id=1').fetchone()
            if not row or not isinstance(row[0], (float, int)) or not math.isfinite(row[0]) or row[0] < 0:
                return result
            stamp = time.time() if now is None else now
            # Clock rollback or a future activity timestamp prevents automatic updates.
            if row[0] > stamp:
                return result
            elapsed = max(0, stamp - row[0])
            result.update(tracking_available=True, quiet_for_seconds=int(elapsed))
            result['ready'] = not result['active_orders'] and not result['open_calls'] and elapsed >= quiet_seconds
            return result
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
        return result
