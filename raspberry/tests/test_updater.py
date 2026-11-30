import hashlib
import importlib.util
import io
import json
from pathlib import Path
import stat
import sys
import urllib.error
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    sys.modules[name] = value
    spec.loader.exec_module(value)
    return value


updater = load('brasa_managed_updater', ROOT / 'raspberry/updater.py')
packager = load('brasa_public_client_packager', ROOT / 'deploy/package_client.py')
client_module = load('brasa_managed_client', ROOT / 'raspberry/client.py')
TOKEN = 'test-device-' + 'x' * 48
OLD = 'b' * 64
NEW = 'a' * 40


def manifest(data):
    return {'protocol': 1, 'version': NEW, 'sha256': hashlib.sha256(data).hexdigest(),
            'size_bytes': len(data), 'filename': updater.PACKAGE_NAME}


def archive_bytes(extra=(), missing=()):
    files = {'client.py': b'print("client")\n', 'requirements.txt': b'fastapi==0.162.0\n',
             'updater.py': b'print("updater")\n', 'install-managed.sh': b'#!/bin/sh\n',
             'web/index.html': b'<html>Brasa</html>'}
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as archive:
        for name, data in files.items():
            if name not in missing:
                archive.writestr(updater.PACKAGE_ROOT + '/' + name, data)
        for name, data in extra:
            archive.writestr(name, data)
    return out.getvalue()


def paired(path):
    path.write_text(json.dumps({'server_url': 'https://203.0.113.7:8443', 'device_token': TOKEN}))
    path.chmod(0o600)
    return path


def installed(base):
    old = base / 'releases' / OLD
    old.mkdir(parents=True)
    (old / 'REVISION').write_text(OLD + '\n')
    (old / 'release.json').write_text(json.dumps({'version': OLD, 'sha256': OLD}))
    (base / 'current').symlink_to(Path('releases') / OLD)
    return old


class Response(io.BytesIO):
    def __init__(self, data, url, headers=None, status=200):
        super().__init__(data)
        self.url, self.headers, self.status = url, headers or {}, status

    def geturl(self):
        return self.url


class Opener:
    def __init__(self, callback):
        self.callback = callback
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        return self.callback(request)


@pytest.mark.parametrize('url', ['http://203.0.113.7:8080', 'http://localhost:8080',
    'https://u:p@host.example', 'https://host.example/path', 'https://host.example?token=x',
    'https://host.example#fragment', ' https://host.example', 'https://host.example\\path'])
def test_update_origin_requires_direct_https_without_url_credentials(url):
    with pytest.raises(updater.UpdateError):
        updater.public_origin(url)
    assert updater.public_origin('https://203.0.113.7:8443/') == 'https://203.0.113.7:8443'


def test_pairing_is_private_and_not_copied_to_release(tmp_path):
    path = paired(tmp_path / 'device.json')
    assert updater.pairing(path)['device_token'] == TOKEN
    path.chmod(0o644)
    with pytest.raises(updater.UpdateError):
        updater.pairing(path)
    path.chmod(0o600)
    link = tmp_path / 'link.json'
    link.symlink_to(path)
    with pytest.raises(updater.UpdateError):
        updater.pairing(link)


@pytest.mark.parametrize('change', [
    {'protocol': True}, {'protocol': 2}, {'version': '../../bad'}, {'version': 'latest'},
    {'sha256': 'bad'}, {'size_bytes': True}, {'size_bytes': updater.MAX_PACKAGE + 1},
    {'size_bytes': 0}, {'filename': 'https://other.example/evil.zip'},
])
def test_manifest_rejects_incompatible_or_unbounded_package(change):
    with pytest.raises(updater.UpdateError):
        updater.validate_manifest({**manifest(b'archive'), **change})


def test_downloader_uses_only_fixed_paired_routes_and_does_not_return_token(tmp_path):
    data = archive_bytes()
    info = manifest(data)
    def response(request):
        if request.full_url.endswith('/manifest'):
            return Response(json.dumps(info).encode(), request.full_url)
        return Response(data, request.full_url, {'Content-Length': str(len(data))})
    opener = Opener(response)
    downloader = updater.Downloader({'server_url': 'https://203.0.113.7:8443', 'device_token': TOKEN}, opener)
    assert downloader.manifest() == info
    target = tmp_path / 'package.zip'
    downloader.package(info, target)
    assert target.read_bytes() == data
    assert [r.full_url for r in opener.requests] == [
        'https://203.0.113.7:8443/api/client-update/manifest',
        'https://203.0.113.7:8443/api/client-update/package']
    assert all(r.get_header('Authorization') == 'Bearer ' + TOKEN for r in opener.requests)
    with pytest.raises(updater.UpdateError):
        with downloader.response('https://attacker.example', '*/*'):
            pass


