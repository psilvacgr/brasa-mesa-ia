"""Persistent administrator and table-device authentication.

Only password hashes, session/token hashes and pairing-code hashes are stored.
The browser cookie and device token are separate credentials with separate scopes.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .core import APIError

LOGIN_SECONDS = 8 * 3600
PAIR_SECONDS = 10 * 60
_PAIR_ALPHABET = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 32768, 8, 1
_DUMMY_SALT = b'brasa-login-dummy-v1'


def _iso(stamp=None):
    return datetime.fromtimestamp(time.time() if stamp is None else stamp, timezone.utc).isoformat().replace('+00:00', 'Z')


def _digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _username(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.@-]{1,64}', value):
        raise APIError(400, 'Use um usuário de até 64 caracteres, sem espaços.', 'INVALID_USERNAME')
    return value.lower()


def _password(value):
    if not isinstance(value, str) or not 12 <= len(value) <= 1024:
        raise APIError(400, 'A senha precisa ter entre 12 e 1024 caracteres.', 'INVALID_PASSWORD')
    return value


def _derive(password, salt):
    return hashlib.scrypt(password.encode('utf-8'), salt=salt, n=_SCRYPT_N,
                          r=_SCRYPT_R, p=_SCRYPT_P, maxmem=64 * 1024 * 1024, dklen=32)


def _b64(value):
    return base64.urlsafe_b64encode(value).decode('ascii')


def _password_hash(password):
    salt = secrets.token_bytes(16)
    return 'scrypt$%s$%s$%s$%s$%s' % (_SCRYPT_N, _SCRYPT_R, _SCRYPT_P,
                                       _b64(salt), _b64(_derive(password, salt)))


def _verify_password(password, stored):
    # A missing/malformed username or hash still performs the same expensive KDF.
    candidate = password if isinstance(password, str) and len(password) <= 1024 else ''
    try:
        algorithm, n, r, p, salt, digest = stored.split('$')
        if (algorithm, int(n), int(r), int(p)) != ('scrypt', _SCRYPT_N, _SCRYPT_R, _SCRYPT_P):
            raise ValueError()
        decoded_salt, expected = base64.urlsafe_b64decode(salt), base64.urlsafe_b64decode(digest)
        if len(decoded_salt) != 16 or len(expected) != 32:
            raise ValueError()
    except (AttributeError, TypeError, ValueError):
        decoded_salt, expected = _DUMMY_SALT, bytes(32)
    actual = _derive(candidate, decoded_salt)
    return hmac.compare_digest(actual, expected)


def _table(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not re.fullmatch(r'[0-9]{1,3}', str(value)):
        raise APIError(400, 'Informe uma mesa de 1 a 999.', 'INVALID_TABLE')
    number = int(value)
    if not 1 <= number <= 999:
        raise APIError(400, 'Informe uma mesa de 1 a 999.', 'INVALID_TABLE')
    return str(number).zfill(2)


def _name(value):
    if not isinstance(value, str):
        raise APIError(400, 'Informe o nome do dispositivo.', 'INVALID_DEVICE_NAME')
    value = value.strip()
    if not 1 <= len(value) <= 80 or re.search(r'[\x00-\x1f\x7f]', value):
        raise APIError(400, 'O nome do dispositivo deve ter até 80 caracteres.', 'INVALID_DEVICE_NAME')
    return value


def _pair_normalized(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    code = value.replace('-', '').replace(' ', '').upper()
    return code if len(code) == 12 and all(ch in _PAIR_ALPHABET for ch in code) else None


class AuthStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.initialize()
        # core.Store can create the business database before AuthStore is opened.
        # Tighten that managed database too, rather than only newly created files.
        for private in (self.path, Path(str(self.path) + '-wal'), Path(str(self.path) + '-shm')):
            if private.exists():
                private.chmod(0o600)

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(str(self.path), timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self):
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS auth_admins (
                    id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS auth_sessions (
                    token_hash TEXT PRIMARY KEY, admin_id TEXT NOT NULL REFERENCES auth_admins(id),
                    expires_at INTEGER NOT NULL, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS auth_sessions_expiry ON auth_sessions(expires_at);
                CREATE TABLE IF NOT EXISTS auth_pair_codes (
                    code_hash TEXT PRIMARY KEY, name TEXT NOT NULL, table_no TEXT NOT NULL,
                    expires_at INTEGER NOT NULL, consumed_at TEXT, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS auth_pair_expiry ON auth_pair_codes(expires_at);
                CREATE TABLE IF NOT EXISTS auth_devices (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, table_no TEXT NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
                    last_seen_at TEXT, last_seen_epoch INTEGER NOT NULL DEFAULT 0, revoked_at TEXT);
                CREATE TABLE IF NOT EXISTS auth_device_sessions (
                    session_id TEXT PRIMARY KEY REFERENCES sessions(id),
                    device_id TEXT NOT NULL REFERENCES auth_devices(id), created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS auth_device_sessions_device ON auth_device_sessions(device_id);
                CREATE TABLE IF NOT EXISTS auth_attempts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, bucket_hash TEXT NOT NULL,
                    expires_at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS auth_attempts_bucket ON auth_attempts(bucket_hash,expires_at);
                CREATE INDEX IF NOT EXISTS auth_attempts_expiry ON auth_attempts(expires_at);
            ''')

    def create_admin(self, username, password):
        username, password = _username(username), _password(password)
        password_hash = _password_hash(password)
        identity = secrets.token_hex(16)
        try:
            with self.connect() as db:
                db.execute('INSERT INTO auth_admins(id,username,password_hash,created_at) VALUES(?,?,?,?)',
                           (identity, username, password_hash, _iso()))
        except sqlite3.IntegrityError:
            raise APIError(409, 'Esse usuário já existe. Use o comando de redefinição para alterar sua senha.', 'ADMIN_EXISTS')
        return {'id': identity, 'username': username, 'role': 'admin'}

    def replace_admin_password(self, username, password):
        username, password = _username(username), _password(password)
        password_hash = _password_hash(password)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT id FROM auth_admins WHERE username=?', (username,)).fetchone()
            if row is None:
                raise APIError(404, 'Administrador não encontrado.', 'ADMIN_NOT_FOUND')
            db.execute('UPDATE auth_admins SET password_hash=?,active=1 WHERE id=?', (password_hash, row['id']))
            db.execute('DELETE FROM auth_sessions WHERE admin_id=?', (row['id'],))
        return {'id': row['id'], 'username': username, 'role': 'admin'}

    def authenticate_admin(self, username, password):
        try:
            normalized = _username(username)
        except APIError:
            normalized = ''
        with self.connect() as db:
            row = db.execute('SELECT id,username,password_hash,active FROM auth_admins WHERE username=?', (normalized,)).fetchone()
        valid = _verify_password(password, row['password_hash'] if row is not None else None)
        if not valid or row is None or row['active'] != 1:
            return None
        return {'id': row['id'], 'username': row['username'], 'role': 'admin'}

    def create_login_session(self, admin_id):
        token, stamp = 'brasa_admin_' + secrets.token_urlsafe(32), int(time.time())
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM auth_sessions WHERE expires_at<=?', (stamp,))
            if not db.execute('SELECT id FROM auth_admins WHERE id=? AND active=1', (admin_id,)).fetchone():
                raise APIError(401, 'Usuário não autorizado.', 'AUTH_REQUIRED')
            db.execute('INSERT INTO auth_sessions(token_hash,admin_id,expires_at,created_at) VALUES(?,?,?,?)',
                       (_digest(token), admin_id, stamp + LOGIN_SECONDS, _iso(stamp)))
        return token

    def principal(self, admin_cookie_token: Optional[str] = None, device_bearer_token: Optional[str] = None):
        stamp = int(time.time())
        # Explicit device authentication never falls back to a broader browser session.
        if device_bearer_token is not None:
            if not isinstance(device_bearer_token, str) or not device_bearer_token or len(device_bearer_token) > 256:
                return None
            with self.connect() as db:
                row = db.execute('SELECT * FROM auth_devices WHERE token_hash=? AND revoked_at IS NULL',
                                 (_digest(device_bearer_token),)).fetchone()
                if row is None:
                    return None
                db.execute('UPDATE auth_devices SET last_seen_at=?,last_seen_epoch=? WHERE id=? AND last_seen_epoch<?',
                           (_iso(stamp), stamp, row['id'], stamp - 30))
            return {'id': row['id'], 'name': row['name'], 'table': row['table_no'], 'role': 'device'}
        if not isinstance(admin_cookie_token, str) or not admin_cookie_token or len(admin_cookie_token) > 256:
            return None
        with self.connect() as db:
            row = db.execute('''SELECT admins.id,admins.username FROM auth_sessions AS login
                JOIN auth_admins AS admins ON admins.id=login.admin_id
                WHERE login.token_hash=? AND login.expires_at>? AND admins.active=1''',
                             (_digest(admin_cookie_token), stamp)).fetchone()
        return {'id': row['id'], 'username': row['username'], 'role': 'admin'} if row else None

    def logout(self, rawcookie):
        if isinstance(rawcookie, str) and 0 < len(rawcookie) <= 256:
            with self.connect() as db:
                db.execute('DELETE FROM auth_sessions WHERE token_hash=?', (_digest(rawcookie),))

    def create_pair_code(self, name, table):
        name, table = _name(name), _table(table)
        stamp = int(time.time())
        compact = ''.join(secrets.choice(_PAIR_ALPHABET) for _ in range(12))
        code = '-'.join(compact[i:i + 4] for i in range(0, 12, 4))
        with self.connect() as db:
            db.execute('DELETE FROM auth_pair_codes WHERE expires_at<=?', (stamp,))
            db.execute('INSERT INTO auth_pair_codes(code_hash,name,table_no,expires_at,created_at) VALUES(?,?,?,?,?)',
                       (_digest(compact), name, table, stamp + PAIR_SECONDS, _iso(stamp)))
        return {'code': code, 'expires_at': _iso(stamp + PAIR_SECONDS)}

    def pair_device(self, code):
        compact, stamp = _pair_normalized(code), int(time.time())
        if compact is None:
            raise APIError(401, 'Código inválido, expirado ou já utilizado.', 'INVALID_PAIR_CODE')
        token, identity = 'brasa_device_' + secrets.token_urlsafe(32), secrets.token_hex(16)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM auth_pair_codes WHERE code_hash=? AND consumed_at IS NULL AND expires_at>?',
                             (_digest(compact), stamp)).fetchone()
            if row is None:
                raise APIError(401, 'Código inválido, expirado ou já utilizado.', 'INVALID_PAIR_CODE')
            db.execute('UPDATE auth_pair_codes SET consumed_at=? WHERE code_hash=? AND consumed_at IS NULL',
                       (_iso(stamp), _digest(compact)))
            db.execute('INSERT INTO auth_devices(id,name,table_no,token_hash,created_at) VALUES(?,?,?,?,?)',
                       (identity, row['name'], row['table_no'], _digest(token), _iso(stamp)))
        return {'device_id': identity, 'device_token': token, 'table': row['table_no']}

    def devices(self):
        with self.connect() as db:
            rows = db.execute('SELECT id,name,table_no,last_seen_at,revoked_at,created_at FROM auth_devices ORDER BY created_at DESC,id').fetchall()
        return [self._device_metadata(row) for row in rows]

    @staticmethod
    def _device_metadata(row):
        return {'id': row['id'], 'name': row['name'], 'table': row['table_no'],
                'last_seen_at': row['last_seen_at'], 'revoked_at': row['revoked_at'], 'created_at': row['created_at']}

    def revoke_device(self, identity):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM auth_devices WHERE id=?', (identity,)).fetchone()
            if row is None:
                raise APIError(404, 'Dispositivo não encontrado.', 'DEVICE_NOT_FOUND')
            if row['revoked_at'] is None:
                db.execute('UPDATE auth_devices SET revoked_at=? WHERE id=?', (_iso(), identity))
            row = db.execute('SELECT * FROM auth_devices WHERE id=?', (identity,)).fetchone()
        return self._device_metadata(row)

    def bind_session(self, device_id, session_id):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            device = db.execute('SELECT table_no FROM auth_devices WHERE id=? AND revoked_at IS NULL', (device_id,)).fetchone()
            session = db.execute('SELECT table_no FROM sessions WHERE id=?', (session_id,)).fetchone()
            if device is None or session is None or device['table_no'] != session['table_no']:
                raise APIError(403, 'Atendimento não autorizado para este dispositivo.', 'SESSION_FORBIDDEN')
            db.execute('INSERT OR IGNORE INTO auth_device_sessions(session_id,device_id,created_at) VALUES(?,?,?)',
                       (session_id, device_id, _iso()))
            owner = db.execute('SELECT device_id FROM auth_device_sessions WHERE session_id=?', (session_id,)).fetchone()
            if owner['device_id'] != device_id:
                raise APIError(403, 'Atendimento não autorizado para este dispositivo.', 'SESSION_FORBIDDEN')

    def owns_session(self, device_id, session_id):
        with self.connect() as db:
            row = db.execute('''SELECT 1 FROM auth_device_sessions AS owned
                JOIN auth_devices AS device ON device.id=owned.device_id
                WHERE owned.device_id=? AND owned.session_id=? AND device.revoked_at IS NULL''',
                             (device_id, session_id)).fetchone()
        return row is not None

    def allow_attempt(self, bucket, limit, window_seconds):
        if not isinstance(bucket, str) or not 1 <= len(bucket) <= 512 or isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000 or isinstance(window_seconds, bool) or not isinstance(window_seconds, int) or not 1 <= window_seconds <= 86400:
            raise ValueError('Invalid rate-limit configuration')
        key, stamp = _digest(bucket), int(time.time())
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM auth_attempts WHERE expires_at<=?', (stamp,))
            count = db.execute('SELECT COUNT(*) FROM auth_attempts WHERE bucket_hash=? AND expires_at>?', (key, stamp)).fetchone()[0]
            if count >= limit:
                return False
            db.execute('INSERT INTO auth_attempts(bucket_hash,expires_at) VALUES(?,?)', (key, stamp + window_seconds))
        return True
