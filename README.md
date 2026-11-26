# Twitch Ad Skipper

An extension for **Chrome** and **Firefox** that blocks ads on Twitch live streams. You can also use
it to watch streams in **VLC** through [Streamlink](https://streamlink.github.io/), with no ads. In
VLC you also get:
- **Rewind and clips** on live streams.
- **Next / Surf** through the row of streams you clicked on twitch.tv.
- **A control bar** docked to the VLC window.
- **Twitch chat** docked next to VLC.
- **Up to 4 streams** side by side.

> **Not affiliated with Twitch.** Blocking ads is against Twitch's terms of service. Use it at your own risk.

## Install

Everything is on the [latest release](https://github.com/Pvff13/twitch-ad-skipper/releases/latest) page:
- **`twitch-ad-skipper-X.zip`:** the Chrome version, plus the VLC helper (for both browsers).
- **`twitch-ad-skipper-X-firefox.xpi`:** the Firefox version.

### Chrome
1. Download **`twitch-ad-skipper-X.zip`** and unzip it into a folder where it can stay, for example
   `Documents\twitch-ad-skipper`.
   Chrome loads the extension from this folder, so don't delete or move it later. If you do move it,
   repeat these steps and the VLC setup.
2. Open Chrome and go to `chrome://extensions`.
3. Turn on **Developer mode** (switch at the top right).
4. Click **Load unpacked** and choose the unzipped folder: the one with `manifest.json` in it.
5. **Optional:** pin the extension. Click the puzzle-piece icon in Chrome's toolbar, then the pin next
   to **Twitch Ad Skipper**.
6. Reload any Twitch tabs you have open.

### Firefox (version 140 or newer)
The Firefox version is signed by Mozilla, so it installs like any other add-on.
1. In Firefox, open the [latest release](https://github.com/Pvff13/twitch-ad-skipper/releases/latest)
   and click **`twitch-ad-skipper-X-firefox.xpi`**.
2. Firefox asks whether to add **Twitch Ad Skipper**. Click **Add**. It asks for:
   - **Access your data for sites in the twitch.tv domain:** to block the ads and add the ▶ VLC buttons.
   - **Exchange messages with programs other than Firefox:** to start VLC through the helper.
3. Reload any Twitch tabs you have open.

If the `.xpi` was saved as a file instead (for example, downloaded in another browser), go to
`about:addons` in Firefox, click the gear ⚙ → **Install Add-on From File…** and pick it.

Ad blocking now works. Click the purple icon to turn it on or off and see how many ad breaks were
blocked. Stop here if you don't want the VLC features.

### Optional: watching in VLC (Windows only)
**a. Get the helper.** Chrome users already have it: it's in the unzipped folder. Firefox users:
download **`twitch-ad-skipper-X.zip`** too, and unzip it into a folder where it can stay.

**b. Install Python, Streamlink and VLC,** if you don't have them already. The easiest way is
PowerShell, with one line each:
```powershell
winget install -e --id Python.Python.3.13
```
```powershell
winget install -e --id Streamlink.Streamlink
```
```powershell
winget install -e --id VideoLAN.VLC
```
Or download them from [python.org](https://www.python.org/downloads/),
[streamlink.github.io](https://streamlink.github.io/install.html) and
[videolan.org](https://www.videolan.org/vlc/). Keep the installers' default options. Python's
installer includes the `py` launcher, which this extension needs.

**c. Set up the helper.** Double-click **`install-vlc-helper.bat`** in the unzipped folder. A black
window shows what it did and should end with **Done**. Press a key to close it.

> What this does: browser extensions aren't allowed to start programs like Streamlink and VLC. So
> the setup tells Chrome and Firefox about a small helper in the `native` folder, which the browser
> starts when you click ▶ VLC. It only writes files inside that folder, plus two registry entries for
> your Windows user (`HKCU\Software\Google\Chrome\NativeMessagingHosts` and
> `HKCU\Software\Mozilla\NativeMessagingHosts`). Only this extension can start the helper, and the
> helper doesn't open any network ports.

**d. Reload.**
- **Chrome:** in `chrome://extensions`, click the reload icon ↻ on **Twitch Ad Skipper**.
- **Firefox:** nothing to reload.

Then reload your Twitch tabs.

### Check it works
Go to [twitch.tv](https://www.twitch.tv) and hover over any live stream's thumbnail. A **▶ VLC**
button appears in its corner. Click it, and VLC opens and plays the stream within a few seconds. If
the stream has a pre-roll ad, the picture stays black while Streamlink skips it.

## Updating
The popup tells you when there's a new release, with a **Download** link to it: the `.zip` in
Chrome, the `.xpi` in Firefox. To check, it reads this repository's latest
[release](https://github.com/Pvff13/twitch-ad-skipper/releases) from GitHub at most every 6 hours,
and sends nothing about you. **Later** hides the notice until the version after that. You can turn
the check off in Settings.

**Chrome:**
1. Download the new `.zip` from [Releases](https://github.com/Pvff13/twitch-ad-skipper/releases/latest).
2. Unzip it over your existing folder, replacing the files. Your settings in `native/` are kept.
3. In `chrome://extensions`, click reload ↻ on the extension.

If you unzipped to a different folder instead, load that folder, run `install-vlc-helper.bat` again,
and remove the old copy.

**Firefox:** updates itself. Firefox checks for a new version about once a day and installs it
in the background, and your settings are kept. (This works from version 3.10.1 on. If you have
3.10.0, install the newest `.xpi` once by hand.) To update right away:
1. Click **Download** in the notice (or the new `.xpi` on the Releases page), then **Add**. Or go to
   `about:addons`, click the gear ⚙ → **Check for Updates**.
2. If you use VLC, also unzip the new `.zip` over your helper folder, so the helper is up to date too.

## Uninstalling
1. **Remove the helper:** open PowerShell in the unzipped folder and run
   `py native\install.py --uninstall`. This removes its registry entries.
2. **Remove the extension:**
   - **Chrome:** click **Remove** on it in `chrome://extensions`.
   - **Firefox:** click **⋯ → Remove** on it in `about:addons`.
3. Delete the folder.

## Troubleshooting
| What you see | What to do |
|---|---|
| No **▶ VLC** buttons on twitch.tv | Reload the Twitch tab. Check **▶ VLC buttons on twitch.tv** is ticked in the popup's Settings. |
| *"The VLC helper is not set up yet"* | Run `install-vlc-helper.bat` (VLC step c). Then, in Chrome, reload the extension. |
| *"Chrome refused the VLC helper for this extension"* | The folder was moved or loaded again. Run `install-vlc-helper.bat` again, then reload the extension. |
| Firefox won't install the `.xpi` | Update Firefox: it needs version 140 or newer. Download the `.xpi` from this repository's Releases page, which has the copy signed by Mozilla. |
| *"VLC not found"* or *"Streamlink not found"* | Install them (VLC step b). If they're somewhere unusual, put their full path in `native/vlc_host.json`, e.g. `"vlc": "D:\\Apps\\VLC\\vlc.exe"`. |
| `install-vlc-helper.bat` says `'py' is not recognized` | Install Python from python.org with the **py launcher** option ticked. |
| A stream says it's offline | Streamlink couldn't find a live stream. It may have just ended. |
| Hotkeys do nothing | Another program uses the same `Ctrl+Alt` keys. The helper's log says which ones. |

The helper writes a log to `native/vlc_host.log`. If something goes wrong, the answer is usually in
there. In the browser, the F12 console shows `[Twitch Ad Skipper]` lines.

## Using it

Click the purple toolbar icon for the popup:
- **Ad blocking:** turn it on or off, and choose the built-in player or Twitch's own.
- **VLC:** what's playing, plus Back / Next / Random / Surf / Stop.
- **Rewind and clips** buttons.
- **Settings.**

## ▶ VLC buttons (watch in VLC through Streamlink)

Then twitch.tv gets **▶ VLC** buttons:
- **On stream thumbnails** (home page rows, categories, search): hover over the thumbnail.
- **In the side bar:** a small ▶ on each live channel (Followed, Recommended, Viewers also watch).
- **On a channel page:** a floating **▶ Watch in VLC** button. It also pauses Twitch's own player.

Clicking one plays the stream in one VLC window through Streamlink, so there are no ads. Twitch
recommends and you browse on twitch.tv as usual, and VLC does the watching:
- **Back / Next / Random / Surf** go through the same row or list you clicked in, in Twitch's
  order. These are in the extension's popup, under **VLC**, and on the hotkeys `Ctrl+Alt+→ ← ↓ ↑`,
  which work anywhere, even with VLC full screen.
- **Surf** hops on its own every few seconds. Time Streamlink spends skipping an ad isn't counted.
- **The VLC window keeps its size** while you hop. The next time it opens, it comes back where it
  was and at the same size. Full screen, maximised and minimised aren't remembered.
- **Settings:** quality, low latency and the surf time are in the popup.
- **Pop-out window:** click **⧉** at the top of the popup to open the same panel in its own
  window, so it stays open next to VLC. It comes back where you left it, at the same size.
  Turn on **Open this window when a stream starts in VLC** to have it open by itself when you click
  ▶ VLC. It opens without taking focus from VLC or twitch.tv.
  **⇆** in the window's header, or **Window layout** in Settings, switches between a tall window
  and a wide one with the sections side by side. Each layout remembers its own size and spot.

### Several streams at once
Click **+** next to **▶ VLC**, or **Shift+click** any ▶, to open a stream in another VLC window. You
can have up to 4 open.
- **Each window is complete:** its own stream, rewind and clips, its own control bar, and its own
  remembered size and position. The first time, a new window opens just down-right of the current
  one.
- **The active window** is the VLC window you clicked last. The popup, the hotkeys and the docked
  chat follow it. With more than one window open, the popup shows a button for each, so you can pick
  the active one there too.
- **Sound:** only the active window plays sound; the others are muted until you click them. Turn
  this off in Settings to hear them all.

### Control bar on the VLC window
A slim bar of buttons sits right under the VLC window and moves with it:
- **Buttons:** ◀ Back, Next ▶, your rewind buttons, ⏩, Live, your clip buttons, and Clips (opens
  the folder).
- **Status:** on the right, e.g. "1:23 behind live · 15:12 recorded", plus ad and clip messages.

It goes above the window if there's no room below. It's hidden while VLC is minimised, and never
covers other apps. **In full screen,** move the mouse to the very top of the screen to show it.
Turn it off in the popup: Settings → **Control bar on the VLC window**.

### Twitch chat next to VLC
Pick **Chat: left / right** in the dropdown on VLC's control bar, or **Twitch chat next to VLC** in
the popup's Settings.
- **It's Twitch's own pop-out chat,** in a slim browser window where you're logged in as usual, so
  you can type, see emotes and so on.
- **It docks to that side of VLC** at the same height, and follows VLC when you move it. It
  minimises with VLC, and stays just behind VLC in the window order so other windows don't bury it.
- **Width:** drag its edge to change it, and the width is remembered.
- **Hopping:** the old chat closes as soon as you pick another stream, and the new stream's chat
  opens in its place.
- **Closing VLC:** the chat closes with it.
- **Closing it yourself:** it stays closed for that stream.

### Rewind and clips
While a stream plays, the helper keeps the last 30 minutes on disk (ads already removed), in a
temporary folder that's deleted when you hop or stop. In the popup, under **Rewind & clips**:
- **⏪ 1m / 30s / 10s, 10s ⏩, Live:** jump around in what's been recorded. The popup shows how far
  behind live you are. Pausing VLC also works: it keeps recording, and **Live** catches you up.
- **✂ Clip 30s / 1m / 2m:** saves what you just watched (up to where you are, even if you've
  rewound) as an `.mp4` in **Videos\Twitch Clips**. **📁** opens that folder.
- **Hotkeys:** `Ctrl+Alt+,` back, `Ctrl+Alt+.` forward, `Ctrl+Alt+End` live, `Ctrl+Alt+C` clip.
- **Customise** (in the popup, under **Customise rewind & clips**):
  - **Rewind buttons:** e.g. `60, 30, 10` or `5m, 90, 15`. Up to 6, as seconds, or with `m`/`h`.
  - **Forward button:** how far ⏩ jumps.
  - **Clip buttons:** e.g. `30, 60, 120` or `20, 3m`. Up to 6.
  - **Hotkey jump:** how far `Ctrl+Alt+,` / `Ctrl+Alt+.` jump.
  - **Hotkey clip:** how long `Ctrl+Alt+C` clips are.
  - **Rewind up to:** how many minutes are kept, up to 4 hours. A clip can be up to that long.

  The clips folder can be changed with `clips_dir` in `native/vlc_host.json`.

Jumps snap to the nearest Twitch video chunk, about every 2 seconds, so the picture starts
cleanly. Clips can be a second or two longer than asked for the same reason. Clips are converted
with the ffmpeg that comes with Streamlink.

**How it works:** browser extensions can't start programs themselves. So the setup registers a small
helper, `native/vlc_host.py`, that the browser starts when you click ▶ and stops about a minute after
VLC is closed. Only this extension can start it, and it has no network port.
- **Debug log:** `native/vlc_host.log`.
- **Its settings:** `native/vlc_host.json`.
- **To undo the setup:** see *Uninstalling* above.

## Built-in player (default)
This works the same way as [Streamlink](https://streamlink.github.io/):
1. Every token is its own viewer session with its own ad schedule. The player asks for several kinds at once (`embed`, `popout`, `autoplay`/android, `picture-by-picture`, `frontpage`, and `embed` and `site` with your login, so Turbo/sub ad-free status applies), plus the one Twitch's player got. It checks which ones are showing an ad right now and plays the best-quality one that isn't.
2. It loads the HLS playlists itself.
3. It marks every ad segment as a gap (`#EXT-X-GAP`), so the player never downloads or shows the ads. It just skips past them.

The video plays with [hls.js](https://github.com/video-dev/hls.js) (Apache-2.0, bundled in `vendor/`) in a player laid over Twitch's. Twitch's own player is paused and muted underneath it, and chat works as normal.

- **Quality:** the menu in the top-right corner. Your choice and your volume are remembered.
- **Pre-roll ads:** a pre-roll is dodged by starting on a source that doesn't have one. That source may be lower quality (autoplay is 360p). Every 30 seconds the player checks again and moves up to a better ad-free source when one is free. It only waits out an ad if every source is showing one.
- **Mid-stream ads:** the ad segments become gaps (a purple badge shows). Meanwhile the player looks for another source without an ad and switches to it, which takes about 1-2 seconds.
- **Console:** each check logs a `... sources: embed/web: clean 1080p, popout/web: all-ad ...` line.
- **Fallback:** if the built-in player can't play a stream (for example, the stream is offline or Twitch rejects the token), it removes itself and you get Twitch's player back.

Twitch's own buttons (theatre mode, clips, its quality menu) are under the built-in player. Use the player's own controls, or turn the built-in player off in the popup.

## Twitch's own player (built-in player turned off)
Twitch's player loads its playlists inside a Web Worker. The extension adds code to that worker. When a playlist has ads, the extension:
1. Asks Twitch for a stream token as a different player type (`embed`, `popout`, `autoplay`, `picture-by-picture`). Those are often served without ads, so the player is switched to one of them.
2. If every backup has ads, it cuts the ad segments out.
3. If every playlist is 100% ads, it keeps showing the last live video. On a stream you just opened, it hides and mutes the pre-roll instead.

## Notes
- Each time it acts, the F12 console logs a `[Twitch Ad Skipper] ...` line.
- Twitch changes its player often. If ads come back, the ad markers or the token query probably need updating.
- Live streams only. VODs are left alone.

## Building a release
`py build.py` makes `dist/twitch-ad-skipper-X.zip` (Chrome + helper), `dist/twitch-ad-skipper-X-firefox.xpi`
and `dist/firefox/` (the Firefox version unpacked, for `about:debugging`). Only files tracked by git go in.
The `.xpi` has to be signed by Mozilla (addons.mozilla.org, "On your own") before it's attached to a release.
After the release is published, `py build.py --add-update <signed .xpi>` adds it to `updates.json`;
commit and push that, and Firefox installs the new version by itself.
The Firefox version is the same code with a Firefox manifest (background script instead of a service
worker, and the add-on ID `twitch-ad-skipper@pvff13.github.io`).
