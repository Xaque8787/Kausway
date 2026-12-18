"""Generate the stable Jellyfin catalog from verified Suite downloads only."""
import base64
from datetime import datetime
import hashlib
import json
import re

from layout import LAYOUT_VERSION
from packages import PLUGIN_GUID, PLUGIN_NAME, digest, verify_plugin
from remote import observed_write, wait_visible
from versions import plugin_distributable, plugin_version

PATH = 'jellyfin/manifest.json'
PUBLIC_URL = 'https://xaque8787.github.io/Kausway/' + PATH
PACKAGE_FIELDS = ('guid', 'name', 'description', 'overview', 'owner', 'category')


def package(meta, archive, url, timestamp):
    """One package with one version. MD5 is required by Jellyfin after Suite SHA-256 verification."""
    if datetime.fromisoformat(timestamp).tzinfo is None:
        raise ValueError('Missing publication timezone')
    item = {key: meta[key] for key in ('version', 'targetAbi', 'changelog')}
    item.update(timestamp=timestamp, sourceUrl=url,
                checksum=hashlib.md5(archive.read_bytes(), usedforsecurity=False).hexdigest())
    return {**{key: meta[key] for key in PACKAGE_FIELDS}, 'versions': [item]}


def version_key(item):
    return tuple(map(int, item['version'].split('.')))


def catalog(packages, previous=None):
    """Rebuild in numeric order, preserving every published version even on older retries."""
    versions = {}
    for plugin in packages:
        item, = plugin['versions']
        if plugin['guid'] != PLUGIN_GUID or plugin['name'] != PLUGIN_NAME or item['version'] in versions:
            raise ValueError('Conflicting Jellyfin package identity or version')
        versions[item['version']] = plugin
    if previous is not None:
        old, = previous
        if old['guid'] != PLUGIN_GUID or old['name'] != PLUGIN_NAME or not old['versions']:
            raise ValueError('Unexpected existing Jellyfin catalog')
        if len({item['version'] for item in old['versions']}) != len(old['versions']):
            raise ValueError('Duplicate versions in existing Jellyfin catalog')
        for item in old['versions']:
            if versions.get(item['version'], {}).get('versions') != [item]:
                raise ValueError('A previously indexed Jellyfin release disappeared or changed')
    if not versions:
        raise ValueError('Refusing to deploy an empty catalog')
    ordered = sorted((p['versions'][0] for p in versions.values()), key=version_key, reverse=True)
    return [{**versions[ordered[0]['version']], 'versions': ordered}]


def historical_download(publisher, release, directory, name):
    """Fetch just the manifest and plugin assets for an earlier published Suite."""
    assets = publisher.release_assets(release)
    by_name = {a['name']: a for a in assets}
    if len(by_name) != len(assets):
        raise ValueError('Duplicate published asset')
    directory.mkdir(exist_ok=True)

    def download(filename):
        asset = by_name.get(filename)
        if not asset or asset['state'] != 'uploaded':
            raise ValueError(f'Incomplete published Suite: {filename}')
        publisher.api.download(publisher.prefix + f'/releases/assets/{asset["id"]}', directory / filename)

    download('RELEASE-MANIFEST.json')
    info = json.loads((directory / 'RELEASE-MANIFEST.json').read_text())
    if info.get('layout_version', 1) in (1, 2):
        return None  # Nested ZIPs were never repository packages.
    publisher.checked_tag(release['tag_name'], info['commit'])
    publisher.check_clean(info)
    download(name)
    download(name + '.sha256')
    return info


