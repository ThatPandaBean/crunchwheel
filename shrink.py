"""Media Shrinker: make a video or audio file fit under a target size.

Run with no arguments for the window, or:
    python shrink.py FILE MB      (command line)
    python shrink.py FILE         (opens the window with FILE loaded)
"""
import json, os, shutil, subprocess, sys, tempfile, threading, time

PRESETS = [("Discord", 10), ("Email", 25), ("Discord Nitro", 50), ("WhatsApp", 100)]
MB = 1_000_000          # decimal MB: under the limit whichever way an app counts
OVERHEAD = 0.96         # keep 4% for the container and rate-control wobble
MIN_VIDEO_KBPS = 100    # below this even 480p is mush
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# ---------- the size logic (web/index.html has the same plan()) ----------

def plan(duration, target_mb, has_video, height, has_audio=True):
    """Return encode settings, or raise ValueError when the target can't work."""
    total = target_mb * MB * 8 * OVERHEAD / duration / 1000  # kbps for everything
    if not has_video:
        kbps = min(192, int(total))
        if kbps < 32:
            raise ValueError(too_small(duration, 32))
        return {"audio_kbps": kbps}
    audio = 0 if not has_audio else 128 if total >= 1500 else 96 if total >= 700 else 64 if total >= 300 else 48
    video = int(total - audio)
    if video < MIN_VIDEO_KBPS:
        raise ValueError(too_small(duration, MIN_VIDEO_KBPS + audio))
    # short side of the picture: 1080p, then 720p, then 480p as the bitrate drops
    cap = 1080 if video >= 2500 else 720 if video >= 1200 else 480
    return {"video_kbps": video, "audio_kbps": audio, "height": min(cap, height)}


def too_small(duration, min_kbps):
    need = min_kbps * 1000 * duration / 8 / OVERHEAD / MB
    return (f"That target is too small for {duration / 60:.1f} minutes of media. "
            f"It needs at least about {need:.0f} MB to stay watchable.")


# ---------- FFmpeg helpers ----------

def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
                          "-show_streams", path], capture_output=True, text=True,
                         creationflags=NO_WINDOW)
    if out.returncode:
        raise ValueError("FFmpeg can't read this file. Is it a video or audio file?")
    info = json.loads(out.stdout)
    vids = [s for s in info["streams"] if s["codec_type"] == "video"
            and not s.get("disposition", {}).get("attached_pic")]  # skip mp3 cover art
    has_audio = any(s["codec_type"] == "audio" for s in info["streams"])
    duration = float(info["format"].get("duration") or 0)
    if duration <= 0:
        raise ValueError("Couldn't read how long this file is.")
    short_side = min(vids[0]["width"], vids[0]["height"]) if vids else 0
    return duration, bool(vids), short_side, has_audio


_gpu = None
def gpu_encoder():
    """First hardware H.264 encoder that actually opens on this PC, or None."""
    global _gpu
    if _gpu is None:
        _gpu = ""
        for enc in ("h264_nvenc", "h264_qsv", "h264_amf"):
            r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=256x256",
                                "-frames:v", "3", "-c:v", enc, "-f", "null", "-"],
                               capture_output=True, creationflags=NO_WINDOW)
            if r.returncode == 0:
                _gpu = enc
                break
    return _gpu or None


def run_ffmpeg(args, duration, on_progress, lo, hi):
    """Run ffmpeg, reporting progress between lo and hi (0..1)."""
    p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-nostats", "-progress", "pipe:1", *args],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         creationflags=NO_WINDOW)
    err = []
    threading.Thread(target=lambda: err.extend(p.stderr), daemon=True).start()
    for line in p.stdout:
        if line.startswith("out_time_us=") and line[12:].strip().isdigit():
            on_progress(lo + (hi - lo) * min(1, int(line[12:]) / 1e6 / duration))
    if p.wait():
        raise RuntimeError("FFmpeg failed: " + "".join(err[-5:]).strip())


def output_path(src, target_mb, audio_only):
    base, _ = os.path.splitext(src)
    ext = ".m4a" if audio_only else ".mp4"
    out, n = f"{base}_{target_mb:g}MB{ext}", 2
    while os.path.exists(out) or os.path.abspath(out) == os.path.abspath(src):
        out, n = f"{base}_{target_mb:g}MB ({n}){ext}", n + 1   # never overwrite anything
    return out


