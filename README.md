# CastForge Studio 2.1

An OBS-style streaming and recording app for Windows. It multistreams to several platforms at once, records up to 8K, makes Shorts, and keeps a replay buffer for instant clips.

## Make the installer (one time, about 5 minutes)

1. Double-click **`build_installer.bat`**. It installs anything that's missing (Python, PyInstaller, Inno Setup, FFmpeg) through winget.
2. You get **`installer\CastForge-Setup-2.1.1.exe`**. Run it. It installs without asking for admin rights and bundles FFmpeg, so there's nothing else to set up.

## Installing updates

**Updates are built by GitHub.** Upload the update's files to github.com/garbutt7-svg/castforge-studio. GitHub builds `CastForge-Setup-x.y.z.exe` in about 5 minutes and publishes it under Releases. CastForge checks that repository when it starts and offers the update with one click.

Other ways to update:

When a new version is built (bump `__version__` in `castforge\__init__.py`, then run `build_installer.bat`):

- **Simplest:** in CastForge, use **File → Install update from file…** and pick the new `CastForge-Setup-x.y.z.exe`. CastForge closes, updates and restarts. Your settings, stream keys and profiles are kept.
- **Automatic:** in **Settings → Updates**, set an update source and CastForge checks it when it starts:
  - **A folder.** For example, a OneDrive or network folder you copy the `installer\` contents into. `latest.json` is created for you.
  - **A GitHub repo** (`yourname/castforge`). Push this project to GitHub, then push a tag like `v2.1.0`. The included workflow (`.github/workflows/release.yml`) builds the installer in the cloud and publishes it as a Release.
  - **A URL** to a `latest.json`, for example `{"version": "2.1.0", "url": "https://…/CastForge-Setup-2.1.0.exe", "sha256": "…"}`.

## What's new in 2.1: sources per scene

Each scene now has its own list of **sources**, like OBS. Select a scene, then use the **Sources** panel:

- **+** adds a source: Display capture, Game capture, Window capture, Webcam / capture card, Image, Video file (loops), Text, Clock, Colour block or Test pattern.
- **✎** edits a source, **👁** shows or hides it, **−** removes it, and **↑/↓** change which layer is on top. The list shows the top layer first.
- **Copy to all scenes** puts a source, such as your logo or webcam, on every scene.
- **✥ Edit layout** lets you drag sources on the preview, with the mouse wheel to resize.
- New scenes can start from a template: Game capture, Screen capture, Webcam (Just Chatting), Title card, or a copy of the current scene.

**What changes live and what needs Apply:**
- These happen instantly while live or recording: showing or hiding a source, moving it, editing text, and switching scenes.
- Adding, removing, reordering or resizing sources shows an **⟳ Apply scene changes** button. Clicking it causes about a 1-second freeze, but the stream stays connected. While you're only previewing, changes apply straight away.

**Other notes:**
- A webcam or game used in several scenes is captured only once and shared, so it works even though a webcam can only be opened by one program.
- Scenes with live sources (capture, webcam, video, clock) are kept running in the background so switching is instant. At 8K, keep the number of live scenes small. Title cards cost almost nothing.
- Your 2.0 scenes and overlays are converted to sources automatically the first time 2.1 starts.

## Features

| | |
|---|---|
| **Multistream** | YouTube, Twitch, Kick, Facebook, TikTok, X or any RTMP server at the same time, from one encode. Each destination shows a live status light and bitrate, reconnects on its own, and can be switched on or off while live. |
| **8K recording** | HEVC or AV1 on NVIDIA, AMD or Intel GPUs. On first run the app tests which encoders your card really supports. Recordings can auto-split every N minutes, and MKV and MP4 both survive crashes. |
| **Shorts** | A vertical 1080×1920 copy is recorded alongside the main one, using a centre crop, the game fitted over a blurred background, or the webcam on top with the game below. |
| **Replay buffer** | Keeps the last 10–600 seconds. Press **Ctrl+Alt+C** to save a clip, plus an optional vertical Shorts copy. |
| **Game capture** | Captures a game's window even when it's fullscreen or behind other windows. Needs FFmpeg 8.1 or newer, which the installer bundles. |
| **Scenes & sources** | Any number of scenes, each with its own sources: game, display or window capture, webcam, image, looping video, text, clock, colour or test pattern. Fade or cut between scenes without interrupting the stream. |
| **Audio** | Mic and desktop audio with live meters, volume, mute, noise suppression and a noise gate. |
| **Global hotkeys** | Work while you're in-game (configurable): Ctrl+Alt+R record · Ctrl+Alt+S stream · Ctrl+Alt+B replay buffer · Ctrl+Alt+C save clip · Ctrl+Alt+←/→ change scene · Ctrl+Alt+M mute mic. |
| **System tray** | Minimise to the tray and control everything from its right-click menu. |
| **Disk guard** | Shows free space and recording time left, warns when space is low, and stops at 2 GB so your file isn't lost. |
| **Upload speed test** | Checks your upload against the bitrate × number of destinations. |
| **Live chat** | Twitch and YouTube chat merged in one window, with an always-on-top option. |
| **YouTube auto-upload** | Uploads recordings, Shorts and clips when they finish, with title templates. |
| **Profiles & schedules** | Save setups such as "GTA 1080p60 + 4K record" and switch between them. Schedule recordings or streams by day and time. |

## One-time YouTube setup (only for auto-upload and YouTube chat)

1. In Google Cloud Console, create a project and enable **YouTube Data API v3**.
2. Set up the OAuth consent screen and add yourself as a test user.
3. Go to Credentials → **OAuth client ID → Desktop app**, then download the JSON.
4. In CastForge, open Settings → YouTube & Chat, choose that file and click **Connect**.

Two limits to know about:
- Until Google reviews your project, YouTube keeps API uploads **private**. Switch them to public in YouTube Studio.
- YouTube chat uses API quota: about 4 hours of chat per day on the free 10,000-unit quota. Twitch chat has no limit.

## Tips

- **Desktop audio:** enable "Stereo Mix" in Windows Sound settings → Recording, or install VB-CABLE.
- **Window or game capture shows black:** start the game first, click ↻, and pick it again.
- **Starting or stopping recording or the replay buffer while live** restarts capture for about a second. Viewers see a short freeze, but the stream doesn't disconnect.
- **Live platforms don't take 8K**, so stream at 1080p–4K and record in 8K at the same time.
- **Something's wrong?** Tools → FFmpeg log shows the details.

## For developers

- `run.bat` runs the app from source.
- `tests/test_engine.py` runs a full pipeline test with a test pattern: scenes, overlays, Shorts, replay, a two-platform relay, and a restart mid-stream.
