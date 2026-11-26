#!/usr/bin/env python3
"""Builds the release packages into dist/ (for whoever publishes a new version):

  twitch-ad-skipper-X.zip          Chrome: the whole folder, VLC helper included (Load unpacked)
  twitch-ad-skipper-X-firefox.xpi  Firefox: the extension only. Mozilla has to sign it before
                                   normal Firefox installs it for good (see README).
  firefox/                         the Firefox version unpacked, for about:debugging
                                   ("Load Temporary Add-on", gone when Firefox restarts)

Only files tracked by git go in, so this PC's settings, logs and helper paths never do.
"""
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DIST = HERE / 'dist'
FIREFOX_ID = 'twitch-ad-skipper@pvff13.github.io'     # native/install.py allows this ID too
# not part of the extension itself
NOT_IN_EXTENSION = ('native/', 'install-vlc-helper.bat', 'build.py', '.gitignore', 'README.md')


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
        'strict_min_version': '140.0',                  # data_collection_permissions (page-world scripts need 128)
        'data_collection_permissions': {'required': ['none']},
    }}
    return m


def write_zip(path, entries):
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            z.writestr(name, data)


def main():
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


if __name__ == '__main__':
    main()
