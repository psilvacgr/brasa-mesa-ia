"""Verify actual Git/SSH signatures and opt-in behavior using local, disposable fixtures."""
import contextlib
import io
from pathlib import Path
import subprocess
from unittest import mock

from test_manager import manager, PathsCase


class SignedReleaseTests(PathsCase):
    def setUp(self):
        super().setUp()
        self.repository = self.base / 'publisher'
        self.repository.mkdir()
        self.key = self.base / 'signing-key'
        self.exec('ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', self.key)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test Publisher')
        self.git('config', 'user.email', 'release@example.invalid')
        self.git('config', 'gpg.format', 'ssh')
        self.git('config', 'user.signingkey', str(self.key))
        for name in (*manager.RUNTIME_FILES, 'Dockerfile', 'deploy/init_data.py'):
            target = self.repository / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('fixture\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'fixture')
        self.revision = self.git('rev-parse', 'HEAD').stdout.strip()
        self.instance = manager.Manager(self.paths, self.fixture_transport)
        self.instance.prepare()
        self.trust_key(self.key)

    def exec(self, *args):
        return subprocess.run(args, check=True, capture_output=True, text=True)

    def git(self, *args):
        return self.exec('git', '-C', self.repository, *args)

    def fixture_transport(self, args, **kwargs):
        # The production path must select HTTPS. Substitute a local repository
        # for these two reads so the real signature and checkout code runs offline.
        if args[0] == 'git' and ('fetch' in args or 'ls-remote' in args):
            args = list(args)
            args[args.index('origin')] = str(self.repository)
            args[args.index('protocol.allow=never')] = 'protocol.file.allow=always'
        return manager.Runner()(args, **kwargs)

    def trust_key(self, key):
        manager.private_write(self.paths.signers, 'brasa-release ' + key.with_suffix('.pub').read_text())

    def tag(self, version='1.0.0', flag='-s'):
        name = 'brasa-mesa-ia-v' + version
        self.git('tag', flag, name, '-m', 'fixture release')
        return name

    def test_accepts_highest_signed_release_over_https_and_migrates_legacy_origin(self):
        self.tag('1.9.0')
        self.git('commit', '--allow-empty', '-qm', 'next')
        self.tag('1.10.0')
        current = self.git('rev-parse', 'HEAD').stdout.strip()
        self.instance.run(['git', 'init', '--bare', self.paths.mirror])
        self.instance.git('remote', 'add', 'origin', manager.LEGACY_REPOSITORY)
        revision, path = self.instance.fetch_release({'trusted_revision': self.revision})
        self.assertEqual((revision, path.name), (current, current))
        self.assertEqual(self.instance.git('remote', 'get-url', 'origin').stdout.strip(), manager.REPOSITORY)
        self.assertTrue(manager.REPOSITORY.startswith('https://'))
        self.assertFalse((self.paths.config / 'github_deploy_key').exists())

    def test_unsigned_tag_unknown_key_and_relabelled_tag_never_reach_checkout(self):
        name = self.tag(flag='-a')
        with self.assertRaisesRegex(manager.Failure, 'assinatura'):
            self.instance.fetch_release({})
        self.git('tag', '-d', name)
        self.tag()
        other = self.base / 'other-key'
        self.exec('ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', other)
        self.trust_key(other)
        with self.assertRaisesRegex(manager.Failure, 'assinatura'):
            self.instance.fetch_release({})
        self.trust_key(self.key)
        self.git('update-ref', 'refs/tags/brasa-mesa-ia-v2.0.0', name)
        with self.assertRaisesRegex(manager.Failure, 'identifica'):
            self.instance.fetch_release({})
        self.assertEqual(list((self.paths.root / 'releases').iterdir()), [])

    def test_missing_key_and_missing_release_stop_without_application_changes(self):
        self.paths.signers.unlink()
        with self.assertRaisesRegex(manager.Failure, 'Provisione'):
            self.instance.fetch_release({})
        self.assertFalse(self.paths.mirror.exists())
        self.trust_key(self.key)
        with self.assertRaisesRegex(manager.Failure, 'Nenhuma versão'):
            self.instance.fetch_release({})
        self.assertFalse(self.paths.state.exists())
        self.assertFalse(self.paths.env.exists())

    def test_divergent_history_requires_exact_manual_approval_and_valid_signature(self):
        self.tag()
        state = {'trusted_revision': 'c' * 40}
        with self.assertRaisesRegex(manager.Failure, 'histórico'):
            self.instance.fetch_release(state)
        with self.assertRaisesRegex(manager.Failure, 'SHA aprovado'):
            self.instance.fetch_release(state, 'd' * 40)
        revision, _ = self.instance.fetch_release(state, self.revision)
        self.assertEqual(revision, self.revision)

    def test_old_timer_cannot_fetch_without_explicit_opt_in(self):
        with mock.patch.object(self.instance, 'fetch_release', side_effect=AssertionError('Unexpected access')):
            self.instance.update(automatic=True)
        state = self.instance.read_state()
        state['current'] = {'revision': self.revision, 'image': 'brasa-mesa-ia:' + self.revision,
                            'generation': str(self.paths.root / 'generations' / 'fixture')}
        self.instance.save_state(state)
        with mock.patch.object(self.instance, 'run') as run, contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.object(manager.sys.stdin, 'isatty', return_value=False):
                with self.assertRaisesRegex(manager.Failure, 'HH:MM'):
                    self.instance.auto_update(True)
            with self.assertRaisesRegex(manager.Failure, 'HH:MM'):
                self.instance.auto_update(True, '29:67')
            self.instance.auto_update(True, '02:45')
            unit = self.paths.units / (manager.TIMER + '.d') / '30-restaurant-window.conf'
            self.assertIn('OnCalendar=*-*-* 02:45:00', unit.read_text())
            self.assertTrue(self.instance.read_state()['signed_updates_opt_in'])
            self.instance.auto_update(False)
            self.assertFalse(self.instance.read_state()['signed_updates_opt_in'])
            self.assertEqual(run.call_count, 4)
