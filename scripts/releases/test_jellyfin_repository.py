"""Exercise catalog publication against in-memory GitHub and actual Suite archive fixtures."""
import base64
import copy
import hashlib
import json
import unittest
import zipfile
from unittest.mock import patch

import jellyfin_repository as repository
import test_publisher
from packages import digest, verify_plugin


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        case = test_publisher.PublisherTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.case = case
        self.plan = case.plan()
        self.api = case.api
        self.publisher = case.publisher
        self.tag = self.plan['tracks']['suite']['tag']
        self.sha = self.branch = None
        self.writes = 0
        self.original = self.api.call
        self.api.call = self.call
        self.publisher.publish_directory(self.plan, 'suite', case.directory)
        self.release = self.api.releases[self.tag]
        self.release['published_at'] = '2026-11-10T10:00:00Z'

    def call(self, path, method='GET', payload=None, missing=False):
        route = path.removeprefix(self.api.prefix)
        if route == '/git/ref/heads/gh-pages':
            return {'object': {'sha': self.sha}} if self.sha else None
        if route == f'/git/trees/{self.sha}?recursive=1':
            return {'truncated': False, 'tree': [{'type': 'blob', 'mode': '100644',
                                                  'path': repository.PATH, 'sha': 'blob'}]}
        if route == '/git/blobs/blob':
            return {'content': base64.b64encode(self.branch.encode()).decode()}
        if route == '/git/trees':
            self.pending, = payload['tree']
            self.assertEqual(self.pending['path'], repository.PATH)
            return {'sha': 'tree'}
        if route == '/git/commits':
            self.assertEqual(payload['parents'], [self.sha] if self.sha else [])
            return {'sha': hashlib.sha256(self.pending['content'].encode()).hexdigest()}
        if (route == '/git/refs' and payload['ref'] == 'refs/heads/gh-pages'
                or route == '/git/refs/heads/gh-pages'):
            self.assertEqual(method, 'PATCH' if self.sha else 'POST')
            if self.sha:
                self.assertIs(payload['force'], False)
            self.branch, self.sha = self.pending['content'], payload['sha']
            self.writes += 1
            return {}
        return self.original(path, method, payload, missing)

    def publish(self, name='site'):
        return repository.publish(self.publisher, self.plan, self.case.root / name)

    def test_orphan_bootstrap_and_unchanged_deployment_retry(self):
        uploads = self.api.uploads.copy()
        checksum = self.publish()
        plugin, = json.loads(self.branch)
        version, = plugin['versions']
        archive = next(self.case.directory.glob('Jellyfin*.zip'))
        self.assertEqual(version['sourceUrl'], f'https://github.com/owner/project/releases/download/{self.tag}/{archive.name}')
        self.assertEqual(version['checksum'], hashlib.md5(archive.read_bytes(), usedforsecurity=False).hexdigest())
        self.assertEqual(version['timestamp'], self.release['published_at'])
        self.assertEqual(version['version'], '0.5.0.0')
        self.assertEqual(self.publish('retry'), checksum)
        self.assertEqual((self.case.root / 'retry' / repository.PATH).read_text(), self.branch)
        self.assertEqual(self.writes, 1)
        self.assertEqual(self.api.uploads, uploads)

    def test_retry_of_older_suite_reconciles_newer_published_zip_and_validates_provenance(self):
        self.publish()
        tag = 'suite-v0.10.0'
        release = dict(self.release, tag_name=tag, id=99, assets=[])
        self.api.releases[tag] = release
        self.api.tags[tag] = self.plan['commit']
        path = self.case.root / 'JellyfinKausway_0.10.0.0.zip'
        with zipfile.ZipFile(next(self.case.directory.glob('Jellyfin*.zip'))) as original, zipfile.ZipFile(path, 'w') as archive:
            for name in original.namelist():
                data = original.read(name)
                if name == 'meta.json':
                    data = json.dumps(dict(json.loads(data), version='0.10.0.0', targetAbi='13.0.0.0'))
                archive.writestr(name, data)
        sidecar = path.with_suffix('.zip.sha256')
        sidecar.write_text(f'{digest(path)}  {path.name}\n')
        manifest = self.case.root / 'RELEASE-MANIFEST.json'
        info = json.loads((self.case.directory / manifest.name).read_text())
        info.update(version='0.10.0', assets={path.name: {'sha256': digest(path), 'size': path.stat().st_size}})
        manifest.write_text(json.dumps(info))
        for asset in (path, sidecar, manifest):
            self.api.upload(release, asset)
        self.publish('older-retry')
        self.assertEqual(self.writes, 2)
        self.assertEqual([v['version'] for v in json.loads(self.branch)[0]['versions']], ['0.10.0.0', '0.5.0.0'])
        source, = [s for s in info['sources'] if s.get('kind') == 'jellyfin-plugin']
        source['ci']['ref'] = 'refs/heads/work'
        identifier = release['assets'][-1]['id']
        self.api.payloads[self.api.prefix + f'/releases/assets/{identifier}'] = json.dumps(info).encode()
        with self.assertRaisesRegex(ValueError, 'clean main'):
            self.publish('wrong-source')
        self.assertEqual(self.writes, 2)

    def test_conflicts_missing_history_and_numeric_order(self):
        first, = repository.published_packages(self.publisher, self.plan)
        newer = copy.deepcopy(first)
        newer['versions'][0].update(version='0.10.0.0', targetAbi='13.0.0.0')
        newer['description'] = 'New description'
        later = repository.catalog([newer])
        result = repository.catalog([newer, first], later)
        self.assertEqual(result[0]['description'], newer['description'])
        self.assertEqual([v['version'] for v in result[0]['versions']], ['0.10.0.0', '0.5.0.0'])
        self.assertEqual(repository.catalog([first, newer], result), result)
        with self.assertRaises(ValueError):
            repository.catalog([first], result)
        with self.assertRaises(ValueError):
            repository.catalog([first, first])
        self.publish()
        self.branch = self.branch.replace('0.5.0.0', '0.5.0.1')
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.publish('retry')
        self.assertEqual(self.writes, 1)

    def test_failed_validation_drafts_prereleases_and_bad_assets_cannot_publish(self):
        for field in ['draft', 'prerelease']:
            with patch.dict(self.release, {field: True}), self.assertRaises(ValueError):
                self.publish()
        with patch.dict(self.api.runs[0], {'conclusion': 'failure'}), self.assertRaises(ValueError):
            self.publish()
        with patch.dict(self.plan['tracks']['suite'], {'manifest_sha256': '0' * 64}), self.assertRaises(ValueError):
            self.publish()
        asset = next(a for a in self.release['assets'] if a['name'].startswith('Jellyfin') and a['name'].endswith('.zip'))
        self.api.payloads[self.api.prefix + '/releases/assets/' + str(asset['id'])] = b'corrupt'
        with self.assertRaisesRegex(ValueError, 'checksum'):
            self.publish()
        self.assertEqual(self.writes, 0)

    def test_flat_distribution_is_not_a_legacy_zip(self):
        archive = next(self.case.directory.glob('Jellyfin*.zip'))
        for layout in (1, 2):
            with self.assertRaisesRegex(ValueError, 'package contents'):
                verify_plugin(archive, self.case.versions, layout)
