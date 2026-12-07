# Notorious B.P.M.

A local music library manager that doesn't look like one. Point it at a
folder of music and it becomes a Hi-Fi receiver with real VU meters, a
cassette deck, a turntable, or a clean minimal player — your choice, switch
anytime. Underneath the theatrics it's a genuinely useful library tool:
duplicate finding by sound, tag repair with one-click undo, drag-and-drop
import, artist-folder organization, smart playlists, and live internet radio
with Shazam-style song ID.

A native Mac app: no browser tab, no cloud, no account.

## Download

**[Get the latest DMG from Releases →](https://github.com/PCE-Ivan/Notorious-BPM/releases/latest)**

Needs a Mac with **Apple Silicon** (M1 or later) running **macOS 14 or newer**.

1. Open the DMG and drag *Notorious BPM* into Applications.
2. The app is signed locally, not notarized by Apple, so on first launch macOS
   may say it is "damaged" or can't be verified. It isn't — run this once in
   Terminal, then open the app normally:

   ```
   xattr -cr "/Applications/Notorious BPM.app"
   ```

   (or: System Settings ▸ Privacy & Security ▸ scroll down ▸ **Open Anyway**).
3. The first time it reads your music folder, macOS asks whether the app may
   access it (Desktop, Documents, an external drive…). Click **Allow**. If you
   miss the dialog, the app says so and offers a shortcut to Privacy settings.

### Updating

From 1.3.2 on, the app updates itself: **Tools ▸ Check for Updates…** (or
About) shows **Install update** when a new release is out. It downloads the
release, checks the download against GitHub's checksum and that it is signed
with the same certificate as the copy you're running, then closes, swaps
itself and reopens — library and settings untouched. The first time, macOS
may ask to let Notorious B.P.M. update apps (System Settings ▸ Privacy &
Security ▸ **App Management**); if the swap is refused, the old version
reopens and the installer opens in Finder instead. Coming from 1.3.1 or
earlier, install 1.3.2 from the DMG once.

## Features

**Library**
- Fast local scan (MP3/FLAC/M4A/WAV/OGG), tag fallback from filenames,
  language detection; thousands of tracks stay smooth. A rescan only re-reads
  files that changed, and a file renamed or moved in Finder keeps its rating
  and playlists
- Sortable columns (title, artist, album, genre, year, length, rating), bulk
  rate / delete, "go to artist / album" from the right-click menu
- Optional: **save ratings inside the music files**, so they travel to
  another computer or another player
- Tracks, Albums and Artists views with cover art; instant search; filter by
  genre/decade/artist/language/rating; regular and smart (rule-based,
  always-live) playlists
- Keyboard-first browsing (J/K, Enter, X, shift-click ranges — see
  Help ▸ Keyboard)
- Add music by dragging files or whole folders onto the window (copied into
  `<music>/<Artist>/`, duplicates skipped)
- Multiple independent libraries, each one `.nbpmlib` file you can keep on any drive

**Cleaning up**
- Find duplicates **by sound** — compares audio fingerprints locally (no
  network), so renamed or re-tagged copies are found too; marks the best copy
  and sends the rest to a Trash you can restore from. Cached, so only the
  first run is slow
- **Tidy file names** — after a cleanup the kept copy may still be called
  `Song (2).mp3`; this gives it its plain name back (previewed first, never
  touches a number that belongs to the title, undoable). It can also rename
  every file from its tags (`Artist - Title` and similar)
- Tag checker with one-click Deezer genre/year lookup; verify tags against the
  audio via AcoustID, for the whole library, resumable
- Change history with one-click **Undo** for bulk tag edits and file moves;
  library health check against the disk
- Organize by Artist — physically sorts files into per-artist folders,
  preserving ratings and playlists
- Format conversion (FLAC, ALAC, MP3), iPod Classic import

**Playback**
- Player themes: **Default** / **Graphite** (or *Match system* light/dark),
  **Hi-Fi** (audio-reactive VU meters), **Cassette** (spinning tape, spectrum
  bars), **Vinyl** (turntable with a moving tonearm, several wood finishes)
- Shuffle, repeat (off / all / one), an Up-next queue you can reorder, and a
  **sleep timer** (15 min – 1 hour, or end of the track) that fades out
- Picks up where you left off: the playing track, its position, the queue and
  your shuffle/repeat settings come back on the next launch (paused, never
  blaring)
- AirPlay output; "level volume across tracks" (ReplayGain-style, opt-in)
- **Live Radio**: public internet stations (via the free
  [Radio Browser](https://www.radio-browser.info/) directory), **Match My
  Library**, and **Identify this song** — Shazam-style recognition via free,
  open [AcoustID](https://acoustid.org/) fingerprinting; lyrics lookup too

**Reliability**
- Every long task is a cancellable background job (Activity tray)
- Readable errors, rotating logs, a "Copy diagnostics" button in About
- Notices an unplugged drive or a macOS folder-permission block and says so
- Private by construction: the app's local server answers only the app itself,
  so a web page open in your browser can't reach your library
- Automatic rating/playlist backup on every quit

### Optional extras

The app works without them; a few features use two free tools that it can
set up itself — **Tools ▸ Optional Features…** (also offered once on first
launch). It downloads them into its own data folder, checks each download
(pinned checksum; for ffmpeg also its developer's Apple-issued signature and
MP3 support) before running it, and never installs anything system-wide.
A copy you already have (e.g. from Homebrew) is used instead.

- **`ffmpeg`** — **Convert** (FLAC / ALAC / MP3 320), loudness measurement for
  volume leveling, and VU meters for internet radio. (Martin Riedl's signed
  static build for Apple Silicon.)
- **`chromaprint`** (provides `fpcalc`) — finding duplicates by sound and
  "Identify this song". Song ID also needs a free
  [AcoustID](https://acoustid.org/new-application) key: **View ▸ Song ID key**
  walks you through getting one and checks it before saving.

Where they come from is pinned in `components.py`; every release re-checks
those downloads (`python3 components.py --verify`).

## Building from source

```
pip install -r requirements.txt
python3 desktop_macos.py          # run it from source
./build_macos.sh                  # build the .app and the DMG (needs create-dmg)
```

`./build_macos.sh` signs ad-hoc with a pinned requirement; run
`./setup_signing.sh` once for a stable local signing certificate, so macOS
keeps your folder-access grants across rebuilds.

**Releasing:** `./release.sh` does the whole thing — bumps the version in
`version.py` (patch by default; `./release.sh minor`, `major` or an exact
`1.5.0` also work), runs the tests, builds and signs with the local
certificate, commits, tags, pushes, and publishes the GitHub release with the
DMG that the in-app updater installs. Needs the GitHub CLI signed in
(`brew install gh && gh auth login`). Every release must be signed with the
same certificate, or installed copies will refuse to update to it.

`./release.sh --cloud` does the same without a Mac build: it bumps, commits,
tags and pushes, and GitHub's own Macs build, sign and publish it
(`.github/workflows/release.yml`, about 10–15 minutes). It needs the signing
certificate stored once as two repository secrets:

1. Keychain Access ▸ login ▸ My Certificates ▸ right-click **Notorious BPM
   Local Signing** ▸ Export… ▸ save as `nbpm-signing.p12` on the Desktop, with
   a password you make up.
2. In the project folder:
   ```
   base64 -i ~/Desktop/nbpm-signing.p12 | gh secret set MACOS_SIGNING_P12
   gh secret set MACOS_SIGNING_PASSWORD     # paste the password from step 1
   rm ~/Desktop/nbpm-signing.p12
   ```

The key then lives encrypted in the repository's secrets, readable only by
the release workflow; deleting the two secrets revokes that.

Tests: `./run_tests.sh` runs every `test_*.py` in its own process with `HOME`
pointed at a throwaway directory (never combine test files in one process —
`app.py` fixes its library paths when first imported). Tests only ever touch
scratch libraries.

The backend is `app.py` plus one module per job (`scan_library.py`,
`filename_cleanup.py`, `rating_tags.py`, `audio_dupes.py`, `radio_routes.py`
— the internet-radio blueprint — and so on); the version lives in
`version.py`.

`static/` is plain HTML/CSS/JS served by the Flask backend in `app.py`, split
by feature (`app.js` core + player, `ipod.js`, `tagcheck.js`, `duplicates.js`,
`radio.js`, `browse.js`, `keys.js`, `activity.js`, `import.js`, `health.js`,
`history.js`, `session.js`, `tidy.js`, `shell.js`, and `icons.js` — the drawn
icon set that stands in for emoji) — classic scripts sharing one global scope, loaded in the order
`index.html` lists them. `test_frontend_syntax.py` and `test_frontend_ids.py`
catch a script that doesn't parse or an `el("id")` with no matching element.

`tools/pitch_video/` builds the promo video from the real app (see its README).

## License

Donationware — free to use, not for resale or redistribution under a
different name. See [`LICENSE`](LICENSE) for the full terms. If you're
enjoying it, donations are welcome (never required) at
[paypal.me/IPecek](https://paypal.me/IPecek).
