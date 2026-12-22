# Crunchwheel

[**Download Crunchwheel.exe**](https://github.com/ThatPandaBean/crunchwheel/releases/latest/download/Crunchwheel.exe) for Windows (needs FFmpeg, and please read the scam warning below first). Or [use it in your browser](https://crunchwheel.vercel.app), no download needed.

Makes a video or audio file small enough to send. Drop a file, and a wheel opens with sizes you can pick: 10, 25, 50 or 100 MB, or switch the wheel to 25%, 50% or 75% of the original, or choose Custom. Next to it, a size slider shows the target as a % of the original, and you can type any target in MB. Pick MP4 or WebM, mute the sound if you don't need it, and click Shrink. You get a new copy at or under that size. Your original file is never changed.

## Desktop app (use this one)

**Watch out for scams.** Only download Crunchwheel from this GitHub page (github.com/ThatPandaBean/crunchwheel). Copies on other sites, in videos or in messages can be fake or contain malware. The file is unsigned, so Windows may show a SmartScreen warning even for the real one. If you are unsure, skip the .exe and run `crunchwheel.py` from the source here, or use the browser version, which needs no download. Crunchwheel never asks for an account, payment or personal details.

**Heavy compression costs quality.** Under about 20% of the original size, the app shows a quality warning. Shrinking a lot makes video blurry and audio muffled, and you can't get the lost detail back.

![Crunchwheel desktop app: a 38 MB video set to 10 MB on the size wheel](screenshot.png)

<img src="screenshot-web.png" width="460" alt="Crunchwheel in the browser: the same 38 MB video set to 10 MB">

Double-click **Crunchwheel.exe** from the download above. If you cloned this repo instead, double-click **Crunchwheel.bat**, which runs the Python source. Then drop a file on the window (or click the box to choose one). Pick a size on the wheel or drag the slider, then click Shrink.
You can also drop a file straight onto the Crunchwheel.bat icon. Click the middle of the wheel or press Esc to start over. Sizes your file is already under are greyed out, and the panel warns you if a size is too small to stay watchable. Reset puts the size, format and sound back to the defaults.

- **MP4** plays everywhere (audio-only files save as M4A). **WebM** can be a bit smaller, but some phones and apps can't play it.
- **Mute** drops the sound, which leaves more room for a sharper picture at the same size. Muted files get `_muted` in the name.

The smaller copy is saved in your Downloads folder, named like `video_10MB.mp4` (audio becomes `song_10MB.m4a`). If that name is taken it adds `(2)` instead of overwriting. "Show in folder" opens it in File Explorer.

How it works: it reads the length of the file, works out the bitrate that fits the size, and shrinks the picture (1080p, 720p, 480p) when the bitrate gets low. It tries your GPU first for speed, checks the size, and falls back to a two-pass CPU encode if the GPU copy came out too big. If that is still over, it retries once a bit lower. If the target is impossible (like 1 MB for a 2-minute video), it says so.

Command line works too: `python crunchwheel.py "C:\path\video.mov" 10`

"MB" here means 1,000,000 bytes, so the file fits under the limit whichever way an app counts. Windows may show a 10 MB result as about 9.5 MB.

## Browser version

Use https://crunchwheel.vercel.app, or run it on your own PC by double-clicking **Start-Web.bat** (it opens http://localhost:8790; close the black window to stop it).

Everything runs in the browser tab. Nothing is uploaded, and that is checkable: open your browser's Network tab while it runs and you will see no request carrying your file.

When I tested Adobe Express's free video compressor on 11 Dec 2026, it uploaded the whole file to Adobe's cloud storage the moment I picked it, before any compression. Crunchwheel does not do that.

It uses your browser's built-in video encoder (through [Mediabunny](https://mediabunny.dev)), which is usually hardware-accelerated and fast.

In the browser, results come out as a Download button instead of being saved straight to Downloads.

The local launcher is needed because browsers block JavaScript modules on a double-clicked `file://` page.

## What it can't do

- Only video and audio. No images, PDFs or other documents.
- It saves only MP4, M4A (audio) or WebM.
- It can't always reach a small size. Very detailed or grainy video may need a bigger one.
- It can't give back quality lost by shrinking.
- The browser version also can't open files over 2 GB or some formats (AVI and WMV among them), and some browsers can't make very small M4A audio (try WebM).
- The desktop app needs FFmpeg installed and runs on Windows.

## If FFmpeg isn't found

The desktop app needs FFmpeg. If it says FFmpeg isn't installed, open PowerShell and run:

    winget install Gyan.FFmpeg

then close and reopen PowerShell (or restart the PC) and try again. The browser version doesn't need it. It uses your browser's own encoder.

## Files

- `crunchwheel.py`: the desktop app and the size logic
- `Crunchwheel.bat`: launches the desktop app from source
- `test_crunchwheel.py`: shrinks small generated clips and checks the results
- `Crunchwheel.exe`: the same app as one file (not in git; rebuild with `pip install pyinstaller`, then `pyinstaller --onefile --windowed --name Crunchwheel --icon icon.png --add-data "icon.png;." crunchwheel.py`). It still needs FFmpeg installed.
- `icon.png`: the desktop window icon (`web/icon.svg` is the same design)
- `web/index.html`: the browser version (same size logic)
- `web/vendor/mediabunny/`: Mediabunny 1.66 (MPL-2.0), the browser encoder
- `Start-Web.bat`: runs the browser version locally

Pushing to `main` redeploys the site on Vercel automatically.

## License

[PolyForm Noncommercial 1.0.0](LICENSE): free to use, change and share for noncommercial purposes. Mediabunny in `web/vendor/` keeps its own license.
