#!/usr/bin/env python3
"""One-time setup: tells Chrome and Firefox where Twitch Ad Skipper's VLC helper is.

Writes, next to this file:
  vlc_host.bat                             - starts vlc_host.py with this Python
  com.twitch_ad_skipper.vlc.json           - Chrome's description of the helper (which extension may use it)
  com.twitch_ad_skipper.vlc.firefox.json   - the same for Firefox
and two registry values for your Windows user only:
  HKCU\\Software\\Google\\Chrome\\NativeMessagingHosts\\com.twitch_ad_skipper.vlc
  HKCU\\Software\\Mozilla\\NativeMessagingHosts\\com.twitch_ad_skipper.vlc

Run again if you move the twitch-adblock folder. `install.py --uninstall` removes the registry values.
"""
import hashlib
import json
import os
import sys
from pathlib import Path

NAME = 'com.twitch_ad_skipper.vlc'
HERE = Path(__file__).resolve().parent
EXT_DIR = HERE.parent                              # the twitch-adblock folder Chrome loads
CHROME_KEY = rf'Software\Google\Chrome\NativeMessagingHosts\{NAME}'
FIREFOX_KEY = rf'Software\Mozilla\NativeMessagingHosts\{NAME}'
FIREFOX_ID = 'twitch-ad-skipper@pvff13.github.io'  # set in the Firefox version's manifest (build.py)


def path_id(folder):
    """The ID Chrome gives an unpacked extension: from the folder path (drive letter upper case)."""
    p = str(Path(folder).resolve())
    if len(p) > 1 and p[1] == ':':
        p = p[0].upper() + p[1:]
    h = hashlib.sha256(p.encode('utf-16-le')).hexdigest()[:32]
    return ''.join(chr(ord('a') + int(c, 16)) for c in h)


def ids_from_chrome(folder):
    """Look the ID up in Chrome's own profile settings (most reliable)."""
    found = set()
    user_data = Path(os.environ.get('LOCALAPPDATA', '')) / 'Google' / 'Chrome' / 'User Data'
    want = os.path.normcase(str(Path(folder).resolve()))
    for prefs in list(user_data.glob('*/Secure Preferences')) + list(user_data.glob('*/Preferences')):
        try:
            data = json.loads(prefs.read_text(encoding='utf-8'))
        except Exception:
            continue
        for ext_id, info in ((data.get('extensions') or {}).get('settings') or {}).items():
            p = (info or {}).get('path')
            if p and os.path.normcase(os.path.abspath(p)) == want:
                found.add(ext_id)
    return found


def python_exe():
    exe = Path(sys.executable)
    if exe.name.lower() == 'pythonw.exe' and (exe.parent / 'python.exe').exists():
        exe = exe.parent / 'python.exe'
    return exe


def install():
    if sys.platform != 'win32':
        sys.exit('This setup is for Windows.')
    import winreg
    ids = ids_from_chrome(EXT_DIR)
    computed = path_id(EXT_DIR)
    print(f'Extension folder: {EXT_DIR}')
    print(f'Extension ID from Chrome: {", ".join(sorted(ids)) or "not found (fine if you use Firefox)"}')
    if computed not in ids:
        print(f'Extension ID from the folder path: {computed}')
    ids.add(computed)
    print(f'Firefox extension ID: {FIREFOX_ID}')

    bat = HERE / 'vlc_host.bat'
    bat.write_text(f'@echo off\r\n"{python_exe()}" -u "%~dp0vlc_host.py" %*\r\n', encoding='ascii')
    about = {
        'name': NAME,
        'description': "Twitch Ad Skipper's VLC helper (plays streams in VLC through Streamlink)",
        'path': str(bat),
        'type': 'stdio',
    }
    manifest = HERE / f'{NAME}.json'
    manifest.write_text(json.dumps({**about, 'allowed_origins': [f'chrome-extension://{i}/' for i in sorted(ids)]},
                                   indent=2), encoding='utf-8')
    ff_manifest = HERE / f'{NAME}.firefox.json'
    ff_manifest.write_text(json.dumps({**about, 'allowed_extensions': [FIREFOX_ID]}, indent=2), encoding='utf-8')
    for key, path in ((CHROME_KEY, manifest), (FIREFOX_KEY, ff_manifest)):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
            winreg.SetValueEx(k, '', 0, winreg.REG_SZ, str(path))
    print('\nDone. Chrome and Firefox will start the helper when you click a "▶ VLC" button.')
    print('Chrome: reload Twitch Ad Skipper in chrome://extensions. Firefox: nothing to reload.')
    print('Then reload your twitch.tv tabs.')


def uninstall():
    import winreg
    for browser, key in (('Chrome', CHROME_KEY), ('Firefox', FIREFOX_KEY)):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            print(f'Removed the VLC helper from {browser}.')
        except FileNotFoundError:
            print(f'The VLC helper was not set up for {browser}.')


if __name__ == '__main__':
    if '--ids' in sys.argv:          # just show what would be allowed, change nothing
        print(sorted(ids_from_chrome(EXT_DIR)), path_id(EXT_DIR), FIREFOX_ID)
    elif '--uninstall' in sys.argv:
        uninstall()
    else:
        install()
