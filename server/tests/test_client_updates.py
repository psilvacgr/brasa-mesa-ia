import hashlib
import io
import json
import os
import stat
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deploy.package_client import CLIENT_FILES, PACKAGE_ROOT, build_package
from server import core
from server.client_updates import MAX_ARCHIVE_BYTES, package_response, snapshot_package


@pytest.fixture
def client_sources(tmp_path):
    client = tmp_path / 'client'
    web = tmp_path / 'dist'
    client.mkdir()
    (web / 'assets').mkdir(parents=True)
    for name in CLIENT_FILES:
        (client / name).write_text('test client file: ' + name)
    (client / 'config.example.json').write_text('{"server_url":"https://brasa.example.com","gpio_pin":null}')
    (web / 'LICENSE.txt').write_bytes((Path(__file__).resolve().parents[2] / 'LICENSE').read_bytes())
    (web / 'TAILWIND-LICENSE.txt').write_text('Example stylesheet license')
    (web / 'THIRD-PARTY-NOTICES.md').write_text('Example dependency license')
    (web / 'index.html').write_text('<!doctype html><div id="root"></div>')
    (web / 'assets' / 'app.js').write_text('console.log("public client");')
    (web / 'assets' / 'app.css').write_text('body{margin:0}')
    (web / '.vite').mkdir()
    (web / '.vite/manifest.json').write_text(json.dumps({'index.html': {
        'file': 'assets/app.js', 'css': ['assets/app.css'], 'isEntry': True}}))
    return client, web


@pytest.fixture
def packaged(client_sources, tmp_path):
    client, web = client_sources
    output = tmp_path / 'artifacts' / 'client.zip'
    metadata = build_package(client, web, output)
    return output, metadata


def test_package_is_reproducible_and_includes_only_whitelisted_client(client_sources, tmp_path):
    client, web = client_sources
    for name in ('.env', 'device.json', 'server.py', 'config.json', 'passwords.txt'):
        (client / name).write_text('must not be distributed')
    for name in ('.env', 'device.json', 'backup.sqlite3', 'credentials.txt', 'server.py', 'app.js.map'):
        (web / name).write_text('must not be distributed')
    (web / 'server').mkdir()
    (web / 'server' / 'not-public.txt').write_text('must not be distributed')
    first = tmp_path / 'first.zip'
    second = tmp_path / 'second.zip'
    result = build_package(client, web, first)
    for path in [*client.iterdir(), web / 'index.html']:
        os.utime(path, (1900000000, 1900000000))
    build_package(client, web, second)
    assert first.read_bytes() == second.read_bytes()
    assert result['sha256'] == hashlib.sha256(first.read_bytes()).hexdigest()
    assert result['size_bytes'] == first.stat().st_size
    with zipfile.ZipFile(first) as archive:
        assert set(archive.namelist()) == {PACKAGE_ROOT + '/' + name for name in CLIENT_FILES} | {
            PACKAGE_ROOT + '/web/index.html', PACKAGE_ROOT + '/web/assets/app.js', PACKAGE_ROOT + '/web/assets/app.css',
            PACKAGE_ROOT + '/web/LICENSE.txt', PACKAGE_ROOT + '/web/THIRD-PARTY-NOTICES.md',
            PACKAGE_ROOT + '/web/TAILWIND-LICENSE.txt'}
        assert all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in archive.infolist())
        install = archive.getinfo(PACKAGE_ROOT + '/install-managed.sh')
        assert install.external_attr >> 16 & 0o777 == 0o755


def test_packager_rejects_symlinks_missing_files_and_likely_keys(client_sources, tmp_path):
    client, web = client_sources
    (client / 'client.py').unlink()
    with pytest.raises(ValueError):
        build_package(client, web, tmp_path / 'missing.zip')
    (client / 'client.py').symlink_to(client / 'start.sh')
    with pytest.raises(ValueError):
        build_package(client, web, tmp_path / 'symlink.zip')
    (client / 'client.py').unlink()
    (client / 'client.py').write_text('credential="sk-proj-' + 'A' * 36 + '"')
    with pytest.raises(ValueError):
        build_package(client, web, tmp_path / 'secret.zip')
    assert not (tmp_path / 'secret.zip').exists()


def test_manifest_uses_full_revision_or_hash_and_holds_stable_snapshot(packaged, monkeypatch):
    output, metadata = packaged
    monkeypatch.setenv('BRASA_REVISION', 'a' * 40)
    package = snapshot_package(output)
    try:
        assert package.manifest() == {'protocol': 1, 'version': 'a' * 40, 'sha256': metadata['sha256'],
                                      'size_bytes': metadata['size_bytes'], 'filename': 'brasa-mesa-ia-cliente.zip'}
        original = package.stream.read()
        output.write_bytes(b'changed artifact on disk')
        package.stream.seek(0)
        assert package.stream.read() == original
        monkeypatch.setenv('BRASA_REVISION', 'main-is-not-a-full-sha')
        assert package.manifest()['version'] == metadata['sha256']
    finally:
        package.close()