def published_packages(publisher, plan):
    """Fully verify the dispatched Suite, then reconcile the stable release history."""
    suite = plan['tracks'].get('suite')
    tag = 'suite-v' + plan['versions']['suite']['version']
    if not suite or suite['tag'] != tag or not plugin_distributable(plan['versions']):
        raise ValueError('A selected stable Suite is required')
    current = publisher.release(tag)
    if not current or current['tag_name'] != tag or current['draft'] or current['prerelease']:
        raise ValueError('Suite is not publicly released')
    directory, info = publisher.download_release(current, 'suite', plan['versions'], plan['commit'])
    if suite['manifest_sha256'] and digest(directory / 'RELEASE-MANIFEST.json') != suite['manifest_sha256']:
        raise ValueError('Published Suite differs from the validated candidate')
    history = publisher.api.pages(publisher.prefix + '/releases')
    for release in [current, *(r for r in history if r['tag_name'] != tag)]:
        match = re.fullmatch(r'suite-v([0-9]+\.[0-9]+\.[0-9]+)', release['tag_name'])
        if release['draft'] or release['prerelease'] or not match:
            continue
        version = match[1]
        versions = {'suite': {'version': version}}
        name = f'JellyfinKausway_{plugin_version(versions)}.zip'
        if release is not current:
            directory = publisher.work / version
            info = historical_download(publisher, release, directory, name)
            if info is None:
                continue
        path = directory / name
        checksum = digest(path)
        if (info['format_version'] != 1 or info['layout_version'] != LAYOUT_VERSION or info['track'] != 'suite'
                or info['state'] != 'candidate' or info['version'] != version or info['prerelease'] is not False
                or info['assets'][name] != {'sha256': checksum, 'size': path.stat().st_size}
                or (directory / (name + '.sha256')).read_text() != f'{checksum}  {name}\n'):
            raise ValueError('Invalid published plugin identity or checksum')
        source, = [s for s in info['sources'] if s.get('kind') == 'jellyfin-plugin']
        ci = source['ci']
        if (ci['repository'] != publisher.api.repository or ci['ref'] != 'refs/heads/main'
                or ci['event'] not in ('push', 'workflow_dispatch')
                or ci['commit'] != info['commit'] or source['source_dirty'] is not False):
            raise ValueError('Plugin was not built from clean main sources')
        url = f'https://github.com/{publisher.api.repository}/releases/download/suite-v{version}/{name}'
        yield package(verify_plugin(path, versions), path, url, release['published_at'])


def publish(publisher, plan, site):
    """Create an orphan Pages branch once, then advance it by fast-forward only."""
    publisher.validate_plan(plan)
    api, prefix = publisher.api, publisher.prefix

    def head():
        ref = api.call(prefix + '/git/ref/heads/gh-pages', missing=True)
        return ref['object']['sha'] if ref else None

    parent = head()
    old = None
    if parent:
        tree = api.call(prefix + '/git/trees/' + parent + '?recursive=1')
        files = [entry for entry in tree['tree'] if entry['type'] != 'tree']
        if tree['truncated'] or len(files) != 1 or files[0]['path'] != PATH or files[0]['mode'] != '100644':
            raise ValueError('Unexpected gh-pages contents. Refusing to replace unrelated files.')
        blob = api.call(prefix + '/git/blobs/' + files[0]['sha'])
        old = base64.b64decode(blob['content']).decode('utf-8')
    manifest = catalog(published_packages(publisher, plan), json.loads(old) if old is not None else None)
    body = json.dumps(manifest, indent=2, ensure_ascii=False) + '\n'
    publisher.validate_plan(plan)
    if head() != parent:
        raise ValueError('gh-pages advanced during generation')
    if body != old:
        tree = api.call(prefix + '/git/trees', 'POST', {'tree': [
            {'path': PATH, 'mode': '100644', 'type': 'blob', 'content': body}]})
        commit = api.call(prefix + '/git/commits', 'POST', {
            'message': 'Refresh stable Jellyfin repository for ' + plan['tracks']['suite']['tag'],
            'tree': tree['sha'], 'parents': [parent] if parent else []})
        sha = commit['sha']

        def advance():
            if parent:
                return api.call(prefix + '/git/refs/heads/gh-pages', 'PATCH', {'sha': sha, 'force': False})
            return api.call(prefix + '/git/refs', 'POST', {'ref': 'refs/heads/gh-pages', 'sha': sha})

        observed_write(advance, lambda: head() == sha, 'Jellyfin repository update')
        wait_visible(lambda: head() == sha, 'Published Jellyfin branch')
    # Always stage the site, including when a prior deployment failed after the branch update.
    destination = site / PATH
    destination.parent.mkdir(parents=True)
    destination.write_text(body, encoding='utf-8')
    return hashlib.sha256(body.encode()).hexdigest()
