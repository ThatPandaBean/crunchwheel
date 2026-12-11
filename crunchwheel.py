"""Crunchwheel: make a video or audio file fit under a target size.

Run with no arguments for the window, or:
    python crunchwheel.py FILE MB      (command line)
    python crunchwheel.py FILE         (opens the window with FILE loaded)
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


BG, HUB, SLICE, OFF, LINE = "#120f1c", "#1b1729", "#262038", "#1d1a2b", "#3a3352"
TEXT, MUTED, ACCENT, GREEN = "#f2f0f7", "#a39fb4", "#0a84ff", "#30d158"


def _mix(a, b, t):
    """Blend two #rrggbb colours (Tk has no transparency)."""
    pa, pb = [int(a[i:i + 2], 16) for i in (1, 3, 5)], [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(pa, pb))


def gui(start_file=None):
    import math
    import tkinter as tk
    from tkinter import filedialog
    W, H, CX, CY, R, r = 520, 660, 260, 340, 190, 80
    root = tk.Tk()
    root.title("Crunchwheel")
    root.configure(bg=BG)
    root.resizable(False, False)
    cv = tk.Canvas(root, width=W, height=H, bg=BG, highlightthickness=0)
    cv.pack()
    icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.png")
    icon = tk.PhotoImage(file=icon_path) if os.path.exists(icon_path) else None
    if icon:
        root.iconphoto(True, icon)

    # soft coloured glows behind everything (stacked circles fading into the background)
    for x, y, rad, col in ((40, 620, 300, "#3a2a7a"), (500, 560, 260, "#5a1f4c"), (400, 20, 240, "#14305e")):
        for k in range(14, 0, -1):
            rr = rad * k / 14
            cv.create_oval(x - rr, y - rr, x + rr, y + rr, outline="", fill=_mix(BG, col, 0.5 * (1 - k / 14) ** 1.4))
    if icon:
        small = icon.subsample(2)
        cv.create_image(36, 46, image=small)
        cv.small_icon = small
    cv.create_text(74, 34, text="Crunchwheel", anchor="w", fill=TEXT, font=("Segoe UI Semibold", 19))
    cv.create_text(75, 60, text="Drop a video or audio file, pick a size, send it.", anchor="w",
                   fill=MUTED, font=("Segoe UI", 10))

    bar = tk.Frame(cv, bg=HUB, padx=6, pady=5)
    cv.create_window(CX, 610, window=bar)
    st = {"file": None, "busy": False, "mode": "idle", "ring": None, "pct": None, "entry": None}

    def set_bar(text, buttons=()):
        for wdg in bar.winfo_children():
            wdg.destroy()
        if text:
            tk.Label(bar, text=text, bg=HUB, fg=TEXT, font=("Segoe UI", 10), padx=8,
                     wraplength=380, justify="center").pack(side="left")
        for label, fn, primary in buttons:
            tk.Button(bar, text=label, command=fn, relief="flat", bd=0, cursor="hand2", padx=12, pady=4,
                      font=("Segoe UI Semibold", 10), fg="white" if primary else TEXT,
                      bg=ACCENT if primary else "#2c2740", activebackground="#3b9bff" if primary else "#3a3352",
                      activeforeground="white").pack(side="left", padx=3)

    def pt(rad, deg):   # deg: 0 = top, clockwise
        a = math.radians(deg - 90)
        return CX + rad * math.cos(a), CY + rad * math.sin(a)

    def render():
        cv.delete("dyn")
        if st["entry"]:
            st["entry"].destroy()
            st["entry"] = None
        mode, f = st["mode"], st["file"]
        if mode == "idle":
            x0, y0, x1, y1 = 40, 150, W - 40, 520
            cv.create_rectangle(x0, y0, x1, y1, fill=HUB, outline=_mix(HUB, TEXT, .3), dash=(6, 4), tags=("dyn", "drop"))
            cv.create_text(CX, 300, text="⬇", fill=ACCENT, font=("Segoe UI", 34), tags=("dyn", "drop"))
            cv.create_text(CX, 360, text="Drop a video or audio file", fill=TEXT,
                           font=("Segoe UI Semibold", 14), tags=("dyn", "drop"))
            cv.create_text(CX, 388, text="or click to choose one", fill=MUTED, font=("Segoe UI", 10), tags=("dyn", "drop"))
            cv.tag_bind("drop", "<Button-1>", lambda e: choose(filedialog.askopenfilename()))
            return
        size = os.path.getsize(f)
        dim = mode in ("busy", "done")
        cv.create_oval(CX - R - 6, CY - R - 6, CX + R + 6, CY + R + 6, fill=_mix(BG, HUB, .8), outline=LINE, tags="dyn")
        slices = [(n, mb) for n, mb in PRESETS] + [("Custom", None)]
        step = 360 / len(slices)
        for i, (name, mb) in enumerate(slices):
            off = mb is not None and size <= mb * MB
            tag = f"s{i}"
            base = _mix(OFF, BG, .3) if dim else OFF if off else SLICE
            # Tk arcs: degrees anticlockwise from 3 o'clock
            cv.create_arc(CX - R, CY - R, CX + R, CY + R, start=90 - (i * step + step / 2), extent=step,
                          style="pieslice", fill=base, outline=LINE, width=1, tags=("dyn", tag, tag + "bg"))
            lx, ly = pt((R + r) / 2 + 6, i * step)
            faint = _mix(TEXT, BG, .6) if dim or off else TEXT
            cv.create_text(lx, ly - 9, text=name, fill=faint, font=("Segoe UI Semibold", 11), tags=("dyn", tag))
            sub = "already under" if off else f"{mb:g} MB" if mb else "any size"
            cv.create_text(lx, ly + 10, text=sub, fill=_mix(MUTED, BG, .5) if dim or off else MUTED,
                           font=("Segoe UI", 9), tags=("dyn", tag, tag + "sub"))
            if not (off or dim):
                cv.tag_bind(tag, "<Enter>", lambda e, t=tag: (cv.itemconfigure(t + "bg", fill=ACCENT),
                                                              cv.itemconfigure(t + "sub", fill="#e6f0ff"), cv.config(cursor="hand2")))
                cv.tag_bind(tag, "<Leave>", lambda e, t=tag: (cv.itemconfigure(t + "bg", fill=SLICE),
                                                              cv.itemconfigure(t + "sub", fill=MUTED), cv.config(cursor="")))
                cv.tag_bind(tag, "<Button-1>", lambda e, mb=mb: start(mb) if mb else ask_custom())
            else:
                for ev in ("<Enter>", "<Leave>", "<Button-1>"):
                    cv.tag_unbind(tag, ev)
        cv.create_oval(CX - r, CY - r, CX + r, CY + r, fill=HUB, outline=LINE, tags=("dyn", "hub"))
        if dim:
            cv.create_oval(CX - r + 8, CY - r + 8, CX + r - 8, CY + r - 8, outline="#2a2540", width=5, tags="dyn")
            st["ring"] = cv.create_arc(CX - r + 8, CY - r + 8, CX + r - 8, CY + r - 8, start=90, extent=0,
                                       style="arc", outline=GREEN if mode == "done" else ACCENT, width=5, tags="dyn")
        cv.tag_bind("hub", "<Button-1>", lambda e: reset() if not st["busy"] and st["mode"] != "custom" else None)

    def hub(lines):
        """lines: (text, colour, font) top to bottom, centred in the hub."""
        cv.delete("hubtext")
        total = sum(fnt[1] * 1.9 for _, _, fnt in lines)
        y = CY - total / 2
        ids = []
        for text, col, fnt in lines:
            y += fnt[1] * 0.95
            ids.append(cv.create_text(CX, y, text=text, fill=col, font=fnt, width=2 * r - 26,
                                      justify="center", tags=("dyn", "hubtext", "hub")))
            y += fnt[1] * 0.95
        return ids

    def progress(f):
        if st["ring"]:
            cv.itemconfigure(st["ring"], extent=-359.9 * max(0, min(1, f)))
        if st["pct"]:
            cv.itemconfigure(st["pct"], text=f"{round(f * 100)}%")

    def short(name, n=34):
        return name if len(name) <= n else name[:n - 1] + "…"

    def reset():
        st.update(file=None, mode="idle", pct=None, ring=None)
        render()
        set_bar("")

    def choose(path):
        if st["busy"] or not path:
            return
        st.update(file=path, mode="pick", pct=None, ring=None)
        render()
        size = os.path.getsize(path)
        hub([("SHRINK TO", MUTED, ("Segoe UI", 8)), (short(os.path.basename(path)), TEXT, ("Segoe UI Semibold", 10)),
             (f"{size / MB:.1f} MB", MUTED, ("Segoe UI", 9))])
        any_on = any(size > mb * MB for _, mb in PRESETS)
        set_bar("Pick a size. Click the middle to cancel." if any_on
                else "Already under every preset. Use Custom for a smaller size.")

    def ask_custom():
        st["mode"] = "custom"
        hub([("SIZE IN MB", MUTED, ("Segoe UI", 8))])
        e = tk.Entry(cv, width=7, justify="center", font=("Segoe UI Semibold", 13), bg="#2a2540", fg=TEXT,
                     insertbackground=TEXT, relief="flat", highlightthickness=1, highlightcolor=ACCENT,
                     highlightbackground=LINE)
        cv.create_window(CX, CY + 12, window=e, tags="dyn")
        st["entry"] = e
        e.focus_set()

        def go(_=None):
            try:
                mb = float(e.get())
                assert mb > 0
            except (ValueError, AssertionError):
                return set_bar("Type a size in MB, like 8 or 15.", [("Back", lambda: choose(st["file"]), False)])
            start(mb)
        e.bind("<Return>", go)
        set_bar("Type a size and press Enter.", [("Shrink", go, True), ("Back", lambda: choose(st["file"]), False)])

    def start(mb):
        if st["busy"] or not st["file"]:
            return
        src = st["file"]
        if os.path.getsize(src) <= mb * MB:
            return set_bar(f"Already under {mb:g} MB. Nothing to do.", [("Back", lambda: choose(src), False)])
        st.update(busy=True, mode="busy")
        render()
        st["pct"] = hub([(f"TO {mb:g} MB", MUTED, ("Segoe UI", 8)), ("0%", TEXT, ("Segoe UI Semibold", 20))])[1]
        set_bar("Starting...")

        def say(text):
            root.after(0, lambda: set_bar(text))

        def work():
            try:
                out, msg = shrink(src, mb, lambda f: root.after(0, progress, f), say)
            except Exception as ex:
                out, msg = None, str(ex)
            root.after(0, finish, src, out, msg)
        threading.Thread(target=work, daemon=True).start()

    def finish(src, out, msg):
        st["busy"] = False
        if out:
            st.update(mode="done", pct=None)
            render()
            progress(1)
            hub([("DONE", MUTED, ("Segoe UI", 8)), (f"{os.path.getsize(out) / MB:.2f} MB", TEXT, ("Segoe UI Semibold", 18)),
                 (f"was {os.path.getsize(src) / MB:.1f} MB", MUTED, ("Segoe UI", 9))])
            set_bar(msg.split(". ")[0] + ".", [
                ("Show in folder", lambda: subprocess.run(["explorer", "/select,", out]), True),
                ("Shrink another", reset, False)])
        else:
            choose(src)   # back to the wheel, with the reason why
            set_bar(msg, [("Choose another file", reset, False)])

    root.bind("<Escape>", lambda e: reset() if not st["busy"] and st["file"] else None)
    if os.name == "nt":
        enable_file_drop(root, lambda files: choose(files[0]))   # also shows the window, so the frame exists
        import ctypes   # dark title bar on Windows 10/11 (attribute 20 = use immersive dark mode)
        on = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(root.wm_frame(), 16)), 20,
                                                   ctypes.byref(on), ctypes.sizeof(on))
    render()
    if start_file:
        choose(start_file)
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
