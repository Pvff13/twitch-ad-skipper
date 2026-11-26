#!/usr/bin/env python3
"""Builds the release packages into dist/ (for whoever publishes a new version):

  twitch-ad-skipper-X.zip          Chrome: the whole folder, VLC helper included (Load unpacked)
  twitch-ad-skipper-X-firefox.xpi  Firefox: the extension only. Mozilla has to sign it before
                                   normal Firefox installs it for good (see README).
  firefox/                         the Firefox version unpacked, for about:debugging
                                   ("Load Temporary Add-on", gone when Firefox restarts)

Only files tracked by git go in, so this PC's settings, logs and helper paths never do.

After the release with the SIGNED .xpi is published on GitHub:
  py build.py --add-update <signed .xpi>
adds that version to updates.json, which Firefox reads (update_url) to update the add-on by itself.
Commit and push updates.json after the release, so the download link already works.
"""
import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DIST = HERE / 'dist'
FIREFOX_ID = 'twitch-ad-skipper@pvff13.github.io'     # native/install.py allows this ID too
FIREFOX_MIN = '140.0'                                  # data_collection_permissions (page-world scripts need 128)
REPO = 'https://github.com/Pvff13/twitch-ad-skipper'
UPDATES = HERE / 'updates.json'
UPDATE_URL = 'https://raw.githubusercontent.com/Pvff13/twitch-ad-skipper/main/updates.json'
# not part of the extension itself
NOT_IN_EXTENSION = ('native/', 'install-vlc-helper.bat', 'build.py', '.gitignore', 'README.md', 'updates.json')


def tracked_files():
    out = subprocess.run(['git', 'ls-files', '-z'], cwd=HERE, capture_output=True, check=True).stdout
    files = sorted(f for f in out.decode('utf-8').split('\0') if f)
    missing = [f for f in files if not (HERE / f).is_file()]
    if missing:
        sys.exit(f'Tracked but missing (commit or restore them first): {missing}')
    return files


def firefox_manifest(m):
    """Chrome's manifest, changed where Firefox differs."""
    m = json.loads(json.dumps(m))
    m['background'] = {'scripts': [m['background']['service_worker']]}   # Firefox has no service worker here
    m['browser_specific_settings'] = {'gecko': {
        'id': FIREFOX_ID,
        'strict_min_version': FIREFOX_MIN,
        'update_url': UPDATE_URL,                      # Firefox checks this about once a day
        'data_collection_permissions': {'required': ['none']},
    }}
    return m


def write_zip(path, entries):
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            z.writestr(name, data)


def build():
    files = tracked_files()
    manifest = json.loads((HERE / 'manifest.json').read_text(encoding='utf-8'))
    version = manifest['version']
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir()

    chrome_zip = DIST / f'twitch-ad-skipper-{version}.zip'
    write_zip(chrome_zip, [(f'twitch-ad-skipper/{f}', (HERE / f).read_bytes()) for f in files])

    ext_files = [f for f in files if f != 'manifest.json' and not f.startswith(NOT_IN_EXTENSION)]
    ff_manifest = json.dumps(firefox_manifest(manifest), indent=2, ensure_ascii=False).encode('utf-8')
    xpi = DIST / f'twitch-ad-skipper-{version}-firefox.xpi'
    write_zip(xpi, [('manifest.json', ff_manifest)] + [(f, (HERE / f).read_bytes()) for f in ext_files])

    unpacked = DIST / 'firefox'
    for f in ext_files:
        (unpacked / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HERE / f, unpacked / f)
    (unpacked / 'manifest.json').write_bytes(ff_manifest)

    for p in (chrome_zip, xpi):
        print(f'{p.relative_to(HERE)}  ({p.stat().st_size // 1024} KB)')
    print(f'{unpacked.relative_to(HERE)}{"/"}  (unpacked Firefox version)')


def add_update(signed):
    """Adds the signed .xpi's version to updates.json (newest first)."""
    data = Path(signed).read_bytes()
    with zipfile.ZipFile(signed) as z:
        names = z.namelist()
        m = json.loads(z.read('manifest.json'))
    if 'META-INF/mozilla.rsa' not in names:
        sys.exit(f'{signed} is not signed by Mozilla')
    gecko = m['browser_specific_settings']['gecko']
    if gecko.get('id') != FIREFOX_ID:
        sys.exit(f'wrong add-on ID: {gecko.get("id")}')
    version = m['version']
    entry = {
        'version': version,
        'update_link': f'{REPO}/releases/download/v{version}/twitch-ad-skipper-{version}-firefox.xpi',
        'update_hash': 'sha256:' + hashlib.sha256(data).hexdigest(),
        'applications': {'gecko': {'strict_min_version': gecko.get('strict_min_version', FIREFOX_MIN)}},
    }
    doc = json.loads(UPDATES.read_text(encoding='utf-8')) if UPDATES.exists() else {}
    updates = doc.setdefault('addons', {}).setdefault(FIREFOX_ID, {}).setdefault('updates', [])
    updates[:] = [u for u in updates if u.get('version') != version]
    updates.insert(0, entry)
    UPDATES.write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8', newline='\n')
    print(f'updates.json: {version} -> {entry["update_link"]}\n  {entry["update_hash"]}')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--add-update':
        add_update(sys.argv[2])
    else:
        build()