def test_redirect_and_upstream_error_are_sanitized():
    def redirect(request):
        raise urllib.error.HTTPError(request.full_url, 302, TOKEN, {'Location': 'https://attacker.example'}, io.BytesIO(TOKEN.encode()))
    downloader = updater.Downloader({'server_url': 'https://host.example', 'device_token': TOKEN}, Opener(redirect))
    with pytest.raises(updater.UpdateError) as error:
        downloader.manifest()
    assert TOKEN not in str(error.value) and 'attacker' not in str(error.value)
    assert updater.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://attacker.example') is None


@pytest.mark.parametrize('bad', ['wronghash', 'wrongsize', 'largerstream'])
def test_download_integrity_cannot_be_ignored(tmp_path, bad):
    data = b'actual archive bytes'
    info = manifest(data)
    body = data
    if bad == 'wronghash':
        info['sha256'] = '0' * 64
    if bad == 'wrongsize':
        info['size_bytes'] += 1
    if bad == 'largerstream':
        body += b'x'
    opener = Opener(lambda request: Response(body, request.full_url))
    downloader = updater.Downloader({'server_url': 'https://host.example', 'device_token': TOKEN}, opener)
    with pytest.raises(updater.UpdateError):
        downloader.package(info, tmp_path / 'bad.zip')


@pytest.mark.parametrize('name', ['/tmp/escape', '../escape', 'brasa-mesa-ia-cliente/../escape',
    'brasa-mesa-ia-cliente/.env', 'brasa-mesa-ia-cliente/device.json',
    'brasa-mesa-ia-cliente/server/app.py', 'brasa-mesa-ia-cliente/web/.env',
    'brasa-mesa-ia-cliente/web/assets/device.json', 'brasa-mesa-ia-cliente/web/images/secrets.txt',
    'brasa-mesa-ia-cliente/web/assets/a/../../escape.js', 'brasa-mesa-ia-cliente/web\\escape.js',
    'brasa-mesa-ia-cliente/C:/escape'])
def test_archive_paths_and_private_files_cannot_escape_staging(tmp_path, name):
    path = tmp_path / 'unsafe.zip'
    path.write_bytes(archive_bytes([(name, b'bad')]))
    with pytest.raises(updater.UpdateError):
        updater.extract_package(path, tmp_path / 'staging')
    assert not (tmp_path / 'escape').exists()


def test_archive_symlinks_duplicates_and_missing_required_files_are_rejected(tmp_path):
    out = io.BytesIO(archive_bytes())
    with zipfile.ZipFile(out, 'a') as archive:
        item = zipfile.ZipInfo(updater.PACKAGE_ROOT + '/web/images/link.svg')
        item.create_system = 3
        item.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(item, '../../device.json')
    bad = tmp_path / 'link.zip'
    bad.write_bytes(out.getvalue())
    with pytest.raises(updater.UpdateError):
        updater.extract_package(bad, tmp_path / 'link-stage')
    duplicate = tmp_path / 'duplicate.zip'
    duplicate.write_bytes(archive_bytes([(updater.PACKAGE_ROOT + '/client.py', b'duplicate')]))
    with pytest.raises(updater.UpdateError):
        updater.extract_package(duplicate, tmp_path / 'duplicate-stage')
    missing = tmp_path / 'missing.zip'
    missing.write_bytes(archive_bytes(missing=['updater.py']))
    with pytest.raises(updater.UpdateError):
        updater.extract_package(missing, tmp_path / 'missing-stage')


