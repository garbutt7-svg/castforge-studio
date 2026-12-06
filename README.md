# CastForge Studio 2.3

An OBS-style streaming and recording app for Windows. It multistreams to several platforms at once, records up to 8K, makes Shorts, and keeps a replay buffer for instant clips.

## Make the installer (one time, about 5 minutes)

1. Double-click **`build_installer.bat`**. It installs anything that's missing (Python, PyInstaller, Inno Setup, FFmpeg) through winget.
2. You get **`installer\CastForge-Setup-2.3.2.exe`**. Run it. It installs without asking for admin rights and bundles FFmpeg, so there's nothing else to set up.

## Installing updates

**Updates are built by GitHub.** Upload the update's files to github.com/garbutt7-svg/castforge-studio. GitHub builds `CastForge-Setup-x.y.z.exe` in about 5 minutes and publishes it under Releases. CastForge checks that repository when it starts and offers the update with one click.

Other ways to update:

When a new version is built (bump `__version__` in `castforge\__init__.py`, then run `build_installer.bat`):

- **Simplest:** in CastForge, use **File → Install update from file…** and pick the new `CastForge-Setup-x.y.z.exe`. CastForge closes, updates and restarts. Your settings, stream keys and profiles are kept.
- **Automatic:** in **Settings → Updates**, set an update source and CastForge checks it when it starts:
  - **A folder.** For example, a OneDrive or network folder you copy the `installer\` contents into. `latest.json` is created for you.
  - **A GitHub repo** (`yourname/castforge`). Push this project to GitHub, then push a tag like `v2.1.0`. The included workflow (`.github/workflows/release.yml`) builds the installer in the cloud and publishes it as a Release.
  - **A URL** to a `latest.json`, for example `{"version": "2.1.0", "url": "https://…/CastForge-Setup-2.1.0.exe", "sha256": "…"}`.

## What's new in 2.3.2: updates that install properly

- **Updates now install when CastForge is in Program Files** (installed "for all users"). Windows asks for permission, so click **Yes**. Before, the installer quietly failed without that permission.
- **The installer's progress and any errors are visible**, and it writes a log to `%TEMP%\CastForge-update.log`.
- **If an update didn't install, CastForge tells you the next time it starts** and offers to open the installer.

## What's new in 2.3.1

- **A capture card or webcam that fills the screen is now the scene's background directly**, instead of being drawn over a black layer every frame. That's less work per frame and smoother timing.

## What's new in 2.3: connect your streaming accounts

In **Multistream → Add/Edit**, pick YouTube, Twitch or Kick and click **🔗 Connect account**. You sign in on the platform's own website, and CastForge fills in the stream URL and key for you. Each time you go live, it fetches the key again, so a reset key never breaks your stream.

CastForge never sees or stores your password. It keeps only a sign-in token, encrypted with Windows. You can revoke it any time in the platform's account settings or with **Settings → Accounts → Disconnect**.

**Setup per platform:**
- **YouTube:** uses the Google sign-in from Settings → YouTube & Chat.
- **Twitch (one-time setup):**
  1. Go to dev.twitch.tv/console and click Register Your Application.
  2. Use any name, set OAuth Redirect URL to `http://localhost`, Category to Broadcaster Suite, and Client Type to **Public**.
  3. Paste the Client ID into Settings → Accounts.
  4. When you connect, Twitch shows a short code to confirm in your browser.
- **Kick (one-time setup):**
  1. Go to kick.com → Settings → Developer and create an app.
  2. Set the Redirect URL to `http://localhost:53682/callback`.
  3. Tick "Read channel information" and "Read stream key".
  4. Paste the Client ID and Secret into Settings → Accounts.
- **Facebook, TikTok and X** don't let apps fetch stream keys, so paste those by hand.

## What's new in 2.2.5: sound in sync

