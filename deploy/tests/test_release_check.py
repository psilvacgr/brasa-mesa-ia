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
