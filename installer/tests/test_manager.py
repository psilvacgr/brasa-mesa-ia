"""Host-side safety and transition tests with isolated paths and a fake daemon."""
from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


SOURCE = Path(__file__).resolve().parents[1] / 'manager.py'
spec = importlib.util.spec_from_file_location('brasa_installer_manager_tests', SOURCE)
manager = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = manager
assert spec.loader is not None
spec.loader.exec_module(manager)

OLD = 'a' * 40
NEW = 'b' * 40
# The public-origin validator requires a globally routable IP. These tests
# only parse this well-known address; the HTTP tests use a mocked opener.
TEST_URL = 'https://1.1.1.1:8443'


def ready_status(**changes):
    value = {'exists': True, 'admins': 1, 'active_orders': 0, 'open_calls': 0,
             'ready': True, 'tracking_available': True,
             'quiet_for_seconds': 601, 'quiet_required_seconds': 600}
    return {**value, **changes}


class FakeManager(manager.Manager):
    """Use real state/journaling code and model only external daemon effects."""
    def __init__(self, paths):
        super().__init__(paths)
        self.prepare()
        manager.private_write(self.paths.env, 'PUBLIC_BASE_URL=https://1.1.1.1:8443\n'
                              'BRASA_IP=1.1.1.1\nMESA_DEVELOPMENT=0\n'
                              'MESA_DB_PATH=/data/mesa.sqlite3\nOPENAI_API_KEY=PRIVATE_KEY_SENTINEL\n')
        self.events = []
        self.running = set()
        self.database = {'orders': ['existing-order'], 'admins': 1}
        self.snapshots = {}
        self.fail_revision = None
        self.fail_start_number = None
        self.start_count = 0
        self.tls_ok = True
        self.guard_calls = 0
        self.fail_guard_number = None

    def slot(self, revision, **changes):
        directory = self.paths.root / 'generations' / revision
        manager.private_dir(directory)
        manager.private_write(directory / 'server.env.snapshot', self.paths.env.read_bytes())
        return {'revision': revision, 'image': 'brasa-mesa-ia:' + revision,
                'generation': str(directory), 'app_enabled': True, 'proxy_enabled': True, **changes}

    def state_for(self, slot):
        state = {'schema': 1, 'volume': 'brasa-mesa-ia_brasa_data', 'current': slot,
                 'previous': None, 'trusted_revision': slot['revision'] if slot else None}
        self.save_state(state)
        if slot:
            self.point_runtime(slot)
        self.events.clear()
        return state

    def save_state(self, state):
        if hasattr(self, 'events'):
            self.events.append(('save', state.get('current', {}).get('revision') if state.get('current') else None))
        super().save_state(state)

    def point_runtime(self, slot):
        self.events.append(('point', slot['revision']))
        super().point_runtime(slot)

    def docker(self, *args, **kwargs):
        self.events.append(('docker', args))
        return subprocess.CompletedProcess(args, 0, '{}', '')

    def compose(self, generation, *args, **kwargs):
        self.events.append(('compose', str(generation), args))
        return subprocess.CompletedProcess(args, 0, '', '')

    def offline(self, slot):
        self.events.append(('offline', slot['revision'] if slot else None))
        self.running.clear()

    def assert_offline(self):
        self.events.append(('assert-offline',))
        if self.running:
            raise manager.Failure('Fake daemon still has traffic or an app.')

    def guard(self, image, state, **kwargs):
        self.guard_calls += 1
        self.events.append(('guard', image, kwargs))
        if self.guard_calls == self.fail_guard_number:
            raise manager.Busy('New customer activity detected.')
        return ready_status()

    def backup(self, image, state, label):
        self.assert_offline()
        name = label + '-' + str(len(self.snapshots)) + '.sqlite3'
        self.snapshots[name] = copy.deepcopy(self.database)
        self.events.append(('backup', name, image))
        return name

    def restore(self, image, state, name):
        self.assert_offline()
        self.database = copy.deepcopy(self.snapshots[name])
        self.events.append(('restore', name, image))

    def ensure_admin(self, image, state):
        self.events.append(('admin', image))
        self.database['admins'] = 1

    def start_app(self, slot):
        self.start_count += 1
        self.events.append(('app', slot['revision']))
        self.running.add('app')
        if slot['revision'] == self.fail_revision or self.start_count == self.fail_start_number:
            self.database['orders'].append('candidate-schema-write')
            raise manager.Failure('Fake candidate failed health validation.')

    def database_info(self, image, state):
        self.events.append(('inspect-db', image))
        return {'exists': True, 'admins': self.database['admins'], 'active_orders': 0, 'open_calls': 0}

    def start_proxy(self, slot):
        if slot.get('proxy_enabled'):
            if self.paths.journal.exists():
                raise AssertionError('Traffic opened before recovery journal was removed.')
            self.events.append(('proxy', slot['revision']))
            self.running.add('proxy')

    def tls_status(self, timeout=90):
        self.events.append(('tls',))
        return self.tls_ok

    def refresh_installer(self, slot):
        self.events.append(('refresh', slot['revision']))

    def ensure_network(self, state):
        self.events.append(('network',))
        state.update(network='brasa-mesa-ia_managed', proxy_ip='172.30.99.253')
        return manager.patch_env(self.paths.env.read_text(), {'FORWARDED_ALLOW_IPS': '127.0.0.1,::1,172.30.99.253'})

    def auto_update(self, enabled):
        self.events.append(('timer', enabled))


class PathsCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='brasa-manager-test-')
        self.base = Path(self.temporary.name)
        self.paths = manager.Paths(root=self.base / 'opt', config=self.base / 'etc', lock=self.base / 'operation.lock',
                                   units=self.base / 'units')
        self.paths.units.mkdir()

    def tearDown(self):
        self.temporary.cleanup()


