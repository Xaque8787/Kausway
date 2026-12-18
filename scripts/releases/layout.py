"""Expected release contents, independent of publication and GitHub APIs."""
from versions import parse_version

LEGACY_TARGETS = ('x86_64-unknown-linux-musl', 'aarch64-unknown-linux-musl',
                  'aarch64-linux-android', 'armv7-linux-androideabi')
DESKTOP_TARGETS = ('aarch64-apple-darwin', 'x86_64-apple-darwin', 'x86_64-pc-windows-msvc')
TARGETS = LEGACY_TARGETS + DESKTOP_TARGETS
LAYOUT_VERSION = 3
SUITE = ['kausway', 'kausway-host', 'kausway-admin']
CLIENT = ['kausway-test-client']


def groups(target):
    if target not in (*TARGETS, 'x86_64-unknown-linux-gnu'):
        raise ValueError('Unsupported binary target')
    if target in DESKTOP_TARGETS:
        return [('suite', 'host', ['kausway-host.exe' if 'windows' in target else 'kausway-host'])]
    if 'android' in target:
        return [('suite', 'host', ['kausway-host']), ('client', 'test-client', CLIENT)]
    return [('suite', 'suite', SUITE), ('suite', 'manager', ['kausway']),
            ('suite', 'host', ['kausway-host']), ('suite', 'admin', ['kausway-admin']),
            ('client', 'test-client', CLIENT)]


def archive_suffix(target):
    return '.zip' if 'windows' in target else '.tar.gz'


def archive_root(name):
    for suffix in ('.tar.gz', '.zip'):
        if name.endswith(suffix):
            return name.removesuffix(suffix)
    raise ValueError('Unsupported distribution archive')


def archive_name(component, version, target):
    return f'kausway-{component}-{version}-{target}{archive_suffix(target)}'


def assets(track, release, layout_version=LAYOUT_VERSION):
    if type(layout_version) is not int or layout_version not in (1, 2, LAYOUT_VERSION):
        raise ValueError('Unsupported release layout version')
    version = release[track]['version']
    parse_version(version)
    if track == 'container':
        return [f'kausway-container-{version}.json']
    targets = LEGACY_TARGETS if layout_version == 1 else TARGETS
    result = [archive_name(component, version, target) for target in targets
              for owner, component, _ in groups(target) if owner == track]
    if track == 'suite' and parse_version(version).prerelease is None:
        from versions import plugin_version
        result.append(f'JellyfinKausway_{plugin_version(release)}.zip')
    if track == 'client':
        from android_apk import apk_name
        from apple_sdk import archive_name as apple_archive_name
        base = f'kausway-client-android-{version}'
        result += [base + extension for extension in ['.aar', '.pom', '-sources.jar', '-notices.tar.gz', '-README.md']]
        result += [apk_name(release), f'kausway-companion-{version}-README.md']
        result.append(apple_archive_name(version))
    return sorted(result)