- **Capture card sound is synced automatically.** When your Desktop audio is the capture card's own sound, for example "HDMI (Elgato 4K S)", it's opened together with the card's picture as one device, so both share the card's clock. Before, they were opened separately and drifted apart by however long each took to start. Tools → FFmpeg log confirms the pairing.
- **Fixed:** the picture was re-timed on its own, which could pull it away from its sound.
- **Manual sync offset** for the mic and desktop audio is in Settings → General, from −2000 to +2000 ms. If you hear things before you see them, use a positive number.

## What's new in 2.2.4: capture cards at 60 fps

- **Smart Automatic mode.** CastForge reads the modes your capture card supports and picks the lightest one that covers what you're recording, for example uncompressed 1080p60 when recording 1080p60. That avoids decoding 4K MJPEG on the CPU. The choice is written in Tools → FFmpeg log.
- **When the PC falls behind, Auto-fix tries a lighter capture mode first**, before it lowers your frame rate or resolution.
- **Quality cuts are temporary.** Anything Auto-fix lowers goes back to your settings when you stop recording or streaming.

## What's new in 2.2.3: smoother recordings

- **No more false "overloaded" warnings.** Speed is now measured over the last few seconds. FFmpeg's own figure averages from start-up, so a capture card that takes a few seconds to start made the PC look slow, and Auto-fix then wrongly lowered 60 fps to 30.
- **Hidden capture sources no longer use any CPU.** A hidden Screen, game or webcam isn't captured at all. Showing it again uses ⟳ Apply.
- **Settings windows always show their Save button**, and new setups record at 60 fps.

## What's new in 2.2.1: much faster 8K

- **Scenes are now built at 4K** and only the recording is upscaled to 5K/8K, on the NVIDIA GPU where possible. Sources such as capture cards (4K max) and monitors are 4K or lower, so the 8K file looks the same, with about a quarter of the CPU work.
- **If the NVIDIA GPU upscale isn't available**, auto-fix switches to CPU upscaling by itself.
- **When running far below real time**, auto-fix reacts within about 5 seconds instead of 25.
- **New options in Settings → Recording:** turn GPU upscaling off, or build scenes at full 8K. Building at full 8K only helps with a real 8K screen and a very fast CPU.

## What's new in 2.2: Auto-fix

Auto-fix is on by default. You can turn it off, or turn off its quality and bitrate parts, in Settings → General.

- **When something crashes**, CastForge reads FFmpeg's error, fixes the cause and restarts by itself. A live stream stays connected. It handles:
  - an option this FFmpeg version doesn't accept (it removes it)
  - a capture card or webcam that's busy or unplugged (it leaves that source out so everything else keeps going)
  - a capture card mode that won't start (it switches to Automatic)
  - a mic that's missing
  - DXGI display capture that isn't available (it switches to GDI)
  - a game that isn't running yet
  - a missing image or video file
  - a GPU encoder that fails (it switches to the next working one, and lowers 8K to 4K only if nothing can do 8K)
  - a recording folder that can't be written to

  If the same unknown error keeps repeating, it stops and shows you the message instead of looping.
- **If your PC can't keep up** (encoding speed under 0.93× for about 12 seconds), it lowers quality one step at a time. The order is: a cut instead of a fade at 8K, then recording at 30 fps, then a lower recording resolution, then a lower stream frame rate or resolution.
- **If your upload can't keep up** on every platform at once, it lowers the stream bitrate by 25%.
- **Before you start streaming or recording**, it checks and fixes your setup:
  - devices that are missing or renamed
  - encoders that don't work on your PC
  - 8K on H.264
  - stream URLs pasted into the key box, a missing rtmp://, or stray spaces
  - a bitrate higher than your measured upload
  - low disk space
- **The 🛠 message in the status bar** shows what was fixed. Click it, or use Tools → Auto-fix log, to see the full list. Tools → Check & fix setup runs the check whenever you like.
- **Sources auto-fix left out** (for example, a game that wasn't running) come back when you press ⟳ Apply or start again.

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
