# Crunchwheel

Makes a video or audio file small enough to send. Drop a file, and a wheel opens with sizes: Discord 10 MB, Email 25 MB, Discord Nitro 50 MB, WhatsApp 100 MB, or Custom. Click one and you get a new copy at or under that size. Your original file is never changed.

Try it in your browser: https://crunchwheel.vercel.app

The wheel design is inspired by [Swivel](https://github.com/jonathanlotan/Swivel), an open-source file converter for the Mac.

## Desktop app (use this one)

Double-click **Crunchwheel.bat**, then drop a file on the window (or click the box to choose one) and pick a size on the wheel.
You can also drop a file straight onto the Crunchwheel.bat icon. Click the middle of the wheel or press Esc to cancel. Sizes your file is already under are greyed out.

The smaller copy is saved next to the original, named like `video_10MB.mp4` (audio becomes `song_10MB.m4a`). If that name is taken it adds `(2)` instead of overwriting. "Show in folder" opens it in File Explorer.

How it works: it reads the length of the file, works out the bitrate that fits the size, and shrinks the picture (1080p, 720p, 480p) when the bitrate gets low. It tries your GPU first for speed, checks the size, and falls back to a two-pass CPU encode if the GPU copy came out too big. If that is still over, it retries once a bit lower. If the target is impossible (like 1 MB for a 2-minute video), it says so.

Command line works too: `python crunchwheel.py "C:\path\video.mov" 10`

"MB" here means 1,000,000 bytes, so the file fits under the limit whichever way an app counts. Windows may show a 10 MB result as about 9.5 MB.

## Browser version

Use https://crunchwheel.vercel.app, or run it on your own PC by double-clicking **Start-Web.bat** (it opens http://localhost:8790; close the black window to stop it).
Everything runs in the browser tab. Nothing is uploaded. It is much slower than the desktop app and can't open files over 2 GB (a WebAssembly limit). Results come out as a Download button instead of being saved next to the original.

The local launcher is needed because browsers block ffmpeg.wasm on a double-clicked `file://` page.

## If FFmpeg isn't found

The desktop app needs FFmpeg. If it says FFmpeg isn't installed, open PowerShell and run:

    winget install Gyan.FFmpeg

then close and reopen PowerShell (or restart the PC) and try again. The browser version doesn't need it. It carries its own copy in `web/vendor`.

## Files

- `crunchwheel.py`: the desktop app and the size logic
- `Crunchwheel.bat`: launches the desktop app
- `icon.png`: the desktop window icon (`web/icon.svg` is the same design)
- `web/index.html`: the browser version (same size logic)
- `web/vendor/`: ffmpeg.wasm 0.12 (GPL), so the page works offline
- `Start-Web.bat`: runs the browser version locally

Pushing to `main` redeploys the site on Vercel automatically.