def test_real_server_packager_and_compiled_assets_are_accepted(tmp_path):
    output = tmp_path / 'actual-client.zip'
    metadata = packager.build_package(ROOT / 'raspberry', ROOT / 'dist', output)
    stage = tmp_path / 'verified'
    updater.extract_package(output, stage)
    initial_install = tmp_path / 'installed'
    updater.copy_source(stage, initial_install)
    for release in (stage, initial_install):
        assert (release / 'web/LICENSE.txt').read_bytes() == (ROOT / 'LICENSE').read_bytes()
        notices = (release / 'web/THIRD-PARTY-NOTICES.md').read_text()
        for package in ('lucide-react', 'react', 'react-dom', 'scheduler'):
            assert f'## {package} - ' in notices
        assert 'Copyright' in notices
        assert 'Copyright (c) Tailwind Labs, Inc.' in (release / 'web/TAILWIND-LICENSE.txt').read_text()
    assert (stage / 'web/images/CREDITS.md').is_file()
    assert (stage / 'client.py').read_bytes() == (ROOT / 'raspberry/client.py').read_bytes()
    assert metadata['size_bytes'] == output.stat().st_size
    assert not (stage / 'device.json').exists()


def test_concurrent_updates_are_refused(tmp_path):
    with updater.locked(tmp_path / 'managed'):
        with pytest.raises(updater.UpdateError):
            with updater.locked(tmp_path / 'managed'):
                pytest.fail('second lock acquired')


def test_failed_health_restores_previous_release_and_service(tmp_path):
    old = installed(tmp_path)
    new = tmp_path / 'releases' / ('a' * 64)
    new.mkdir()
    (new / 'REVISION').write_text(NEW)
    restarted = []
    with pytest.raises(updater.UpdateError, match='anterior'):
        updater.activate(tmp_path, new, NEW,
            restart=lambda: restarted.append((tmp_path / 'current').resolve()), healthy=lambda version: version == OLD)
    assert updater.current_release(tmp_path) == old
    assert restarted == [new, old]


def test_venv_is_built_at_final_inactive_path_and_failed_hash_can_retry(tmp_path, monkeypatch):
    old = installed(tmp_path)
    info = manifest(b'archive')
    target = tmp_path / 'releases' / info['sha256']
    target.mkdir()
    (target / 'diagnostic.txt').write_text('old failed attempt')
    stage = tmp_path / '.stage'
    stage.mkdir()
    built = []
    monkeypatch.setattr(updater, 'build_venv', lambda release: built.append(release))
    assert updater.finish_release(tmp_path, stage, info) == target
    assert built == [target]
    assert (target / 'REVISION').read_text().strip() == NEW
    assert len(list((tmp_path / 'releases').glob('.previous-attempt-*'))) == 1
    assert updater.current_release(tmp_path) == old


def test_failed_dependency_build_keeps_current_and_preserves_diagnostics(tmp_path, monkeypatch):
    old = installed(tmp_path)
    info = manifest(b'archive')
    stage = tmp_path / '.stage'
    stage.mkdir()
    def fail(_):
        raise updater.UpdateError('dependencies unavailable')
    monkeypatch.setattr(updater, 'build_venv', fail)
    with pytest.raises(updater.UpdateError):
        updater.finish_release(tmp_path, stage, info)
    assert updater.current_release(tmp_path) == old
    assert not (tmp_path / 'releases' / info['sha256']).exists()
    assert len(list((tmp_path / 'releases').glob('.failed-build-*'))) == 1


