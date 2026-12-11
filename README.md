# Media Shrinker

Makes a video or audio file small enough to send. Pick a size (Discord 10 MB, Email 25 MB, Discord Nitro 50 MB, WhatsApp 100 MB, or any number) and it makes a new copy that lands at or under that size. Your original file is never changed.

## Desktop app (use this one)

Double-click **Shrink.bat**. Drop a file on the window (or click the box to choose one), then click a size.
You can also drop a file straight onto the Shrink.bat icon.

The smaller copy is saved next to the original, named like `video_10MB.mp4` (audio becomes `song_10MB.m4a`). If that name is taken it adds `(2)` instead of overwriting. "Open output folder" shows it in File Explorer.

How it works: it reads the length of the file, works out the bitrate that fits the size, and shrinks the picture (1080p, 720p, 480p) when the bitrate gets low. It tries your GPU first for speed, checks the size, and falls back to a two-pass CPU encode if the GPU copy came out too big. If that is still over, it retries once a bit lower. If the target is impossible (like 1 MB for a 2-minute video), it says so.

Command line works too: `python shrink.py "C:\path\video.mov" 10`

"MB" here means 1,000,000 bytes, so the file fits under the limit whichever way an app counts. Windows may show a 10 MB result as about 9.5 MB.

## Browser version

Double-click **Start-Web.bat**. It opens http://localhost:8790. Close the black window to stop it.
Everything runs in the browser tab. Nothing is uploaded. It is much slower than the desktop app and can't open files over 2 GB (a WebAssembly limit). Results come out as a Download button instead of being saved next to the original.

It needs that little local server because browsers block ffmpeg.wasm on a double-clicked `file://` page. To put it online instead, upload the `web` folder as-is to GitHub Pages or Vercel (delete `web/_test` first). It still runs entirely in each visitor's browser.

## If FFmpeg isn't found

The desktop app needs FFmpeg. If it says FFmpeg isn't installed, open PowerShell and run:

    winget install Gyan.FFmpeg

then close and reopen PowerShell (or restart the PC) and try again. The browser version doesn't need it. It carries its own copy in `web/vendor`.

## Files

- `shrink.py`: the desktop app and the size logic
- `Shrink.bat`: launches the desktop app
- `web/index.html`: the browser version (same size logic)
- `web/vendor/`: ffmpeg.wasm 0.12 (GPL), so the page works offline
- `Start-Web.bat`: runs the browser version locally
