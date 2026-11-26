#!/usr/bin/env python3
"""One-time setup: tells Chrome where Twitch Ad Skipper's VLC helper is.

Writes, next to this file:
  vlc_host.bat                     - starts vlc_host.py with this Python
  com.twitch_ad_skipper.vlc.json   - Chrome's description of the helper (which extension may use it)
and one registry value for your Windows user only:
  HKCU\\Software\\Google\\Chrome\\NativeMessagingHosts\\com.twitch_ad_skipper.vlc

Run again if you move the twitch-adblock folder. `install.py --uninstall` removes the registry value.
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
    print(f'Extension ID from Chrome: {", ".join(sorted(ids)) or "not found (is it loaded in chrome://extensions?)"}')
    if computed not in ids:
        print(f'Extension ID from the folder path: {computed}')
    ids.add(computed)

    bat = HERE / 'vlc_host.bat'
    bat.write_text(f'@echo off\r\n"{python_exe()}" -u "%~dp0vlc_host.py" %*\r\n', encoding='ascii')
    manifest = HERE / f'{NAME}.json'
    manifest.write_text(json.dumps({
        'name': NAME,
        'description': "Twitch Ad Skipper's VLC helper (plays streams in VLC through Streamlink)",
        'path': str(bat),
        'type': 'stdio',
        'allowed_origins': [f'chrome-extension://{i}/' for i in sorted(ids)],
    }, indent=2), encoding='utf-8')
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, CHROME_KEY) as k:
        winreg.SetValueEx(k, '', 0, winreg.REG_SZ, str(manifest))
    print(f'\nDone. Chrome will start the helper when you click a "▶ VLC" button.')
    print('Reload Twitch Ad Skipper in chrome://extensions, then reload your twitch.tv tabs.')


def uninstall():
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, CHROME_KEY)
        print('Removed the VLC helper from Chrome.')
    except FileNotFoundError:
        print('The VLC helper was not installed.')


if __name__ == '__main__':
    if '--ids' in sys.argv:          # just show what would be allowed, change nothing
        print(sorted(ids_from_chrome(EXT_DIR)), path_id(EXT_DIR))
    elif '--uninstall' in sys.argv:
        uninstall()
    else:
        install()