def test_initial_install_failure_does_not_enable_restart_loop(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    source.mkdir()
    archive = tmp_path / 'source.zip'
    archive.write_bytes(archive_bytes())
    updater.extract_package(archive, source / 'content')
    calls = []
    monkeypatch.setattr(updater, 'build_venv', lambda path: None)
    monkeypatch.setattr(updater, 'install_units', lambda *args: None)
    monkeypatch.setattr(updater, 'run', lambda command, **kwargs: calls.append(command))
    def fail(*args):
        raise updater.UpdateError('health failed')
    monkeypatch.setattr(updater, 'activate', fail)
    with pytest.raises(updater.UpdateError):
        updater.install(tmp_path / 'managed', tmp_path / 'no-device.json', source / 'content', None)
    assert ['systemctl', '--user', 'disable', updater.SERVICE] in calls
    assert ['systemctl', '--user', 'enable', updater.SERVICE] not in calls


def test_activity_starting_during_preparation_preserves_current_and_pairing(tmp_path, monkeypatch):
    base = tmp_path / 'managed'
    old = installed(base)
    config = paired(tmp_path / 'device.json')
    original = config.read_bytes()
    data = archive_bytes()
    info = manifest(data)
    class FakeDownload:
        def manifest(self):
            return info
        def package(self, metadata, destination):
            destination.write_bytes(data)
    monkeypatch.setattr(updater, 'build_venv', lambda release: None)
    idle = iter([True, False])
    activated = []
    changed = updater.update(base, config, downloader=FakeDownload(), idle_checker=lambda: next(idle),
                             activate_release=lambda *args: activated.append(args))
    assert changed is False and activated == []
    assert updater.current_release(base) == old and config.read_bytes() == original


@pytest.mark.parametrize('age,expected', [(None, True), (600, True), (601.2, True),
    (599.9, False), (True, False), (-1, False), (float('nan'), False), (float('inf'), False)])
def test_quiet_guard_counts_actual_activity_and_fails_closed(age, expected):
    payload = {'status': 'ok', 'last_activity_age_seconds': age}
    opener = Opener(lambda request: Response(json.dumps(payload).encode(), 'http://127.0.0.1:8080/healthz'))
    assert updater.quiet_client(opener) is expected


def test_managed_units_are_per_user_with_no_catch_up_or_secrets(tmp_path):
    base, config = tmp_path / 'my kiosk', tmp_path / 'private/device.json'
    units, bins = tmp_path / 'units', tmp_path / 'bin'
    updater.install_units(base, config, units, bins)
    service = (units / updater.SERVICE).read_text()
    assert '--config' in service and service.index('--config') < service.index(' serve')
    assert not (units / updater.TIMER).exists()
    assert TOKEN not in ''.join(path.read_text() for path in units.iterdir())
    assert (bins / 'brasa-cliente').stat().st_mode & 0o777 == 0o700
    with pytest.raises(updater.UpdateError):
        updater.unit_quote('/bad\npath')


def test_health_and_activity_signal_are_loopback_only_and_ignore_bootstrap(tmp_path, monkeypatch):
    revision = tmp_path / 'REVISION'
    revision.write_text(NEW)
    monkeypatch.setattr(client_module, 'ROOT', tmp_path)
    config = tmp_path / 'device.json'
    client_module.save_config(config, {'server_url': 'https://restaurant.example', 'device_id': 'device',
        'device_token': TOKEN, 'table': '07', 'gpio_pin': None})
    def upstream(request):
        if request.url.path == '/api/bootstrap':
            return httpx.Response(200, json={'access': {'role': 'device', 'table': '07'}})
        return httpx.Response(200, json={'ok': True})
    app = client_module.create_app(config, transport=httpx.MockTransport(upstream))
    with TestClient(app, base_url='http://localhost:8080') as client:
        initial = client.get('/healthz').json()
        assert initial == {'status': 'ok', 'revision': NEW, 'last_activity_age_seconds': None}
        assert client.get('/api/bootstrap').status_code == 200
        assert client.get('/healthz').json()['last_activity_age_seconds'] is None
        assert client.post('/api/sessions/' + 'a' * 32 + '/activity', json={}).status_code == 200
        age = client.get('/healthz').json()['last_activity_age_seconds']
        assert 0 <= age < 5
        assert client.get('/healthz', headers={'Host': '203.0.113.7:8080'}).status_code == 403


def test_operator_controls_schedule_and_keeps_it_after_disable(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(updater, 'run', calls.append)
    with pytest.raises(updater.UpdateError, match='primeira ativação'):
        updater.set_auto_update(True, units=tmp_path)
    with pytest.raises(updater.UpdateError):
        updater.set_auto_update(True, '25:00', tmp_path)
    assert calls == []
    updater.set_auto_update(True, '23:15', tmp_path)
    timer = tmp_path / updater.TIMER
    before = timer.read_bytes()
    assert b'OnCalendar=*-*-* 23:15:00\n' in before and b'Persistent=false' in before
    updater.set_auto_update(False, units=tmp_path)
    updater.set_auto_update(True, units=tmp_path)
    assert timer.read_bytes() == before
    assert ['systemctl', '--user', 'disable', '--now', updater.TIMER] in calls


def test_health_check_uses_configured_loopback_port(monkeypatch):
    monkeypatch.setenv('MESA_LOCAL_PORT', '9091')
    assert updater.local_health_url() == 'http://127.0.0.1:9091/healthz'
    monkeypatch.setenv('MESA_LOCAL_PORT', 'invalid')
    with pytest.raises(updater.UpdateError):
        updater.local_health_url()
