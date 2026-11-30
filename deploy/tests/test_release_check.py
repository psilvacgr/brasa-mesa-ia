"""Release inputs must work without the developer's dependency directories."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('release_check', ROOT / 'scripts/check-release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def lock_at(tmp_path, monkeypatch, packages):
    monkeypatch.setattr(release, 'ROOT', tmp_path)
    (tmp_path / 'package-lock.json').write_text(json.dumps({'lockfileVersion': 3, 'packages': packages}))


def test_rejects_link_to_another_checkout(tmp_path, monkeypatch):
    lock_at(tmp_path, monkeypatch, {'': {}, 'node_modules/react': {'link': True, 'resolved': '../../other-checkout/react'}, '../../other-checkout/react': {'version': '19.2.6'}})
    assert any('dependência local' in error for error in release.inspect([]))


def test_rejects_file_and_absolute_dependency_sources(tmp_path, monkeypatch):
    for resolved in ['file:../react', '/home/developer/react', '../react']:
        lock_at(tmp_path, monkeypatch, {'': {}, 'node_modules/react': {'version': '19.2.6', 'resolved': resolved}})
        assert release.inspect([]), resolved


def test_allows_registry_dependencies(tmp_path, monkeypatch):
    lock_at(tmp_path, monkeypatch, {'': {}, 'node_modules/react': {'version': '19.2.6', 'resolved': 'https://registry.npmjs.org/react/-/react-19.2.6.tgz', 'integrity': 'sha512-test-fixture'}})
    assert release.inspect([]) == []


pack_spec = importlib.util.spec_from_file_location('package_release', ROOT / 'scripts/package-release.py')
pack = importlib.util.module_from_spec(pack_spec)
pack_spec.loader.exec_module(pack)


def sample_release(tmp_path, monkeypatch):
    import shutil
    from deploy.package_client import CLIENT_FILES

    monkeypatch.setattr(pack.check, 'ROOT', tmp_path)
    for directory in ('scripts', 'server', 'raspberry', 'dist/assets', 'dist/.vite'):
        (tmp_path / directory).mkdir(parents=True)
    (tmp_path / 'server/example.py').write_text('public = True')
    (tmp_path / 'scripts/release-files.txt').write_text('scripts/release-files.txt\nserver/example.py\n')
    for name in CLIENT_FILES:
        (tmp_path / 'raspberry' / name).write_text('public')
    (tmp_path / 'raspberry/config.example.json').write_text('{"server_url":"https://example.com"}')
    (tmp_path / 'dist/LICENSE.txt').write_bytes((ROOT / 'LICENSE').read_bytes())
    (tmp_path / 'dist/TAILWIND-LICENSE.txt').write_text('Example stylesheet license')
    (tmp_path / 'dist/THIRD-PARTY-NOTICES.md').write_text('Example dependency license')
    (tmp_path / 'dist/index.html').write_text('<script src="/assets/ui.js"></script>')
    (tmp_path / 'dist/assets/ui.js').write_text('console.log("public")')
    (tmp_path / 'dist/.vite/manifest.json').write_text(json.dumps({'index.html': {'file': 'assets/ui.js'}}))
    shutil.copytree(tmp_path / 'dist', tmp_path / 'raspberry/web')


def test_both_archives_use_manifests_and_ignore_residual_files(tmp_path, monkeypatch):
    import zipfile

    sample_release(tmp_path, monkeypatch)
    for name in ('server/residue.py', 'dist/assets/unused.js', 'raspberry/web/assets/unused.js',
                 'raspberry/web/notes.txt', 'dist/notes.txt'):
        (tmp_path / name).write_text('private local file')
    (tmp_path / 'server/unused.txt').symlink_to(tmp_path / 'dist/notes.txt')
    pack.build_release()
    archives = sorted((tmp_path / 'outputs').glob('*.zip'))
    assert len(archives) == 2
    for path in archives:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            assert any(name.endswith('/assets/ui.js') for name in names)
            assert all('unused' not in name and 'notes.txt' not in name and 'residue' not in name for name in names)


def test_server_source_link_or_compiled_directory_link_cannot_publish(tmp_path, monkeypatch):
    import pytest

    sample_release(tmp_path, monkeypatch)
    source = tmp_path / 'server/example.py'
    external = tmp_path / 'unrelated.txt'
    external.write_text('private file')
    source.unlink()
    source.symlink_to(external)
    with pytest.raises(ValueError, match='simbólico'):
        pack.build_release()
    source.unlink()
    source.write_text('public')
    assets = tmp_path / 'dist/assets'
    assets.rename(tmp_path / 'elsewhere')
    assets.symlink_to(tmp_path / 'elsewhere', target_is_directory=True)
    with pytest.raises(ValueError, match='simbólico'):
        pack.build_release()
    assert not (tmp_path / 'outputs').exists()


def test_secret_in_expected_css_or_source_blocks_both_archives(tmp_path, monkeypatch):
    import pytest

    sample_release(tmp_path, monkeypatch)
    pack.build_release()
    archives = list((tmp_path / 'outputs').glob('*.zip'))
    original = {p: p.read_bytes() for p in archives}
    sample = 'github_pat_' + 'a' * 44
    for directory in ('dist', 'raspberry/web'):
        web = tmp_path / directory
        (web / 'assets/ui.css').write_text(sample)
        (web / '.vite/manifest.json').write_text(json.dumps({
            'index.html': {'file': 'assets/ui.js', 'css': ['assets/ui.css']}}))
    with pytest.raises(ValueError, match='credencial') as error:
        pack.build_release()
    assert sample not in str(error.value)
    for directory in ('dist', 'raspberry/web'):
        (tmp_path / directory / 'assets/ui.css').write_text('body {}')
    (tmp_path / 'server/example.py').write_text(sample)
    with pytest.raises(ValueError, match='credencial'):
        pack.build_release()
    assert all(p.read_bytes() == value for p, value in original.items())


def test_docker_context_only_sends_reviewed_build_files():
    # An exact allowlist applies to arbitrary local files, even ones Git does not know.
    rules = [line for line in (ROOT / '.dockerignore').read_text().splitlines()
             if line and not line.startswith('#')]
    assert rules[0] == '**'
    expected = {'Dockerfile', '.dockerignore'}
    sources = set((ROOT / 'scripts/release-files.txt').read_text().splitlines())
    for line in (ROOT / 'Dockerfile').read_text().splitlines():
        if not line.startswith('COPY ') or line.startswith('COPY --from='):
            continue
        for item in line.split()[1:-1]:
            if (ROOT / item).is_dir():
                assert item in {'app', 'lib', 'public', 'web'}
                expected.update(name for name in sources if name.startswith(item + '/'))
            else:
                expected.add(item)
    assert sorted(rules[1:]) == sorted('!' + name for name in expected)
    assert expected <= sources
    for name in expected:
        assert not any(char in name for char in '*?[]!')
        assert (ROOT / name).resolve() == ROOT / name and (ROOT / name).is_file()