class PrimitiveTests(PathsCase):
    def test_public_origin_accepts_public_ip_and_normalizes_one_trailing_slash(self):
        self.assertEqual(manager.public_origin('https://1.1.1.1:8443/'),
                         ('https://1.1.1.1:8443', '1.1.1.1'))

    def test_public_origin_rejects_unusable_or_credential_bearing_origins(self):
        rejected = ['http://1.1.1.1:8443', 'https://127.1', 'https://example.com:80',
                    'https://127.0.0.1:8443', 'https://192.168.1.20:8443', 'https://100.64.0.1:8443',
                    'https://-example.com', 'https://host.example:65536', 'https://[2606:4700::1111]:8443',
                    'https://host.example:0', 'https://host.example?x', 'https://host..example',
                    'https://example.com\n', 'https://host.example:443/path',
                    'https://u:p@1.1.1.1:8443', 'https://1.1.1.1:8443/path',
                    'https://1.1.1.1:8443?key=value', 'https://1.1.1.1:8443#x',
                    ' https://1.1.1.1:8443', 'https://1.1.1.1:8443 ']
        for value in rejected:
            with self.subTest(value=value):
                with self.assertRaises(manager.Failure):
                    manager.public_origin(value)

    def test_operator_origins_select_dns_or_ip_and_derive_the_public_port(self):
        for supplied, canonical, host, port, field in (
                ('https://Table.Service.Example:9543/', 'https://table.service.example:9543',
                 'table.service.example', '9543', 'BRASA_DOMAIN'),
                ('https://menu.example:443', 'https://menu.example', 'menu.example', '443', 'BRASA_DOMAIN'),
                ('https://1.1.1.1', 'https://1.1.1.1', '1.1.1.1', '443', 'BRASA_IP')):
            with self.subTest(supplied=supplied):
                config = manager.proxy_settings(supplied)
                self.assertEqual((config['PUBLIC_BASE_URL'], config[field], config['BRASA_HTTPS_PORT']),
                                 (canonical, host, port))

    def test_env_patch_preserves_secret_and_literal_shell_text_without_evaluation(self):
        marker = self.base / 'MUST_NOT_EXIST'
        secret = f'export OPENAI_API_KEY="PRIVATE_KEY_$(touch {marker})"\n'
        old = '# keep comment\n' + secret + ' export PUBLIC_BASE_URL = https://old.example\nOTHER=`whoami`\n'
        patched = manager.patch_env(old, {'PUBLIC_BASE_URL': TEST_URL, 'MESA_DEVELOPMENT': '0'})
        self.assertIn(secret, patched)
        self.assertIn('# keep comment\n', patched)
        self.assertIn('OTHER=`whoami`\n', patched)
        self.assertIn('PUBLIC_BASE_URL=' + TEST_URL, patched)
        self.assertNotIn('https://old.example', patched)
        self.assertEqual(manager.env_value(patched, 'PUBLIC_BASE_URL'), TEST_URL)
        self.assertEqual(manager.patch_env(patched, {'PUBLIC_BASE_URL': TEST_URL, 'MESA_DEVELOPMENT': '0'}), patched)
        self.assertFalse(marker.exists())

    def test_env_patch_replaces_duplicate_exported_keys_and_rejects_newline_injection(self):
        result = manager.patch_env('PUBLIC_BASE_URL=old\n  export PUBLIC_BASE_URL = also-old\n',
                                   {'PUBLIC_BASE_URL': TEST_URL})
        self.assertEqual(result.count('PUBLIC_BASE_URL=' + TEST_URL), 2)
        for changes in ({'bad-name': 'value'}, {'OK': 'one\nPASSWORD=leak'}, {'OK': 'one\rOTHER=leak'}):
            with self.subTest(changes=changes):
                with self.assertRaises(manager.Failure):
                    manager.patch_env('', changes)

    def test_validate_environment_accepts_consistent_production_configuration(self):
        value = ('PUBLIC_BASE_URL=https://1.1.1.1:8443\nBRASA_IP=1.1.1.1\n'
                 'MESA_DEVELOPMENT=0\nMESA_DB_PATH=/data/mesa.sqlite3\nOPENAI_API_KEY=PRIVATE_ENV_SENTINEL\n')
        self.assertEqual(manager.validate_environment(value), TEST_URL)

    def test_validate_environment_rejects_inconsistent_origin_insecure_mode_and_other_database(self):
        base = ('PUBLIC_BASE_URL=https://1.1.1.1:8443\nBRASA_IP=1.1.1.1\n'
                'MESA_DEVELOPMENT=0\nMESA_DB_PATH=/data/mesa.sqlite3\n')
        invalid = [{'PUBLIC_BASE_URL': 'http://1.1.1.1:8443'}, {'BRASA_IP': '192.0.2.2'},
                   {'BRASA_IP': ''}, {'MESA_DEVELOPMENT': '1'}, {'MESA_DEVELOPMENT': ''},
                   {'MESA_DB_PATH': '/data/another.sqlite3'}, {'MESA_DB_PATH': ''}]
        for changes in invalid:
            with self.subTest(changes=changes):
                with self.assertRaises(manager.Failure):
                    manager.validate_environment(manager.patch_env(base, changes))

    def test_private_write_is_atomic_private_and_refuses_regular_or_dangling_symlinks(self):
        path = self.base / 'server.env'
        manager.private_write(path, b'first-secret')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        manager.private_write(path, 'second-secret')
        self.assertEqual(path.read_bytes(), b'second-secret')
        self.assertFalse(list(self.base.glob('.brasa-write-*')))
        for target in (path, self.base / 'not-created'):
            linked = self.base / ('link-' + target.name)
            linked.symlink_to(target)
            with self.assertRaises(manager.Failure):
                manager.private_write(linked, 'must-not-write')
        self.assertEqual(path.read_bytes(), b'second-secret')
        self.assertFalse((self.base / 'not-created').exists())

    def test_operation_lock_blocks_concurrent_process_and_releases_afterward(self):
        child = ('import fcntl,os,sys; fd=os.open(sys.argv[1],os.O_RDWR); '
                 'fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)')
        with manager.operation_lock(self.paths.lock):
            result = subprocess.run([sys.executable, '-c', child, str(self.paths.lock)], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            with self.assertRaises(manager.Busy):
                with manager.operation_lock(self.paths.lock):
                    self.fail('A concurrent manager acquired the same lock.')
        with manager.operation_lock(self.paths.lock):
            pass
        self.assertEqual(self.paths.lock.stat().st_mode & 0o777, 0o600)

    def test_operation_lock_refuses_symlink(self):
        target = self.base / 'target'
        target.write_text('preserve')
        self.paths.lock.symlink_to(target)
        with self.assertRaises(manager.Failure):
            with manager.operation_lock(self.paths.lock):
                pass
        self.assertEqual(target.read_text(), 'preserve')

    def test_runner_strips_remote_daemon_agent_and_secret_environment(self):
        captured = {}
        def run(args, **kwargs):
            captured.update(kwargs)
            return subprocess.CompletedProcess(args, 1, 'PRIVATE_REMOTE_OUTPUT', 'PRIVATE_ERROR')
        with mock.patch.dict(os.environ, {'DOCKER_HOST': 'tcp://remote.invalid', 'SSH_AUTH_SOCK': '/tmp/agent',
                                          'OPENAI_API_KEY': 'PRIVATE_ENV_SECRET', 'PYTHONPATH': '/untrusted'}):
            with mock.patch.object(manager.subprocess, 'run', side_effect=run):
                with self.assertRaises(manager.Failure) as raised:
                    manager.Runner()(['git', 'fetch'])
        for key in ('DOCKER_HOST', 'DOCKER_CONTEXT', 'SSH_AUTH_SOCK', 'OPENAI_API_KEY', 'PYTHONPATH'):
            self.assertNotIn(key, captured['env'])
        self.assertNotIn('PRIVATE_', str(raised.exception))


class GuardTests(PathsCase):
    def instance(self, status):
        instance = manager.Manager(self.paths)
        instance.database_info = lambda image, state: {'exists': True, 'admins': 1, 'active_orders': 0, 'open_calls': 0,
                                                       'ready': False, 'tracking_available': False}
        instance.image_task = lambda image, state, args, **kwargs: subprocess.CompletedProcess(args, 0, json.dumps(status), '')
        return instance

    def test_automatic_update_requires_available_tracking_and_quiet_window(self):
        for status in (ready_status(tracking_available=False, ready=False),
                       ready_status(ready=False, quiet_for_seconds=3),
                       ready_status(active_orders=1), ready_status(open_calls=1)):
            with self.subTest(status=status):
                with self.assertRaises(manager.Busy):
                    self.instance(status).guard('old-image', {}, automatic=True)
        self.assertTrue(self.instance(ready_status()).guard('old-image', {}, automatic=True)['ready'])

    def test_missing_tracking_command_fails_closed_for_automatic_update(self):
        instance = self.instance({})
        instance.image_task = lambda *args, **kwargs: subprocess.CompletedProcess([], 2, '', 'old CLI')
        with self.assertRaises(manager.Busy):
            instance.guard('old-image', {}, automatic=True)
        # Initial adoption can proceed only when the independent business counts are idle.
        self.assertFalse(instance.guard('old-image', {}, initial=True)['ready'])
        instance.database_info = lambda *args: {'exists': True, 'admins': 1, 'active_orders': 1, 'open_calls': 0}
        with self.assertRaises(manager.Busy):
            instance.guard('old-image', {}, initial=True)

    def test_malformed_readiness_never_becomes_truthy_permission(self):
        invalid = [None, [], 'ready', {}, ready_status(ready='false'), ready_status(tracking_available='false'),
                   ready_status(active_orders=-1), ready_status(open_calls=True),
                   ready_status(quiet_for_seconds=-1), ready_status(quiet_for_seconds=float('nan')),
                   ready_status(quiet_for_seconds=float('inf')), ready_status(quiet_required_seconds=1),
                   ready_status(quiet_for_seconds=599), ready_status(tracking_available=False)]
        for status in invalid:
            with self.subTest(status=status):
                with self.assertRaises(manager.Failure):
                    self.instance(status).guard('old-image', {}, automatic=True)

    def test_manual_busy_override_is_explicit_and_does_not_make_automatic_tracking_optional(self):
        instance = self.instance(ready_status(ready=False, active_orders=2))
        with self.assertRaises(manager.Busy):
            instance.guard('old-image', {})
        self.assertEqual(instance.guard('old-image', {}, allow_busy=True)['active_orders'], 2)
        with self.assertRaises(manager.Busy):
            instance.guard('old-image', {}, automatic=True, allow_busy=True)


class TLSProbeTests(PathsCase):
    def setUp(self):
        super().setUp()
        self.instance = manager.Manager(self.paths)
        self.instance.prepare()
        manager.private_write(self.paths.env, 'PUBLIC_BASE_URL=' + TEST_URL + '\n')

    def response(self, body, status=200):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = status
        response.read.return_value = body
        return response

    def test_tls_probe_requires_the_expected_json_health_body(self):
        for body, status, expected in [(b'{"status":"ok"}', 200, True), (b'<html>OK</html>', 200, False),
                                       (b'{"status":"wrong"}', 200, False), (b'{"status":"ok"}', 503, False),
                                       (b'{"status":"ok","other":"service"}', 200, False)]:
            with self.subTest(body=body, status=status):
                response = self.response(body, status)
                opener = mock.Mock()
                opener.open.return_value = response
                with mock.patch.object(manager.urllib.request, 'build_opener', return_value=opener):
                    self.assertEqual(self.instance.tls_status(timeout=0), expected)
                opener.open.assert_called_once_with(TEST_URL + '/healthz', timeout=5)
                if status == 200:
                    response.read.assert_called_once_with(4096)

    def test_tls_probe_disables_environment_proxy_and_redirect_following(self):
        opener = mock.Mock()
        opener.open.side_effect = manager.urllib.error.HTTPError(TEST_URL, 302, 'Found', {}, None)
        with mock.patch.object(manager.urllib.request, 'build_opener', return_value=opener) as build:
            self.assertFalse(self.instance.tls_status(timeout=0))
        proxy, redirects = build.call_args.args
        self.assertEqual(proxy.proxies, {})
        request = manager.urllib.request.Request(TEST_URL + '/healthz')
        self.assertIsNone(redirects.redirect_request(request, None, 302, 'Found', {}, 'https://other.example/'))


class EnvironmentImportTests(PathsCase):
    def setUp(self):
        super().setUp()
        self.instance = manager.Manager(self.paths)
        self.instance.prepare()
        self.source = self.base / 'source'
        self.release = self.base / 'release'
        self.release.mkdir()
        self.template = b'# fallback template\nPUBLIC_BASE_URL=https://old.example\nOPENAI_API_KEY=\nMESA_DEVELOPMENT=1\n'
        (self.release / '.env.example').write_bytes(self.template)

    def import_without_prompt(self, *, adopting=True):
        with mock.patch.object(manager.sys.stdin, 'isatty', return_value=False):
            with mock.patch.object(manager.getpass, 'getpass', side_effect=AssertionError('A noninteractive install must never prompt.')):
                return self.instance.import_environment(self.source if adopting else None, TEST_URL, release=self.release, state=self.instance.read_state())

    def assert_preserved_private_backup(self, original):
        backups = list((self.paths.config / 'backups').glob('server-before-install-*.env'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.paths.env.stat().st_mode & 0o777, 0o600)

    def test_fresh_install_ignores_working_directory_and_uses_only_the_release_template(self):
        self.source.mkdir()
        (self.source / '.env').write_text('OPENAI_TEXT_MODEL=another-restaurant\n')
        (self.source / '.env.example').write_text('OPENAI_TEXT_MODEL=local-template\n')
        # An unrelated checkout may even have a local env alongside the signed template.
        (self.release / '.env').write_text('OPENAI_TEXT_MODEL=release-local\n')
        previous = os.getcwd()
        try:
            os.chdir(self.source)
            original = self.import_without_prompt(adopting=False)
        finally:
            os.chdir(previous)
        self.assertEqual(original, self.template)
        configured = self.paths.env.read_text()
        self.assertEqual(manager.env_value(configured, 'PUBLIC_BASE_URL'), TEST_URL)
        self.assertEqual(manager.env_value(configured, 'MESA_DEVELOPMENT'), '0')
        self.assertEqual(manager.env_value(configured, 'MESA_DB_PATH'), '/data/mesa.sqlite3')
        self.assertEqual(manager.env_value(configured, 'OPENAI_API_KEY'), '')
        self.assertEqual(manager.env_value(configured, 'OPENAI_TEXT_MODEL'), '')
        self.assert_preserved_private_backup(original)

    def test_domain_generation_preserves_contact_selects_correct_proxy_and_uses_configured_port(self):
        self.source.mkdir()
        (self.source / '.env').write_text('ACME_EMAIL=owner@example.invalid\n')
        origin = 'https://mesa.example:9543'
        with mock.patch.object(manager.sys.stdin, 'isatty', return_value=False):
            self.instance.import_environment(self.source, origin, release=self.release, state=self.instance.read_state())
        cfg = self.paths.env.read_text()
        self.assertEqual(manager.validate_environment(cfg), origin)
        (self.release / 'deploy').mkdir()
        for name in manager.DOMAIN_FILES:
            (self.release / name).write_text('fixture')
        slot = self.instance.make_generation(self.release, 'brasa-mesa-ia:' + NEW, NEW,
                                             {'volume': 'test', 'network': 'test', 'proxy_ip': '172.30.0.2'})
        gen = Path(slot['generation'])
        self.assertEqual(manager.proxy_service(gen), 'caddy')
        self.assertFalse((gen / 'compose.ip.yaml').exists())
        self.assertEqual(manager.env_value((gen / '.env').read_text(), 'BRASA_HTTPS_PORT'), '9543')
        self.assertEqual(json.loads((gen / 'compose.installer.json').read_text())
                         ['services']['caddy']['networks']['default']['ipv4_address'], '172.30.0.2')

    def test_first_admin_uses_operators_account_and_adoption_skips_account_setup(self):
        with (mock.patch.object(self.instance, 'database_info') as info,
              mock.patch.object(manager.sys.stdin, 'isatty', return_value=True),
              mock.patch('builtins.input', return_value='turno.almoco') as prompt,
              mock.patch.object(self.instance, 'image_task') as task, contextlib.redirect_stdout(io.StringIO())):
            info.return_value = {'admins': 0}
            self.instance.ensure_admin('image', {})
            self.assertIn('--username=turno.almoco', task.call_args.args[2])
            self.assertTrue(task.call_args.kwargs['interactive'])
            info.return_value = {'admins': 1}
            self.instance.ensure_admin('image', {})
            self.assertEqual((prompt.call_count, task.call_count), (1, 1))

    def test_profile_is_transmitted_over_stdin_and_only_explicitly(self):
        state = {'volume': 'test'}
        contents = '{"settings":{"restaurant_name":"Exemplo de teste"}}'
        with mock.patch.object(self.instance, 'docker') as run:
            run.return_value.returncode = 0
            self.instance.profile_task('image', state, 'import', contents)
            command = run.call_args
            self.assertIn('-i', command.args)
            self.assertIn('--file', command.args)
            self.assertNotIn(contents, command.args)
            self.assertEqual(command.kwargs['input'], contents)
            self.assertIn('none', command.args)
        source = self.base / 'profile.json'
        source.write_text(contents)
        self.assertEqual(manager.read_restaurant_profile(source), contents)
        link = self.base / 'other.json'
        link.symlink_to(source)
        with self.assertRaises(manager.Failure):
            manager.read_restaurant_profile(link)

    def test_adoption_refuses_to_replace_an_existing_origin(self):
        self.source.mkdir()
        original = b'PUBLIC_BASE_URL=https://previous.example\nBRASA_IP=192.0.2.9\n'
        (self.source / '.env').write_bytes(original)
        with self.assertRaisesRegex(manager.Failure, 'origem informada'):
            self.import_without_prompt()
        self.assertEqual((self.source / '.env').read_bytes(), original)
        self.assertFalse(self.paths.env.exists())

    def test_existing_server_configuration_has_priority_over_source_and_template(self):
        self.source.mkdir()
        (self.source / '.env').write_text('OPENAI_API_KEY=SOURCE_KEY_SENTINEL\nPRIORITY=source\n')
        original = b'OPENAI_API_KEY=SERVER_KEY_SENTINEL\nPRIORITY=configured-server\nMESA_DB_PATH=/data/mesa.sqlite3\n'
        manager.private_write(self.paths.env, original)
        self.assertEqual(self.import_without_prompt(), original)
        configured = self.paths.env.read_text()
        self.assertIn('OPENAI_API_KEY=SERVER_KEY_SENTINEL\n', configured)
        self.assertIn('PRIORITY=configured-server\n', configured)
        self.assertNotIn('SOURCE_KEY_SENTINEL', configured)
        self.assert_preserved_private_backup(original)

    def test_source_environment_has_priority_over_both_example_templates(self):
        self.source.mkdir()
        original = b'OPENAI_API_KEY=SOURCE_KEY_SENTINEL\nPRIORITY=source\n'
        (self.source / '.env').write_bytes(original)
        (self.source / '.env.example').write_text('PRIORITY=source-example\nOPENAI_API_KEY=\n')
        self.assertEqual(self.import_without_prompt(), original)
        self.assertIn('OPENAI_API_KEY=SOURCE_KEY_SENTINEL\n', self.paths.env.read_text())
        self.assertIn('PRIORITY=source\n', self.paths.env.read_text())
        self.assert_preserved_private_backup(original)


class InstallationModeTests(PathsCase):
    def setUp(self):
        super().setUp()
        self.source = self.base / 'adopt'
        self.source.mkdir()
        self.instance = manager.Manager(self.paths)
        self.instance.prepare()
        self.instance.containers = mock.Mock(return_value=[])
        self.instance.docker = mock.Mock(return_value=subprocess.CompletedProcess([], 0, '', ''))
        self.instance.fetch_release = mock.Mock(side_effect=AssertionError('Must stop before fetching.'))

    def test_cli_requires_an_explicit_adoption_directory(self):
        with (mock.patch.object(manager, 'Manager', return_value=self.instance),
              mock.patch.object(manager.os, 'geteuid', return_value=0),
              mock.patch.object(self.instance, 'install') as install):
            for options, expected in (([], None), (['--adopt', str(self.source)], self.source)):
                self.assertEqual(manager.main(['install', '--public-url', TEST_URL, *options]), 0)
                self.assertEqual(install.call_args.args, (expected, TEST_URL))

    def test_fresh_install_stops_before_reading_a_legacy_data_or_certificate_volume(self):
        for name in ('brasa_data', 'caddy_config', 'caddy_data', 'caddy_ip_config', 'caddy_ip_data'):
            with self.subTest(name=name):
                self.instance.docker.return_value.stdout = f'{manager.PROJECT}_{name}\n'
                with self.assertRaisesRegex(manager.Failure, '--adopt'):
                    self.instance.install(None, TEST_URL)
        self.assertTrue(all(call.args == ('volume', 'ls', '--format', '{{.Name}}')
                            for call in self.instance.docker.call_args_list))
        self.assertFalse(self.paths.state.exists())
        self.assertFalse(self.paths.env.exists())

    def test_untracked_managed_env_is_preserved_and_explicit_adoption_is_required(self):
        original = b'OPENAI_TEXT_MODEL=previous-test-model\n'
        manager.private_write(self.paths.env, original)
        with self.assertRaisesRegex(manager.Failure, '--adopt'):
            self.instance.install(None, TEST_URL)
        self.assertEqual(self.paths.env.read_bytes(), original)
        self.instance.docker.assert_not_called()
        self.instance.fetch_release.assert_not_called()

    def test_existing_containers_must_belong_to_the_explicit_adoption_directory(self):
        self.instance.containers.return_value = [{'Config': {'Labels': {
            'com.docker.compose.project.working_dir': str(self.source)}}}]
        for wrong_source in (None, self.base):
            with self.subTest(source=wrong_source), self.assertRaisesRegex(manager.Failure, '--adopt'):
                self.instance.install(wrong_source, TEST_URL)
        self.assertFalse(self.paths.state.exists())
        self.assertFalse(self.paths.env.exists())
        self.instance.check_install(self.source, TEST_URL, self.instance.read_state())
        self.instance.containers.return_value = [{'Config': {'Labels': {}}}]
        with self.assertRaisesRegex(manager.Failure, '--adopt'):
            self.instance.check_install(self.source, TEST_URL, self.instance.read_state())

    def test_mistyped_adoption_directory_does_not_start_a_new_installation(self):
        with self.assertRaisesRegex(manager.Failure, 'pasta existente'):
            self.instance.install(self.source / 'missing', TEST_URL)
        self.instance.docker.assert_not_called()
        self.assertFalse(self.paths.state.exists())

    def test_retry_resumes_its_original_mode_and_origin(self):
        state = self.instance.read_state()
        state['initial_install'] = self.instance.install_request(None, TEST_URL)
        manager.private_write(self.paths.env, 'from own install')
        self.instance.check_install(None, TEST_URL, state)
        for source, origin in ((self.source, TEST_URL), (None, 'https://other.example')):
            with self.subTest(source=source, origin=origin), self.assertRaisesRegex(manager.Failure, 'Retome'):
                self.instance.check_install(source, origin, state)
        # An unrelated project started during an interruption still blocks us.
        self.instance.containers.return_value = [{'Config': {'Labels': {
            'com.docker.compose.project.working_dir': str(self.source)}}}]
        with self.assertRaisesRegex(manager.Failure, '--adopt'):
            self.instance.check_install(None, TEST_URL, state)

    def test_volume_that_appears_between_attempts_is_never_mounted_as_our_own(self):
        state = {**self.instance.read_state(), 'volume_owner': 'test-owner'}
        state['initial_install'] = self.instance.install_request(None, TEST_URL)
        data = state['volume']
        certs = f'{manager.PROJECT}_caddy_ip_data'
        def docker(*args):
            output = ''
            if args[:2] == ('volume', 'ls'):
                output = data if '--filter' in args else f'{data}\n{certs}'
            return subprocess.CompletedProcess(args, 0, output, '')
        self.instance.docker.side_effect = docker
        with self.assertRaisesRegex(manager.Failure, 'certificados'):
            self.instance.check_install(None, TEST_URL, state)
        manager.private_write(self.paths.env, f'PUBLIC_BASE_URL={TEST_URL}\n')
        with self.assertRaisesRegex(manager.Failure, 'certificados'):
            self.instance.initialize_volume('example', state)
        self.assertFalse(any(call.args[0] == 'run' for call in self.instance.docker.call_args_list))
        self.instance.docker.assert_any_call('volume', 'create', '--label',
                                            f'{manager.VOLUME_OWNER}=test-owner', certs)

    def test_new_install_cannot_update_an_existing_managed_restaurant(self):
        self.instance.save_state({**self.instance.read_state(), 'installation_complete': True})
        with self.assertRaisesRegex(manager.Failure, 'já tem uma instalação'):
            self.instance.install(None, TEST_URL)
        self.instance.docker.assert_not_called()
        self.instance.fetch_release.assert_not_called()


class TransitionTests(PathsCase):
    def setUp(self):
        super().setUp()
        self.instance = FakeManager(self.paths)
        self.old = self.instance.slot(OLD)
        self.new = self.instance.slot(NEW)
        self.state = self.instance.state_for(self.old)
        self.instance.running = {'app', 'proxy'}

    def activate(self, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.instance.activate(self.state, self.new, **kwargs)

    def event_index(self, kind, revision=None):
        return next(i for i, event in enumerate(self.instance.events)
                    if event[0] == kind and (revision is None or len(event) > 1 and event[1] == revision))

    def test_success_creates_offline_snapshot_then_admin_and_health_before_opening_traffic(self):
        self.instance.database['admins'] = 0
        self.activate(initial=True)
        self.assertLess(self.event_index('offline'), self.event_index('backup'))
        self.assertLess(self.event_index('backup'), self.event_index('admin'))
        self.assertLess(self.event_index('admin'), self.event_index('app', NEW))
        self.assertLess(self.event_index('inspect-db'), self.event_index('proxy', NEW))
        self.assertEqual(self.state['current']['revision'], NEW)
        self.assertEqual(self.state['previous']['revision'], OLD)
        self.assertFalse(self.state['traffic_pending'])
        self.assertFalse(self.paths.journal.exists())
        snapshot = self.instance.snapshots[self.state['last_backup']]
        self.assertEqual(snapshot['admins'], 0)
        self.assertEqual(self.instance.database['admins'], 1)

    def test_candidate_failure_restores_snapshot_and_old_configuration_before_proxy(self):
        self.instance.fail_revision = NEW
        before = copy.deepcopy(self.instance.database)
        with self.assertRaises(manager.Failure):
            self.activate()
        self.assertEqual(self.instance.database, before)
        self.assertEqual(self.state['current']['revision'], OLD)
        self.assertEqual(self.instance.read_state()['current']['revision'], OLD)
        self.assertLess(self.event_index('restore'), self.event_index('proxy', OLD))
        self.assertNotIn(('proxy', NEW), self.instance.events)
        self.assertFalse(self.paths.journal.exists())

    def test_customer_activity_after_build_aborts_before_public_services_stop(self):
        instance = self.instance
        instance.fetch_release = lambda state, accept_history_change=None: (NEW, self.base / 'release')
        instance.build = lambda revision, release: instance.events.append(('build', revision)) or 'brasa-mesa-ia:' + revision
        instance.make_generation = lambda *args, **kwargs: self.new
        instance.audit_ports = lambda: instance.events.append(('audit',))
        instance.save_state({**instance.read_state(), "signed_updates_opt_in": True})
        instance.fail_guard_number = 2
        with self.assertRaises(manager.Busy):
            instance.update(automatic=True)
        self.assertIn(('build', NEW), instance.events)
        self.assertFalse(any(event[0] == 'offline' for event in instance.events))
        self.assertEqual(instance.running, {'app', 'proxy'})

    def test_final_guard_after_graceful_stop_blocks_racing_customer_activity(self):
        self.instance.fail_guard_number = 1
        with self.assertRaises(manager.Busy):
            self.activate(automatic=True)
        self.assertEqual(self.state['current']['revision'], OLD)
        self.assertFalse(any(event[0] == 'backup' for event in self.instance.events))
        self.assertIn(('proxy', OLD), self.instance.events)
        self.assertNotIn(('app', NEW), self.instance.events)

    def test_crash_after_candidate_state_write_before_journal_unlink_restores_memory_and_disk_state(self):
        before = copy.deepcopy(self.instance.database)
        with mock.patch.object(manager, 'durable_unlink', side_effect=SystemExit('simulated power loss')):
            with self.assertRaises(SystemExit):
                self.activate()
        self.assertEqual(self.state['current']['revision'], NEW)
        self.assertEqual(self.instance.read_state()['current']['revision'], NEW)
        self.assertTrue(self.paths.journal.exists())
        self.assertNotIn(('proxy', NEW), self.instance.events)
        # Simulate partial schema changes that must disappear with the saved DB.
        self.instance.database['orders'].append('interrupted-candidate-data')
        with contextlib.redirect_stdout(io.StringIO()):
            self.instance.recover_pending(self.state)
        self.assertEqual(self.instance.database, before)
        self.assertEqual(self.state['current']['revision'], OLD)
        self.assertEqual(self.instance.read_state()['current']['revision'], OLD)
        self.assertEqual(self.paths.runtime.resolve(), Path(self.old['generation']).resolve())
        self.assertLess(self.event_index('restore'), self.event_index('proxy', OLD))
        self.assertFalse(self.paths.journal.exists())

    def test_committed_traffic_pending_resumes_without_restoring_an_old_database(self):
        self.state.update(current=self.new, previous=self.old, traffic_pending=True)
        self.instance.save_state(self.state)
        self.instance.running.clear()
        self.instance.database['orders'].append('order-after-commit')
        expected = copy.deepcopy(self.instance.database)
        self.instance.events.clear()
        self.instance.recover_pending(self.state)
        self.assertEqual(self.instance.database, expected)
        self.assertEqual(self.state['current']['revision'], NEW)
        self.assertFalse(self.state['traffic_pending'])
        self.assertIn(('proxy', NEW), self.instance.events)
        self.assertFalse(any(event[0] in ('restore', 'backup') for event in self.instance.events))

    def test_https_failure_after_proxy_start_leaves_recoverable_candidate_and_keeps_new_orders(self):
        self.instance.tls_ok = False
        with self.assertRaises(manager.Failure):
            self.activate()
        self.assertFalse(self.paths.journal.exists())
        self.assertTrue(self.state['traffic_pending'])
        self.assertEqual(self.state['current']['revision'], NEW)
        self.instance.database['orders'].append('order-during-https-verification')
        expected = copy.deepcopy(self.instance.database)
        self.instance.tls_ok = True
        self.instance.recover_pending(self.state)
        self.assertEqual(self.instance.database, expected)
        self.assertFalse(any(event[0] == 'restore' for event in self.instance.events))
        self.assertFalse(self.state['traffic_pending'])

    def test_code_rollback_retains_current_orders_and_saves_a_new_pre_rollback_snapshot(self):
        self.state.update(current=self.new, previous=self.old, trusted_revision=NEW)
        self.instance.save_state(self.state)
        self.instance.database['orders'].append('order-since-last-upgrade')
        before = copy.deepcopy(self.instance.database)
        self.instance.audit_ports = lambda: None
        with contextlib.redirect_stdout(io.StringIO()):
            self.instance.rollback()
        result = self.instance.read_state()
        self.assertEqual(result['current']['revision'], OLD)
        self.assertEqual(result['trusted_revision'], NEW)
        self.assertEqual(self.instance.database, before)
        self.assertTrue(result['last_backup'].startswith('pre-rollback-'))
        self.assertEqual(self.instance.snapshots[result['last_backup']], before)
        self.assertFalse(any(event[0] == 'restore' for event in self.instance.events))
        self.assertLess(self.event_index('tls'), self.event_index('timer', False))

    def test_failed_rollback_restores_current_release_before_leaving_timer_unchanged(self):
        self.state.update(current=self.new, previous=self.old, trusted_revision=NEW)
        self.instance.save_state(self.state)
        self.instance.fail_revision = OLD
        self.instance.audit_ports = lambda: None
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(manager.Failure):
                self.instance.rollback()
        self.assertEqual(self.instance.read_state()['current']['revision'], NEW)
        self.assertFalse(any(event[0] == 'timer' for event in self.instance.events))

    def test_staged_environment_is_applied_only_after_offline_database_backup(self):
        original = self.paths.env.read_bytes()
        replacement = manager.patch_env(original.decode(), {'FORWARDED_ALLOW_IPS': '127.0.0.1,::1,172.30.99.253'})
        inspected = []
        backup = self.instance.backup
        start_app = self.instance.start_app
        def observe_backup(*args, **kwargs):
            inspected.append(('at-backup', self.paths.env.read_bytes()))
            return backup(*args, **kwargs)
        def observe_start(slot):
            inspected.append(('at-app-' + slot['revision'], self.paths.env.read_bytes()))
            return start_app(slot)
        self.instance.backup = observe_backup
        self.instance.start_app = observe_start
        with contextlib.redirect_stdout(io.StringIO()):
            self.instance.activate(self.state, self.new, environment_before=original, environment_after=replacement)
        self.assertEqual(inspected[0], ('at-backup', original))
        self.assertTrue(all(data == replacement.encode() for name, data in inspected if name.startswith('at-app-')))
        self.assertEqual(Path(self.old['generation'], 'server.env.snapshot').read_bytes(), original)
        self.assertEqual(self.paths.env.read_bytes(), replacement.encode())

    def test_failed_staged_environment_recovers_original_configuration_and_state(self):
        original = self.paths.env.read_bytes()
        state_before = copy.deepcopy(self.state)
        self.state.update(network='brasa-mesa-ia_managed', proxy_ip='172.30.99.253')
        replacement = manager.patch_env(original.decode(), {'FORWARDED_ALLOW_IPS': '127.0.0.1,::1,172.30.99.253'})
        self.instance.fail_revision = NEW
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(manager.Failure):
                self.instance.activate(self.state, self.new, state_before=state_before,
                                       environment_before=original, environment_after=replacement)
        self.assertEqual(self.paths.env.read_bytes(), original)
        self.assertEqual(self.state['current'], state_before['current'])
        self.assertNotIn('network', self.state)
        self.assertNotIn('proxy_ip', self.state)
        self.assertEqual(self.instance.read_state(), self.state)
        self.assertLess(self.event_index('restore'), self.event_index('proxy', OLD))

    def same_revision_update(self):
        release = self.base / 'release'
        (release / 'deploy').mkdir(parents=True, exist_ok=True)
        for name in manager.RUNTIME_FILES:
            (release / name).write_text('fixture runtime file\n')
        self.instance.fetch_release = lambda state, accept_history_change=None: (OLD, release)
        self.instance.build = mock.Mock(side_effect=AssertionError('Unchanged source must not be rebuilt.'))
        self.instance.audit_ports = lambda: self.instance.events.append(('audit',))

    def test_same_revision_with_unchanged_configuration_never_restarts_service(self):
        self.same_revision_update()
        before = self.instance.read_state()
        with contextlib.redirect_stdout(io.StringIO()):
            self.instance.update()
        self.instance.build.assert_not_called()
        self.assertEqual(self.instance.read_state(), before)
        self.assertFalse(any(event[0] in ('app', 'proxy', 'offline', 'guard', 'network', 'backup') for event in self.instance.events))
        self.assertEqual(self.instance.running, {'app', 'proxy'})

    def test_automatic_same_revision_does_not_apply_operator_edits_or_restart_service(self):
        self.instance.save_state({**self.state, 'signed_updates_opt_in': True})
        self.same_revision_update()
        applied = Path(self.old['generation'], 'server.env.snapshot').read_bytes()
        edited = applied + b'OPENAI_VOICE=alloy\n'
        manager.private_write(self.paths.env, edited)
        self.instance.update(automatic=True)
        self.instance.build.assert_not_called()
        self.assertEqual(Path(self.old['generation'], 'server.env.snapshot').read_bytes(), applied)
        self.assertEqual(self.paths.env.read_bytes(), edited)
        self.assertFalse(any(event[0] in ('app', 'proxy', 'offline', 'guard', 'network', 'backup') for event in self.instance.events))
        self.assertEqual(self.instance.running, {'app', 'proxy'})

    def test_manual_same_revision_configuration_change_uses_guarded_offline_transaction_without_build(self):
        self.same_revision_update()
        applied = Path(self.old['generation'], 'server.env.snapshot').read_bytes()
        edited = manager.patch_env(applied.decode(), {'OPENAI_API_KEY': 'EDITED_KEY_SENTINEL'}).encode()
        manager.private_write(self.paths.env, edited)
        with contextlib.redirect_stdout(io.StringIO()):
            self.instance.update()
        result = self.instance.read_state()
        self.instance.build.assert_not_called()
        self.assertEqual(result['current']['revision'], OLD)
        self.assertNotEqual(result['current']['generation'], self.old['generation'])
        self.assertEqual(result['current']['image'], self.old['image'])
        self.assertGreaterEqual(self.instance.guard_calls, 3)
        self.assertLess(self.event_index('offline'), self.event_index('backup'))
        self.assertLess(self.event_index('backup'), self.event_index('app'))
        self.assertIn('OPENAI_API_KEY=EDITED_KEY_SENTINEL', self.paths.env.read_text())
        self.assertEqual(Path(self.old['generation'], 'server.env.snapshot').read_bytes(), applied)
        saved_edits = list((self.paths.config / 'backups').glob('server-before-change-*.env'))
        self.assertEqual(len(saved_edits), 1)
        self.assertEqual(saved_edits[0].read_bytes(), edited)
        self.assertEqual(saved_edits[0].stat().st_mode & 0o777, 0o600)

    def test_manual_same_revision_configuration_change_is_blocked_while_busy(self):
        self.same_revision_update()
        edited = self.paths.env.read_bytes() + b'OPENAI_VOICE=alloy\n'
        manager.private_write(self.paths.env, edited)
        self.instance.fail_guard_number = 1
        with self.assertRaises(manager.Busy):
            self.instance.update()
        self.instance.build.assert_not_called()
        self.assertFalse(any(event[0] in ('app', 'proxy', 'offline', 'backup') for event in self.instance.events))
        self.assertEqual(self.paths.env.read_bytes(), edited)
        self.assertEqual(self.instance.running, {'app', 'proxy'})

    def test_failed_manual_same_revision_change_restores_actually_applied_environment(self):
        self.same_revision_update()
        applied = Path(self.old['generation'], 'server.env.snapshot').read_bytes()
        edited = manager.patch_env(applied.decode(), {'OPENAI_API_KEY': 'NOT_YET_APPLIED_KEY_SENTINEL'}).encode()
        manager.private_write(self.paths.env, edited)
        self.instance.fail_start_number = 1
        before_database = copy.deepcopy(self.instance.database)
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(manager.Failure):
                self.instance.update()
        self.instance.build.assert_not_called()
        self.assertEqual(self.paths.env.read_bytes(), applied)
        self.assertEqual(self.instance.read_state()['current']['generation'], self.old['generation'])
        self.assertEqual(self.instance.database, before_database)
        self.assertLess(self.event_index('restore'), self.event_index('proxy', OLD))
        saved_edits = list((self.paths.config / 'backups').glob('server-before-change-*.env'))
        self.assertEqual(len(saved_edits), 1)
        self.assertEqual(saved_edits[0].read_bytes(), edited)

    def test_invalid_operator_environment_edit_is_rejected_before_touching_running_services(self):
        self.same_revision_update()
        invalid = manager.patch_env(self.paths.env.read_text(), {'MESA_DEVELOPMENT': '1'}).encode()
        manager.private_write(self.paths.env, invalid)
        with self.assertRaises(manager.Failure):
            self.instance.update()
        self.instance.build.assert_not_called()
        self.assertFalse(any(event[0] in ('app', 'proxy', 'offline', 'guard', 'backup', 'network') for event in self.instance.events))
        self.assertEqual(self.paths.env.read_bytes(), invalid)
        self.assertEqual(self.instance.running, {'app', 'proxy'})


class NetworkManager(manager.Manager):
    """Model Docker allocation while exercising the real reservation algorithm."""
    PROBE_ID = 'c' * 64
    MANAGED_ID = 'd' * 64
    NAME = 'brasa-mesa-ia_managed'

    def __init__(self, paths):
        super().__init__(paths)
        self.prepare()
        manager.private_write(self.paths.env, 'PUBLIC_BASE_URL=' + TEST_URL + '\nOPENAI_API_KEY=NETWORK_SECRET_SENTINEL\nFORWARDED_ALLOW_IPS=127.0.0.1,::1\n')
        self.networks = {'brasa-mesa-ia_default': {'Name': 'brasa-mesa-ia_default', 'Id': 'e' * 64,
                                                   'Driver': 'bridge', 'Containers': {'old-app': {}},
                                                   'IPAM': {'Config': [{'Subnet': '172.29.80.0/24', 'Gateway': '172.29.80.1'}]}}}
        self.calls = []
        self.project_containers = []
        self.probe_changes = {}

    def containers(self):
        return self.project_containers

    @staticmethod
    def managed(**changes):
        return {'Name': NetworkManager.NAME, 'Id': NetworkManager.MANAGED_ID, 'Driver': 'bridge',
                'Labels': {'com.docker.compose.project': 'brasa-mesa-ia', 'com.brasa.ipam.explicit': 'true'},
                'Containers': {}, 'IPAM': {'Config': [{'Subnet': '172.30.99.0/24', 'Gateway': '172.30.99.1'}]},
                **changes}

    def docker(self, *args, **kwargs):
        self.calls.append(args)
        if args[:2] == ('network', 'inspect'):
            value = self.networks.get(args[2]) or next((item for item in self.networks.values() if item['Id'] == args[2]), None)
            return subprocess.CompletedProcess(args, 0 if value else 1, json.dumps([value]) if value else '', '')
        if args[:2] == ('network', 'create'):
            name = args[-1]
            if name == self.NAME:
                subnet = args[args.index('--subnet') + 1]
                gateway = args[args.index('--gateway') + 1]
                value = self.managed(IPAM={'Config': [{'Subnet': subnet, 'Gateway': gateway}]})
            else:
                value = {'Name': name, 'Id': self.PROBE_ID, 'Driver': 'bridge', 'Containers': {},
                         'Labels': {'com.docker.compose.project': 'brasa-mesa-ia', 'com.brasa.allocation-probe': 'true'},
                         'IPAM': {'Config': [{'Subnet': '172.30.99.0/24', 'Gateway': '172.30.99.1'}]},
                         **self.probe_changes}
            self.networks[name] = value
            return subprocess.CompletedProcess(args, 0, value['Id'] + '\n', '')
        if args[:2] == ('network', 'rm'):
            name = next(name for name, item in self.networks.items() if item['Id'] == args[2])
            del self.networks[name]
            return subprocess.CompletedProcess(args, 0, args[2] + '\n', '')
        raise AssertionError('Unexpected daemon operation: ' + repr(args))


class NetworkTests(PathsCase):
    def test_explicit_pool_comes_from_owned_empty_probe_and_only_that_probe_is_removed(self):
        instance = NetworkManager(self.paths)
        old_default = copy.deepcopy(instance.networks['brasa-mesa-ia_default'])
        original = self.paths.env.read_bytes()
        state = {}
        staged = instance.ensure_network(state)
        removals = [call[2] for call in instance.calls if call[:2] == ('network', 'rm')]
        self.assertEqual(removals, [instance.PROBE_ID])
        self.assertEqual(instance.networks['brasa-mesa-ia_default'], old_default)
        managed_create = next(call for call in instance.calls if call[:2] == ('network', 'create') and call[-1] == instance.NAME)
        self.assertEqual(managed_create[managed_create.index('--subnet') + 1], '172.30.99.0/24')
        self.assertEqual(managed_create[managed_create.index('--gateway') + 1], '172.30.99.1')
        self.assertEqual(state['network'], instance.NAME)
        trusted = manager.env_value(staged, 'FORWARDED_ALLOW_IPS')
        self.assertEqual(trusted, '127.0.0.1,::1,' + state['proxy_ip'])
        self.assertNotIn('*', trusted)
        self.assertNotIn('/', trusted)
        self.assertIn('OPENAI_API_KEY=NETWORK_SECRET_SENTINEL\n', staged)
        self.assertEqual(self.paths.env.read_bytes(), original)

    def test_existing_owned_network_reuses_reserved_address_without_allocating_or_removing_networks(self):
        instance = NetworkManager(self.paths)
        instance.networks[instance.NAME] = instance.managed()
        state = {'proxy_ip': '172.30.99.230'}
        instance.ensure_network(state)
        self.assertEqual(state['proxy_ip'], '172.30.99.230')
        self.assertFalse(any(call[:2] in (('network', 'create'), ('network', 'rm')) for call in instance.calls))

    def test_running_owned_proxy_keeps_its_existing_address(self):
        instance = NetworkManager(self.paths)
        instance.networks[instance.NAME] = instance.managed(Containers={'proxy-id': {'IPv4Address': '172.30.99.42/24'}})
        instance.project_containers = [{'Config': {'Labels': {'com.docker.compose.service': 'caddy_ip'}},
                                        'NetworkSettings': {'Networks': {instance.NAME: {'IPAddress': '172.30.99.42'}}}}]
        state = {}
        staged = instance.ensure_network(state)
        self.assertEqual(state['proxy_ip'], '172.30.99.42')
        self.assertEqual(manager.env_value(staged, 'FORWARDED_ALLOW_IPS'), '127.0.0.1,::1,172.30.99.42')

    def test_allocator_avoids_address_already_occupied_by_another_container(self):
        instance = NetworkManager(self.paths)
        instance.networks[instance.NAME] = instance.managed(Containers={'other': {'IPv4Address': '172.30.99.230/24'}})
        state = {'proxy_ip': '172.30.99.230'}
        instance.ensure_network(state)
        self.assertNotEqual(state['proxy_ip'], '172.30.99.230')
        self.assertNotEqual(state['proxy_ip'], '172.30.99.1')

    def test_foreign_or_implicit_existing_network_is_rejected_without_mutation(self):
        for changes in ({'Labels': {'com.docker.compose.project': 'other', 'com.brasa.ipam.explicit': 'true'}},
                        {'Labels': {'com.docker.compose.project': 'brasa-mesa-ia'}}, {'Driver': 'overlay'}):
            with self.subTest(changes=changes):
                instance = NetworkManager(self.paths)
                instance.networks[instance.NAME] = instance.managed(**changes)
                before = copy.deepcopy(instance.networks)
                with self.assertRaises(manager.Failure):
                    instance.ensure_network({})
                self.assertEqual(instance.networks, before)
                self.assertFalse(any(call[:2] in (('network', 'create'), ('network', 'rm')) for call in instance.calls))

    def test_occupied_or_unowned_probe_is_not_removed(self):
        for changes in ({'Containers': {'unexpected': {}}}, {'Labels': {'com.brasa.allocation-probe': 'false'}}):
            with self.subTest(changes=changes):
                instance = NetworkManager(self.paths)
                instance.probe_changes = changes
                old_default = copy.deepcopy(instance.networks['brasa-mesa-ia_default'])
                with self.assertRaises(manager.Failure):
                    instance.ensure_network({})
                self.assertFalse(any(call[:2] == ('network', 'rm') for call in instance.calls))
                self.assertEqual(instance.networks['brasa-mesa-ia_default'], old_default)

    def test_generated_runtime_pins_only_project_proxy_on_its_external_owned_network(self):
        instance = NetworkManager(self.paths)
        state = {'volume': 'brasa-mesa-ia_brasa_data'}
        staged = instance.ensure_network(state)
        source = self.base / 'release'
        (source / 'deploy').mkdir(parents=True)
        for name in manager.RUNTIME_FILES:
            (source / name).write_text('fixture runtime file\n')
        slot = instance.make_generation(source, 'brasa-mesa-ia:' + NEW, NEW, state, environment=staged)
        override = json.loads(Path(slot['generation'], 'compose.installer.json').read_text())
        self.assertEqual(override['networks']['default'], {'external': True, 'name': instance.NAME})
        self.assertEqual(override['services']['caddy_ip']['networks']['default']['ipv4_address'], state['proxy_ip'])
        self.assertEqual(override['volumes']['brasa_data']['name'], state['volume'])
        self.assertEqual(Path(slot['generation'], 'server.env.snapshot').read_text(), staged)


if __name__ == '__main__':
    unittest.main()