def encode(src, out, s, duration, enc, on_progress):
    scale = ("scale=w='if(gte(iw,ih),-2,min(iw,{h}))':h='if(gte(iw,ih),min(ih,{h}),-2)'"
             .format(h=s["height"]))
    v, a = s["video_kbps"], s["audio_kbps"]
    rate = ["-b:v", f"{v}k", "-maxrate", f"{int(v * 1.5)}k", "-bufsize", f"{v * 2}k"]
    audio = ["-c:a", "aac", "-b:a", f"{a}k"] if a else ["-an"]
    common = ["-i", src, "-map", "0:v:0", "-map", "0:a:0?", "-vf", scale, "-sn", "-dn"]
    tail = [*audio, "-movflags", "+faststart", out]
    if enc != "libx264":   # GPU: one pass, size checked by the caller
        pix = ["-pix_fmt", "nv12"] if enc == "h264_qsv" else ["-pix_fmt", "yuv420p"]
        run_ffmpeg([*common, "-c:v", enc, *pix, *rate, *tail], duration, on_progress, 0, 1)
        return
    tmp = tempfile.mkdtemp()
    try:
        x264 = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", *rate,
                "-passlogfile", os.path.join(tmp, "pass")]
        run_ffmpeg([*common, *x264, "-pass", "1", "-an", "-f", "null", os.devnull],
                   duration, on_progress, 0, 0.5)
        run_ffmpeg([*common, *x264, "-pass", "2", *tail], duration, on_progress, 0.5, 1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def shrink(src, target_mb, on_progress=lambda f: None, on_status=lambda t: None):
    """Make the smaller copy. Returns (output path or None, message)."""
    size = os.path.getsize(src)
    limit = target_mb * MB
    if size <= limit:
        return None, f"Already small enough ({size / MB:.1f} MB). Nothing to do."
    duration, has_video, height, has_audio = probe(src)
    s = plan(duration, target_mb, has_video, height, has_audio)
    out = output_path(src, target_mb, not has_video)
    t0 = time.time()

    if not has_video:
        on_status(f"Encoding audio at {s['audio_kbps']} kbps...")
        run_ffmpeg(["-i", src, "-map", "0:a:0", "-vn", "-c:a", "aac", "-b:a",
                    f"{s['audio_kbps']}k", out], duration, on_progress, 0, 1)
        attempts = []
    else:
        gpu = gpu_encoder()
        # GPU first for speed, then CPU two-pass, then CPU two-pass a bit lower (the one retry)
        attempts = ([(gpu, s)] if gpu else []) + [("libx264", s), ("libx264", None)]

    for enc, settings in attempts:
        if settings is None:   # retry: aim lower by however much the last try overshot
            over = os.path.getsize(out) / limit
            settings = dict(s, video_kbps=int(s["video_kbps"] / over * 0.95))
        on_progress(0)
        name = "CPU two-pass" if enc == "libx264" else "GPU (" + enc.split("_")[1].upper() + ")"
        on_status(f"Encoding with {name}: {settings['height']}p, "
                  f"{settings['video_kbps']} kbps video...")
        try:
            encode(src, out, settings, duration, enc, on_progress)
        except RuntimeError:
            if enc == "libx264":
                raise
            continue   # GPU choked on this file; the CPU attempt is next
        if os.path.getsize(out) <= limit:
            break
    final = os.path.getsize(out)
    if final > limit:
        os.remove(out)
        return None, f"Couldn't get under {target_mb:g} MB (best try was {final / MB:.1f} MB). Try a bigger target."
    on_progress(1)
    return out, (f"Done in {time.time() - t0:.0f}s. {size / MB:.1f} MB -> {final / MB:.2f} MB "
                 f"(target {target_mb:g} MB).")


# ---------- window ----------

def enable_file_drop(root, callback):
    """Windows drag-and-drop onto a Tk window using only built-in ctypes."""
    import ctypes
    from ctypes import wintypes as w
    user32, shell32 = ctypes.windll.user32, ctypes.windll.shell32
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    user32.CallWindowProcW.restype = LRESULT
    user32.SetWindowLongPtrW.argtypes = [w.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    shell32.DragQueryFileW.argtypes = [w.WPARAM, w.UINT, ctypes.c_wchar_p, w.UINT]
    shell32.DragFinish.argtypes = [w.WPARAM]
    root.update()  # the outer frame window only exists once Tk has shown the window
    hwnd = int(root.wm_frame(), 16)
    shell32.DragAcceptFiles(hwnd, True)

    def proc(h, msg, wp, lp):
        if msg == 0x0233:  # WM_DROPFILES
            files = []
            for i in range(shell32.DragQueryFileW(wp, 0xFFFFFFFF, None, 0)):
                n = shell32.DragQueryFileW(wp, i, None, 0) + 1
                buf = ctypes.create_unicode_buffer(n)
                shell32.DragQueryFileW(wp, i, buf, n)
                files.append(buf.value)
            shell32.DragFinish(wp)
            pending.append(files)  # never touch Tk in here: it runs inside Tk's own event call
            return 0
        return user32.CallWindowProcW(old, h, msg, wp, lp)

    def poll():
        while pending:
            callback(pending.pop(0))
        root.after(150, poll)

    pending = []
    root._drop_proc = WNDPROC(proc)  # keep a reference or Windows calls freed memory
    old = user32.SetWindowLongPtrW(hwnd, -4, ctypes.cast(root._drop_proc, ctypes.c_void_p))
    poll()


def gui(start_file=None):
    import tkinter as tk
    from tkinter import filedialog, ttk
    root = tk.Tk()
    root.title("Media Shrinker")
    root.geometry("560x330")
    state = {"file": None, "out": None, "busy": False}

    drop = tk.Label(root, text="Drop a video or audio file here\n(or click to choose one)",
                    relief="groove", bd=2, height=5, font=("Segoe UI", 11), cursor="hand2")
    drop.pack(fill="x", padx=12, pady=(12, 8))
    btns = tk.Frame(root); btns.pack(pady=4)
    for label, mb in PRESETS:
        tk.Button(btns, text=f"{label}\n{mb} MB", width=11,
                  command=lambda mb=mb: start(mb)).pack(side="left", padx=3)
    custom = tk.Frame(root); custom.pack(pady=6)
    tk.Label(custom, text="Custom size (MB):").pack(side="left")
    mb_box = tk.Entry(custom, width=8); mb_box.pack(side="left", padx=4)
    tk.Button(custom, text="Shrink", command=lambda: start(None)).pack(side="left")
    bar = ttk.Progressbar(root, maximum=1.0); bar.pack(fill="x", padx=12, pady=6)
    status = tk.Label(root, text="", wraplength=530, justify="left"); status.pack(padx=12)
    open_btn = tk.Button(root, text="Open output folder", state="disabled",
                         command=lambda: subprocess.run(["explorer", "/select,", state["out"]]))
    open_btn.pack(pady=6)

    def say(text):
        root.after(0, status.config, {"text": text})

    def pick(path):
        if not state["busy"] and path:
            state["file"] = path
            drop.config(text=f"{os.path.basename(path)}\n{os.path.getsize(path) / MB:.1f} MB")
            status.config(text="Now pick a size.")

    def start(mb):
        if state["busy"]:
            return
        if not state["file"]:
            return status.config(text="Choose a file first.")
        if mb is None:
            try:
                mb = float(mb_box.get())
                assert mb > 0
            except (ValueError, AssertionError):
                return status.config(text="Type a size in MB, like 8 or 15.")
        state["busy"] = True
        open_btn.config(state="disabled")
        bar["value"] = 0

        def work():
            try:
                out, msg = shrink(state["file"], mb, lambda f: root.after(0, bar.config, {"value": f}), say)
            except Exception as e:
                out, msg = None, str(e)
            state["out"], state["busy"] = out, False
            say(msg)
            if out:
                root.after(0, open_btn.config, {"state": "normal"})
        threading.Thread(target=work, daemon=True).start()

    drop.bind("<Button-1>", lambda e: pick(filedialog.askopenfilename()))
    if os.name == "nt":
        enable_file_drop(root, lambda files: pick(files[0]))
    if start_file:
        pick(start_file)
    root.mainloop()


if __name__ == "__main__":
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        sys.exit("FFmpeg isn't installed or isn't on PATH. See README.md.")
    if len(sys.argv) == 3:
        out, msg = shrink(sys.argv[1], float(sys.argv[2]),
                          lambda f: print(f"\r{f:5.0%}", end="", flush=True), print)
        print("\n" + msg + (f"\nSaved: {out}" if out else ""))
    else:
        gui(sys.argv[1] if len(sys.argv) == 2 else None)