@pytest.mark.parametrize('bad_name', ['../server.py', '/absolute.txt', PACKAGE_ROOT + '/server.py',
                                      PACKAGE_ROOT + '/web/.env', PACKAGE_ROOT + '/web/config.json'])
def test_server_rejects_custom_archive_with_unsafe_entries(packaged, bad_name, tmp_path):
    output, _ = packaged
    with zipfile.ZipFile(output, 'a') as archive:
        archive.writestr(bad_name, 'not part of the client')
    with pytest.raises(core.APIError) as error:
        snapshot_package(output)
    assert error.value.status == 503 and error.value.code == 'CLIENT_UPDATE_UNAVAILABLE'
    assert str(output) not in error.value.message


def test_missing_invalid_and_oversized_artifact_fail_sanitized(tmp_path):
    for path in (tmp_path / 'absent.zip', tmp_path / 'invalid.zip', tmp_path / 'oversize.zip'):
        if path.name == 'invalid.zip':
            path.write_text('not a zip')
        if path.name == 'oversize.zip':
            with path.open('wb') as stream:
                stream.truncate(MAX_ARCHIVE_BYTES + 1)
        with pytest.raises(core.APIError) as error:
            snapshot_package(path)
        assert error.value.status == 503 and str(path) not in error.value.message


@pytest.fixture
def app(tmp_path, packaged, monkeypatch):
    from server.app import create_app
    output, _ = packaged
    monkeypatch.setenv('BRASA_CLIENT_PACKAGE', str(output))
    monkeypatch.setenv('BRASA_REVISION', 'b' * 40)
    application = create_app(tmp_path / 'db.sqlite3', public_base_url='http://testserver', development=True)
    application.state.auth.create_admin('admin', 'An-isolated-test-password!')
    return application


def test_update_endpoints_require_auth_and_revoke_immediately(app, packaged):
    output, metadata = packaged
    with TestClient(app, headers={'Origin': 'http://testserver'}) as admin:
        for path in ('manifest', 'package'):
            assert admin.get('/api/client-update/' + path).status_code == 401
        admin.post('/api/auth/login', json={'username': 'admin', 'password': 'An-isolated-test-password!'})
        admin_manifest = admin.get('/api/client-update/manifest')
        assert admin_manifest.status_code == 200
        code = admin.post('/api/admin/pair-codes', json={'name': 'Totem', 'table': '07'}).json()['code']
        credentials = admin.post('/api/devices/pair', json={'code': code}).json()
        with TestClient(app, headers={'Authorization': 'Bearer ' + credentials['device_token']}) as device:
            manifest = device.get('/api/client-update/manifest')
            assert manifest.status_code == 200 and manifest.json() == admin_manifest.json()
            assert manifest.json()['version'] == 'b' * 40
            assert 'url' not in manifest.json()
            response = device.get('/api/client-update/package')
            assert response.status_code == 200
            assert response.content == output.read_bytes()
            assert response.headers['content-length'] == str(len(response.content))
            assert response.headers['etag'] == '"' + hashlib.sha256(response.content).hexdigest() + '"'
            assert response.headers['content-type'] == 'application/zip'
            assert response.headers['cache-control'] == 'no-store'
            assert credentials['device_token'].encode() not in response.content
            assert device.get('/api/client-update/not-allowed').status_code == 403
            assert device.get('/api/admin/devices').status_code == 403
            admin.post('/api/admin/devices/' + credentials['device_id'] + '/revoke')
            for path in ('manifest', 'package'):
                assert device.get('/api/client-update/' + path).status_code == 401


def test_authenticated_missing_artifact_returns_sanitized_service_error(app, monkeypatch, tmp_path):
    monkeypatch.setenv('BRASA_CLIENT_PACKAGE', str(tmp_path / 'private-path' / 'missing.zip'))
    with TestClient(app, headers={'Origin': 'http://testserver'}) as admin:
        admin.post('/api/auth/login', json={'username': 'admin', 'password': 'An-isolated-test-password!'})
        for path in ('manifest', 'package'):
            response = admin.get('/api/client-update/' + path)
            assert response.status_code == 503 and response.json()['code'] == 'CLIENT_UPDATE_UNAVAILABLE'
            assert str(tmp_path) not in response.text
