"""Authenticated distribution of the image's immutable Raspberry client package."""
from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Optional

from fastapi.responses import StreamingResponse

from deploy.package_client import CLIENT_FILES, MAX_ARCHIVE_BYTES, MAX_FILES, MAX_UNCOMPRESSED_BYTES, PACKAGE_ROOT, is_public_path
from .core import APIError


@dataclass
class ClientPackage:
    stream: BinaryIO
    sha256: str
    size_bytes: int

    def manifest(self):
        revision = os.getenv('BRASA_REVISION', '').strip().lower()
        version = revision if re.fullmatch(r'[0-9a-f]{40}', revision) else self.sha256
        return {'protocol': 1, 'version': version, 'sha256': self.sha256, 'size_bytes': self.size_bytes,
                'filename': 'brasa-mesa-ia-cliente.zip'}

    def close(self):
        self.stream.close()


def _validate_archive(stream):
    required = set(CLIENT_FILES) | {'web/index.html'}
    seen, total = set(), 0
    with zipfile.ZipFile(stream) as archive:
        entries = archive.infolist()
        if not entries or len(entries) > MAX_FILES:
            raise ValueError('Invalid client archive')
        for info in entries:
            name = info.filename
            path = PurePosixPath(name)
            if ('\\' in name or name != path.as_posix() or path.is_absolute()
                    or '..' in path.parts or not name.startswith(PACKAGE_ROOT + '/')
                    or (info.external_attr >> 16) & 0o170000 == stat.S_IFLNK):
                raise ValueError('Invalid client archive path')
            relative = name[len(PACKAGE_ROOT) + 1:]
            if info.is_dir():
                raise ValueError('Unexpected client archive directory')
            if relative not in CLIENT_FILES and not (relative.startswith('web/') and is_public_path(relative[4:])):
                raise ValueError('Unexpected file in client archive')
            if relative in seen or info.flag_bits & 1:
                raise ValueError('Invalid client archive entry')
            seen.add(relative)
            total += info.file_size
            if total > MAX_UNCOMPRESSED_BYTES:
                raise ValueError('Client archive too large')
    if not required.issubset(seen):
        raise ValueError('Incomplete client archive')


def snapshot_package(path: Optional[Path] = None):
    artifact = Path(path or os.getenv('BRASA_CLIENT_PACKAGE', '/opt/brasa-updates/client.zip'))
    snapshot = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024, mode='w+b')
    try:
        digest, copied = hashlib.sha256(), 0
        with artifact.open('rb') as source:
            metadata = os.fstat(source.fileno())
            if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= MAX_ARCHIVE_BYTES:
                raise ValueError('Invalid client package size')
            while True:
                chunk = source.read(256 * 1024)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > MAX_ARCHIVE_BYTES:
                    raise ValueError('Client package too large')
                digest.update(chunk)
                snapshot.write(chunk)
            if copied != metadata.st_size:
                raise ValueError('Client package changed during read')
        snapshot.seek(0)
        _validate_archive(snapshot)
        snapshot.seek(0)
        return ClientPackage(snapshot, digest.hexdigest(), copied)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError):
        snapshot.close()
        raise APIError(503, 'A atualização do cliente ainda não está disponível neste servidor.', 'CLIENT_UPDATE_UNAVAILABLE')


def package_response(package: ClientPackage):
    def chunks():
        try:
            while True:
                chunk = package.stream.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            package.close()
    return StreamingResponse(chunks(), media_type='application/zip', headers={
        'Content-Length': str(package.size_bytes), 'ETag': '"' + package.sha256 + '"',
        'Content-Disposition': 'attachment; filename="brasa-mesa-ia-cliente.zip"',
        'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
    })
