"""Crunchwheel: make a video or audio file fit under a target size.

Run with no arguments for the window, or:
    python crunchwheel.py FILE MB      (command line)
    python crunchwheel.py FILE         (opens the window with FILE loaded)
"""
import json, os, shutil, subprocess, sys, tempfile, threading, time

PRESETS = {"mb": [10, 25, 50, 100], "pct": [25, 50, 75]}   # wheel slices: sizes in MB, or % of the original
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


def min_mb(duration, min_kbps):
    return min_kbps * 1000 * duration / 8 / OVERHEAD / MB


def smallest_mb(duration, has_video, has_audio):
    """The smallest target plan() accepts, for the slider's lower end."""
    return min_mb(duration, MIN_VIDEO_KBPS + (48 if has_audio else 0) if has_video else 32)


def too_small(duration, min_kbps):
    return (f"That target is too small for {duration / 60:.1f} minutes of media. "
            f"It needs at least about {min_mb(duration, min_kbps):.1f} MB to stay watchable.")


# ---------- FFmpeg helpers ----------

def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
                          "-show_streams", path], capture_output=True, encoding="utf-8", errors="replace",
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


_gpu = {}
def gpu_encoder(codec="h264"):
    """First hardware encoder for codec ("h264" or "vp9") that actually opens on this PC, or None."""
    if codec not in _gpu:
        _gpu[codec] = None
        for enc in (f"{codec}_nvenc", f"{codec}_qsv", f"{codec}_amf"):
            r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=256x256",
                                "-frames:v", "3", "-pix_fmt", "nv12", "-c:v", enc, "-f", "null", "-"],
                               capture_output=True, creationflags=NO_WINDOW)
            if r.returncode == 0:
                _gpu[codec] = enc
                break
    return _gpu[codec]


def run_ffmpeg(args, duration, on_progress, lo, hi):
    """Run ffmpeg, reporting progress between lo and hi (0..1)."""
    p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-nostats", "-progress", "pipe:1", *args],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                         creationflags=NO_WINDOW)
    err = []
    threading.Thread(target=lambda: err.extend(p.stderr), daemon=True).start()
    for line in p.stdout:
        if line.startswith("out_time_us=") and line[12:].strip().isdigit():
            on_progress(lo + (hi - lo) * min(1, int(line[12:]) / 1e6 / duration))
    if p.wait():
        raise RuntimeError("FFmpeg failed: " + "".join(err[-5:]).strip())


def downloads_dir():
    path = os.path.join(os.path.expanduser("~"), "Downloads")
    if os.name == "nt":
        import winreg   # Windows lets people move Downloads; this is where it really is
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                path = os.path.expandvars(winreg.QueryValueEx(k, "{374DE290-123F-4565-9164-39C4925E467B}")[0])
        except OSError:
            pass
    os.makedirs(path, exist_ok=True)
    return path


def output_path(src, target_mb, ext, tag=""):
    base = os.path.join(downloads_dir(), os.path.splitext(os.path.basename(src))[0])
    out, n = f"{base}_{target_mb:g}MB{tag}{ext}", 2
    while os.path.exists(out) or os.path.abspath(out) == os.path.abspath(src):
        out, n = f"{base}_{target_mb:g}MB{tag} ({n}){ext}", n + 1   # never overwrite anything
    return out


def encode(src, out, s, duration, enc, on_progress):
    # both sides even: the encoders refuse odd sizes
    scale = ("scale=w='if(gte(iw,ih),-2,trunc(min(iw,{h})/2)*2)':h='if(gte(iw,ih),trunc(min(ih,{h})/2)*2,-2)'"
             .format(h=s["height"]))
    v, a = s["video_kbps"], s["audio_kbps"]
    rate = ["-b:v", f"{v}k", "-maxrate", f"{int(v * 1.5)}k", "-bufsize", f"{v * 2}k"]
    webm = "vp9" in enc
    audio = ["-map", "0:a:0?", "-c:a", "libopus" if webm else "aac", "-b:a", f"{a}k"] if a else ["-an"]
    common = ["-i", src, "-map", "0:v:0", "-vf", scale, "-sn", "-dn"]
    tail = [*audio, *([] if webm else ["-movflags", "+faststart"]), out]
    if enc not in ("libx264", "libvpx-vp9"):   # GPU: one pass, size checked by the caller
        pix = ["-pix_fmt", "nv12"] if enc.endswith("_qsv") else ["-pix_fmt", "yuv420p"]
        args = [*common, "-c:v", enc, *pix, *rate, *tail]
        try:   # let the GPU decode the input too (about 2.5x faster on a 1080p file here); falls back if it can't
            run_ffmpeg(["-hwaccel", "auto", *args], duration, on_progress, 0, 1)
        except RuntimeError:
            run_ffmpeg(args, duration, on_progress, 0, 1)
        return
    tmp = tempfile.mkdtemp()
    try:
        codec = (["-c:v", "libvpx-vp9", "-deadline", "good", "-cpu-used", "5", "-row-mt", "1"] if webm
                 else ["-c:v", "libx264", "-preset", "veryfast"])
        two = [*codec, "-pix_fmt", "yuv420p", *rate, "-passlogfile", os.path.join(tmp, "pass")]
        run_ffmpeg([*common, *two, "-pass", "1", "-an", "-f", "null", os.devnull],
                   duration, on_progress, 0, 0.5)
        run_ffmpeg([*common, *two, "-pass", "2", *tail], duration, on_progress, 0.5, 1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def shrink(src, target_mb, on_progress=lambda f: None, on_status=lambda t: None, fmt="mp4", mute=False):
    """Make the smaller copy. fmt is "mp4" or "webm". Returns (output path or None, message)."""
    size = os.path.getsize(src)
    limit = target_mb * MB
    if size <= limit and not mute:
        return None, f"Already small enough ({size / MB:.1f} MB). Nothing to do."
    duration, has_video, height, has_audio = probe(src)
    if mute and not has_video:
        return None, "This is an audio file, so muting it would leave nothing."
    s = plan(duration, target_mb, has_video, height, has_audio and not mute)
    webm = fmt == "webm"
    out = output_path(src, target_mb, ".webm" if webm else ".mp4" if has_video else ".m4a", "_muted" if mute else "")
    t0 = time.time()

    try:
        if not has_video:
            on_status(f"Encoding audio at {s['audio_kbps']} kbps...")
            run_ffmpeg(["-i", src, "-map", "0:a:0", "-vn", "-c:a", "libopus" if webm else "aac", "-b:a",
                        f"{s['audio_kbps']}k", out], duration, on_progress, 0, 1)
            attempts = []
        else:
            gpu, cpu = (gpu_encoder("vp9"), "libvpx-vp9") if webm else (gpu_encoder("h264"), "libx264")
            # GPU first for speed, one quick GPU retry if it overshot, then CPU two-pass, then one CPU retry
            attempts = ([(gpu, s), (gpu, None)] if gpu else []) + [(cpu, s), (cpu, None)]
        last = None   # size of the last attempt that finished

        for enc, settings in attempts:
            if settings is None:   # retry: aim lower by however much the last try overshot
                if last is None:
                    continue
                settings = dict(s, video_kbps=int(s["video_kbps"] / (last / limit) * 0.95))
            on_progress(0)
            cpu = enc in ("libx264", "libvpx-vp9")
            name = "CPU two-pass" if cpu else "GPU (" + enc.split("_")[1].upper() + ")"
            on_status(f"Encoding with {name}: {settings['height']}p, "
                      f"{settings['video_kbps']} kbps video...")
            try:
                encode(src, out, settings, duration, enc, on_progress)
            except RuntimeError:
                if cpu:
                    raise
                continue   # GPU choked on this file; the CPU attempt is next
            last = os.path.getsize(out)
            if last <= limit:
                break
    except Exception:   # don't leave a broken file in Downloads
        if os.path.exists(out):
            os.remove(out)
        raise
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
        root.after(150, poll)   # first, so one bad file can't stop later drops
        while pending:
            callback(pending.pop(0))

    pending = []
    root._drop_proc = WNDPROC(proc)  # keep a reference or Windows calls freed memory
    old = user32.SetWindowLongPtrW(hwnd, -4, ctypes.cast(root._drop_proc, ctypes.c_void_p))
    poll()


BG, HUB, SLICE, OFF, LINE = "#120f1c", "#1b1729", "#262038", "#1d1a2b", "#3a3352"
PANEL, FIELD = "#1d1930", "#2a2540"
TEXT, MUTED, ACCENT, STRONG, GREEN, WARN = "#f2f0f7", "#a39fb4", "#0a84ff", "#0066d6", "#30d158", "#ffb4a8"


def _mix(a, b, t):
    """Blend two #rrggbb colours (Tk has no transparency)."""
    pa, pb = [int(a[i:i + 2], 16) for i in (1, 3, 5)], [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(pa, pb))


def _widgets(z=1):
    """Rounded buttons and a two-option switch, drawn on canvases (Tk's own buttons are square)."""
    import tkinter as tk
    import tkinter.font as tkfont

    class Pill(tk.Canvas):
        def __init__(self, parent, text, fn, primary=False, fill=FIELD, minw=0, h=34):
            minw, h = round(minw * z), round(h * z)
            tk.Canvas.__init__(self, parent, bg=parent["bg"], highlightthickness=0, bd=0, cursor="hand2", takefocus=1)
            self.fn, self.primary, self._fill, self._text, self._state = fn, primary, fill, text, "normal"
            self._hot, self.minw, self.h = False, minw, h
            self.font = tkfont.Font(family="Segoe UI Semibold", size=10)
            self.bind("<Enter>", lambda e: self._set_hot(True))
            self.bind("<Leave>", lambda e: self._set_hot(False))
            self.bind("<ButtonRelease-1>", lambda e: self._click() if 0 <= e.x < self.winfo_width() and 0 <= e.y < self.h else None)
            self.bind("<Return>", lambda e: self._click())
            self.bind("<space>", lambda e: self._click())
            self.draw()

        def _set_hot(self, on):
            self._hot = on and self._state == "normal"
            self.draw()

        def _click(self):
            if self._state == "normal" and self.fn:
                self.fn()

        invoke = _click

        def draw(self):
            w = max(self.minw, self.font.measure(self._text) + round(36 * z))
            tk.Canvas.configure(self, width=w, height=self.h)
            self.delete("all")
            off = self._state != "normal"
            fill = STRONG if self.primary and self._fill == FIELD else self._fill
            if self._hot:
                fill = "#0057b8" if self.primary else _mix(fill, "#ffffff", .10)
            if off:
                fill = _mix(fill, self["bg"], .55)
            hh = self.h - 2   # a true pill: two end caps and a bar between them
            self.create_oval(1, 1, 1 + hh, 1 + hh, fill=fill, outline="")
            self.create_oval(w - 1 - hh, 1, w - 1, 1 + hh, fill=fill, outline="")
            self.create_rectangle(1 + hh / 2, 1, w - 1 - hh / 2, 1 + hh, fill=fill, outline="")
            self.create_text(w / 2, self.h / 2, text=self._text, font=self.font,
                             fill=_mix(TEXT, self["bg"], .55) if off else "white" if self.primary else TEXT)

        def configure(self, cnf=None, **kw):
            kw = {**(cnf or {}), **kw}
            for key, attr in (("text", "_text"), ("bg", "_fill"), ("state", "_state")):
                if key in kw:
                    setattr(self, attr, kw.pop(key))
            if kw:
                tk.Canvas.configure(self, **kw)
            self._hot = self._hot and self._state == "normal"
            self.draw()

        config = configure

        def __getitem__(self, key):
            return self._state if key == "state" else tk.Canvas.__getitem__(self, key)

    class Seg(tk.Frame):
        """Two (or more) side-by-side choices; the chosen one is filled."""
        def __init__(self, parent, options, command, width):
            tk.Frame.__init__(self, parent, bg=parent["bg"])
            self.command, self.value, self.btns = command, options[0][1], {}
            for label, value in options:
                b = Pill(self, label, lambda v=value: self._pick(v), minw=width // len(options) - 4)
                b.pack(side="left", padx=(0, round(4 * z)))
                self.btns[value] = b
            self.select(self.value)

        def _pick(self, v):
            self.select(v)
            self.command(v)

        def select(self, v):
            self.value = v
            for k, b in self.btns.items():
                b.config(bg=_mix(FIELD, ACCENT, .5) if k == v else FIELD)

        def configure(self, cnf=None, **kw):
            if "state" in kw:
                for b in self.btns.values():
                    b.config(state=kw["state"])

        config = configure

    return Pill, Seg


def _build(root, cv, z, ox, oy, icon, st):
    """Draw the whole window at zoom z, with the 900x580 layout offset by (ox, oy) to sit centred."""
    import math
    import tkinter as tk
    from tkinter import filedialog
    Pill, Seg = _widgets(z)
    W, H = 900, 580
    CX, CY, R, r = 250, 330, 185, 76          # the wheel, left side
    PX, PY, PW = 480, 120, 390                # the panel, right side

    def px(v):
        return round(v * z)

    def box(rad):   # bounding box of a circle around the wheel's centre
        return px(CX - rad), px(CY - rad), px(CX + rad), px(CY + rad)

    # soft coloured glows behind everything (stacked circles fading into the background)
    for x, y, rad, col in ((40, 560, 300, "#3a2a7a"), (860, 520, 280, "#5a1f4c"), (620, 20, 260, "#14305e")):
        x, y = px(x), px(y)
        x += -ox if x < px(W / 2) else ox   # keep the glows in the window's corners
        y += -oy if y < px(H / 2) else oy
        for k in range(14, 0, -1):
            rr = px(rad) * k / 14
            cv.create_oval(x - rr, y - rr, x + rr, y + rr, outline="", fill=_mix(BG, col, 0.5 * (1 - k / 14) ** 1.4))
    if icon:
        small = icon.zoom(max(1, round(4 * z))).subsample(8)
        cv.create_image(px(36), px(46), image=small)
        cv.small_icon = small
    cv.create_text(px(74), px(34), text="Crunchwheel", anchor="w", fill=TEXT, font=("Segoe UI Semibold", 19))
    cv.create_text(px(75), px(60), text="Drop a video or audio file, pick a size, send it.", anchor="w",
                   fill=MUTED, font=("Segoe UI", 10))

    F, FB, FS = ("Segoe UI", 10), ("Segoe UI Semibold", 10), ("Segoe UI", 9)

    def button(parent, text, fn, primary=False, bg=None):
        return Pill(parent, text, fn, primary, bg or FIELD)

    # ---------- the panel (right) ----------
    panel = tk.Frame(cv, bg=PANEL, padx=px(18), pady=px(14), highlightthickness=1, highlightbackground=LINE)
    panel_id = cv.create_window(px(PX), px(PY), window=panel, anchor="nw", width=px(PW))
    tk.Label(panel, text="File format", bg=PANEL, fg=MUTED, font=FS).pack(anchor="w")
    fmt_menu = Seg(panel, [("MP4", "mp4"), ("WebM", "webm")], lambda v: set_fmt(v), PW - 36)
    fmt_menu.pack(anchor="w", pady=(px(6), px(4)))
    rec = tk.Label(panel, text="", bg=PANEL, fg="#c3b8ff", font=FS, anchor="w")
    rec.pack(fill="x")

    row = tk.Frame(panel, bg=PANEL); row.pack(fill="x", pady=(px(12), 0))
    tk.Label(row, text="Size", bg=PANEL, fg=MUTED, font=FS).pack(side="left")
    pct_lbl = tk.Label(row, text="", bg=PANEL, fg=TEXT, font=("Segoe UI Semibold", 11)); pct_lbl.pack(side="right")

    SW, SH = px(PW - 36), px(34)   # slider: drawn by hand so it matches the dark look
    slider = tk.Canvas(panel, width=SW, height=SH, bg=PANEL, highlightthickness=0, takefocus=1, cursor="hand2")
    slider.pack(fill="x", pady=(px(2), px(4)))
    sl = {"pct": 50.0}

    def draw_slider():
        slider.delete("all")
        x, y = px(12) + (SW - px(24)) * sl["pct"] / 100, SH / 2
        slider.create_line(px(12), y, SW - px(12), y, fill=_mix(PANEL, "#ffffff", .14), width=px(6), capstyle="round")
        slider.create_line(px(12), y, x, y, fill=ACCENT, width=px(6), capstyle="round")
        for rad, t in ((px(15), .16), (px(12), .30)):   # soft glow
            slider.create_oval(x - rad, y - rad, x + rad, y + rad, fill=_mix(PANEL, ACCENT, t), outline="")
        slider.create_oval(x - px(9), y - px(9), x + px(9), y + px(9), fill="white", outline="")

    def slide_to(at):
        if st["busy"] or not st["file"]:
            return
        sl["pct"] = max(0.1, min(100, (at - px(12)) / (SW - px(24)) * 100))
        set_entry(sl["pct"] / 100 * os.path.getsize(st["file"]) / MB)
    slider.bind("<Button-1>", lambda e: (slider.focus_set(), slide_to(e.x)))
    slider.bind("<B1-Motion>", lambda e: slide_to(e.x))
    slider.bind("<Left>", lambda e: slide_to(px(12) + (SW - px(24)) * (sl["pct"] - 1) / 100))
    slider.bind("<Right>", lambda e: slide_to(px(12) + (SW - px(24)) * (sl["pct"] + 1) / 100))

    row2 = tk.Frame(panel, bg=PANEL); row2.pack(fill="x")
    facts = tk.Frame(row2, bg=PANEL); facts.pack(side="left")
    orig_lbl = tk.Label(facts, text="", bg=PANEL, fg=TEXT, font=F, anchor="w"); orig_lbl.pack(anchor="w")
    trow = tk.Frame(facts, bg=PANEL); trow.pack(anchor="w", pady=(px(2), 0))
    tk.Label(trow, text="Target size:", bg=PANEL, fg=TEXT, font=FB).pack(side="left")
    target_var = tk.StringVar()
    target = tk.Entry(trow, textvariable=target_var, width=7, justify="right", font=FB, bg=FIELD, fg=TEXT,
                      insertbackground=TEXT, relief="flat", highlightthickness=1, highlightcolor=ACCENT,
                      highlightbackground=LINE, disabledbackground=FIELD)
    target.pack(side="left", padx=px(6), ipady=px(2))
    tk.Label(trow, text="MB", bg=PANEL, fg=TEXT, font=FB).pack(side="left")
    reset_btn = button(row2, "↺ Reset", lambda: reset_controls())
    reset_btn.pack(side="right")
    hint = tk.Label(panel, text="", bg=PANEL, fg=WARN, font=FS, anchor="w", justify="left", wraplength=px(PW - 40))
    hint.pack(fill="x", pady=(px(8), 0))
    tk.Frame(panel, bg=LINE, height=1).pack(fill="x", pady=px(10))
    row3 = tk.Frame(panel, bg=PANEL); row3.pack(fill="x")
    mute_btn = button(row3, "🔊 Sound on", lambda: toggle_mute())
    mute_btn.pack(side="left")
    go_btn = button(row3, "Shrink", lambda: start(), primary=True)
    go_btn.pack(side="right")

    bar = tk.Frame(cv, bg=HUB, padx=px(6), pady=px(5))
    cv.create_window(px(W / 2), px(553), window=bar)

    def set_bar(text, buttons=()):
        for wdg in bar.winfo_children():
            wdg.destroy()
        if text:
            tk.Label(bar, text=text, bg=HUB, fg=TEXT, font=F, padx=px(8), wraplength=px(360), justify="center").pack(side="left")
        for label, fn, primary in buttons:
            button(bar, label, fn, primary, bg="#2c2740").pack(side="left", padx=px(3))

    # ---------- panel logic ----------
    def target_mb():
        try:
            return float(target_var.get())
        except ValueError:
            return float("nan")

    def set_entry(mb):
        target_var.set(f"{round(mb, 1):g}")

    def set_target(mb):
        sl["pct"] = max(0.1, min(100, mb * MB / os.path.getsize(st["file"]) * 100))
        set_entry(mb)

    def on_target_typed(*_):
        st["target"] = target_var.get()
        if not st["file"]:
            return
        mb, size = target_mb(), os.path.getsize(st["file"])
        if mb > 0:
            sl["pct"] = max(0.1, min(100, mb * MB / size * 100))
        draw_slider()
        pct = mb * MB / size * 100
        pct_lbl.config(text="" if not pct == pct else f"{pct:.1f}%" if pct < 10 else f"{round(pct)}%")
        info = st["info"]
        why = ""
        if not mb > 0:
            why = "Type a size in MB, like 8 or 15."
        elif mb * MB >= size and not st["mute"]:
            why = f"That's not smaller than the original ({size / MB:.1f} MB)."
        elif info and mb < smallest_mb(info[0], info[1], info[3] and not st["mute"]):
            low = math.ceil(smallest_mb(info[0], info[1], info[3] and not st["mute"]) * 10) / 10
            why = f"Too small for {info[0] / 60:.1f} min of {'video' if info[1] else 'audio'}. Try at least {low:g} MB."
        hint.config(text=why or ("⚠ Loss of quality: heavy compression (under 20% of the original) makes the "
                                 "picture and sound noticeably worse." if pct < 20 else ""))
        go_btn.config(state="disabled" if why or st["busy"] else "normal")
        if st["mode"] == "pick":
            highlight(mb)
    target_var.trace_add("write", on_target_typed)
    target.bind("<Return>", lambda e: start())

    def set_fmt(fmt):
        st["fmt"] = fmt
        fmt_menu.select(fmt)
        audio_only = st["info"] and not st["info"][1]
        rec.config(text="Often a bit smaller, but some phones and apps can't play WebM" if fmt == "webm"
                   else "✓ MP4 saves as M4A audio, which plays everywhere" if audio_only else "✓ MP4 plays everywhere")

    def toggle_mute(on=None):
        st["mute"] = (not st["mute"]) if on is None else on
        mute_btn.config(text="🔇 Muted" if st["mute"] else "🔊 Sound on",
                        bg=_mix(PANEL, ACCENT, .3) if st["mute"] else FIELD)
        on_target_typed()

    def default_mb():
        size = os.path.getsize(st["file"])
        under = [mb for mb in PRESETS["mb"] if mb * MB < size * 0.97]
        return under[0] if under and st["unit"] == "mb" else round(size / MB / 2, 1)

    def reset_controls():
        if st["busy"] or not st["file"]:
            return
        toggle_mute(False)
        set_fmt("mp4")
        set_target(default_mb())

    def set_panel_enabled(on):
        for w in (fmt_menu, target, reset_btn, mute_btn):
            w.config(state="normal" if on else "disabled")
        if on and st["info"] and not st["info"][1]:
            mute_btn.config(state="disabled")
        go_btn.config(state="normal" if on else "disabled")
        if on:
            on_target_typed()

    def on_unit(v):
        st["unit"] = v
        if st["mode"] == "pick":
            render()
            file_hub()
    unit_seg = Seg(cv, [("MB", "mb"), ("% of original", "pct")], on_unit, 250)
    unit_id = cv.create_window(px(CX), px(112), window=unit_seg, state="hidden")

    # ---------- the wheel (left) ----------
    def slice_list():
        """(name, target in MB or None, small text) for each slice, for the current unit and file."""
        size = os.path.getsize(st["file"]) if st["file"] else 0
        if st["unit"] == "mb":
            items = [(f"{v:g} MB", v, "already under" if size <= v * MB else "") for v in PRESETS["mb"]]
        else:
            items = [(f"{v}%", size * v / 100 / MB, f"about {size * v / 100 / MB:.1f} MB") for v in PRESETS["pct"]]
        return items + [("Custom", None, "any size")]

    def is_off(mb):
        return st["unit"] == "mb" and mb is not None and os.path.getsize(st["file"]) <= mb * MB

    def pt(rad, deg):   # deg: 0 = top, clockwise
        a = math.radians(deg - 90)
        return px(CX + rad * math.cos(a)), px(CY + rad * math.sin(a))

    def slice_fill(i, hover=False):
        name, mb, _ = slice_list()[i]
        if st["mode"] in ("busy", "done"):
            return _mix(OFF, BG, .3)
        if is_off(mb):
            return OFF
        if mb is not None and abs(mb - target_mb()) < 0.06:
            return STRONG
        return _mix(SLICE, ACCENT, .45) if hover else SLICE

    def highlight(_mb=None):
        for i in range(len(slice_list())):
            cv.itemconfigure(f"s{i}bg", fill=slice_fill(i))

    def render():
        cv.delete("dyn")
        mode, f = st["mode"], st["file"]
        cv.itemconfigure(panel_id, state="hidden" if mode == "idle" else "normal")
        cv.itemconfigure(unit_id, state="hidden" if mode == "idle" else "normal")
        if mode == "idle":
            x0, y0, x1, y1 = px(60), px(140), px(W - 60), px(500)
            cv.create_rectangle(x0, y0, x1, y1, fill=HUB, outline=_mix(HUB, TEXT, .3), dash=(6, 4), tags=("dyn", "drop"))
            cv.create_text(px(W / 2), px(280), text="⬇", fill=ACCENT, font=("Segoe UI", 34), tags=("dyn", "drop"))
            cv.create_text(px(W / 2), px(340), text="Drop a video or audio file", fill=TEXT,
                           font=("Segoe UI Semibold", 14), tags=("dyn", "drop"))
            cv.create_text(px(W / 2), px(368), text="or click to choose one", fill=MUTED, font=F, tags=("dyn", "drop"))
            cv.tag_bind("drop", "<Button-1>", lambda e: choose(filedialog.askopenfilename()))
            return
        size = os.path.getsize(f)
        dim = mode in ("busy", "done")
        cv.create_oval(*box(R + 6), fill=_mix(BG, HUB, .8), outline=LINE, tags="dyn")
        items = slice_list()
        step = 360 / len(items)
        for i, (name, mb, note) in enumerate(items):
            off = is_off(mb)
            tag = f"s{i}"
            # Tk arcs: degrees anticlockwise from 3 o'clock
            cv.create_arc(*box(R), start=90 - (i * step + step / 2), extent=step,
                          style="pieslice", fill=slice_fill(i), outline=LINE, width=1, tags=("dyn", tag, tag + "bg"))
            lx, ly = pt((R + r) / 2 + 6, i * step)
            faint = _mix(TEXT, BG, .6) if dim or off else TEXT
            cv.create_text(lx, ly - px(9), text=name, fill=faint, font=("Segoe UI Semibold", 11), tags=("dyn", tag))
            cv.create_text(lx, ly + px(10), text=note, fill=_mix(MUTED, BG, .5) if dim or off else "#d6d2e4",
                           font=FS, tags=("dyn", tag))
            for ev in ("<Enter>", "<Leave>", "<Button-1>"):
                cv.tag_unbind(tag, ev)
            if not (off or dim):
                cv.tag_bind(tag, "<Enter>", lambda e, i=i: (cv.itemconfigure(f"s{i}bg", fill=slice_fill(i, True)), cv.config(cursor="hand2")))
                cv.tag_bind(tag, "<Leave>", lambda e, i=i: (cv.itemconfigure(f"s{i}bg", fill=slice_fill(i)), cv.config(cursor="")))
                cv.tag_bind(tag, "<Button-1>", lambda e, mb=mb: set_target(mb) if mb else (target.focus_set(), target.select_range(0, "end")))
        cv.create_oval(*box(r), fill=HUB, outline=LINE, tags=("dyn", "hub"))
        if dim:
            cv.create_oval(*box(r - 8), outline="#2a2540", width=px(5), tags="dyn")
            st["ring"] = cv.create_arc(*box(r - 8), start=90, extent=0,
                                       style="arc", outline=GREEN if mode == "done" else ACCENT, width=px(5), tags="dyn")
        cv.tag_bind("hub", "<Button-1>", lambda e: reset() if not st["busy"] else None)

    def hub(lines):
        """lines: (text, colour, font) top to bottom, centred in the hub."""
        cv.delete("hubtext")
        total = sum(fnt[1] * 1.9 for _, _, fnt in lines)
        y = px(CY) - total / 2 * z
        ids = []
        for text, col, fnt in lines:
            y += fnt[1] * 0.95 * z
            ids.append(cv.create_text(px(CX), y, text=text, fill=col, font=fnt, width=px(2 * r - 22),
                                      justify="center", tags=("dyn", "hubtext", "hub")))
            y += fnt[1] * 0.95 * z
        return ids

    def progress(f):
        if st["ring"]:
            cv.itemconfigure(st["ring"], extent=-359.9 * max(0, min(1, f)))
        if st["pct"]:
            cv.itemconfigure(st["pct"], text=f"{round(f * 100)}%")

    def short(name, n=30):
        return name if len(name) <= n else name[:n - 1] + "…"

    def file_hub():
        f = st["file"]
        hub([("SHRINK", MUTED, ("Segoe UI", 8)), (short(os.path.basename(f)), TEXT, ("Segoe UI Semibold", 10)),
             (f"{os.path.getsize(f) / MB:.1f} MB", MUTED, FS)])

    # ---------- flow ----------
    def reset():
        st["result"] = None
        st.update(file=None, info=None, mode="idle", pct=None, ring=None)
        render()
        set_bar("")

    def choose(path):
        if st["busy"] or not path:
            return
        try:
            info = probe(path)
        except ValueError as ex:
            return set_bar(str(ex))
        st.update(file=path, info=info, mode="pick", pct=None, ring=None, result=None)
        orig_lbl.config(text=f"Original size: {os.path.getsize(path) / MB:.1f} MB")
        render()
        file_hub()
        set_panel_enabled(True)
        reset_controls()
        set_bar("Pick a size on the wheel or the slider, then Shrink.")

    def back_to_pick(src):   # same file, keep the slider, format and mute as they were
        st.update(file=src, mode="pick", pct=None, ring=None, result=None)
        render()
        file_hub()
        set_panel_enabled(True)
        set_bar("Change the size or format, then Shrink.")

    def start():
        if st["busy"] or not st["file"] or str(go_btn["state"]) == "disabled":
            return
        src, mb = st["file"], target_mb()
        st.update(busy=True, mode="busy")
        set_panel_enabled(False)
        render()
        st["pct"] = hub([(f"TO {mb:g} MB", MUTED, ("Segoe UI", 8)), ("0%", TEXT, ("Segoe UI Semibold", 20))])[1]
        set_bar("Starting...")
        fmt, mute = st["fmt"], st["mute"]

        def say(text):
            root.after(0, lambda: set_bar(text))

        def work():
            try:
                out, msg = shrink(src, mb, lambda f: root.after(0, progress, f), say, fmt=fmt, mute=mute)
            except Exception as ex:
                out, msg = None, str(ex)
            root.after(0, finish, src, out, msg)
        threading.Thread(target=work, daemon=True).start()

    def finish(src, out, msg):
        st["busy"] = False
        if out:
            st.update(mode="done", pct=None, result=(src, out, msg))
            render()
            progress(1)
            hub([("DONE", MUTED, ("Segoe UI", 8)), (f"{os.path.getsize(out) / MB:.2f} MB", TEXT, ("Segoe UI Semibold", 18)),
                 (f"was {os.path.getsize(src) / MB:.1f} MB", MUTED, FS)])
            set_bar(msg.split(". ")[0] + ".", [
                ("Show in folder", lambda: subprocess.run(["explorer", "/select,", out]), True),
                ("Try another size", lambda: back_to_pick(src), False),
                ("New file", reset, False)])
        else:
            back_to_pick(src)   # back to the wheel, with the reason why
            set_bar(msg, [("Choose another file", reset, False)])

    root.bind("<Escape>", lambda e: reset() if not st["busy"] and st["file"] else None)
    draw_slider()
    render()
    if st["file"]:   # rebuilt after a resize: put the file and settings back
        saved, result, fmt, mute = st["target"], st["result"], st["fmt"], st["mute"]
        st["mode"] = "pick"
        orig_lbl.config(text=f"Original size: {os.path.getsize(st['file']) / MB:.1f} MB")
        render()
        file_hub()
        set_panel_enabled(True)
        set_fmt(fmt)
        toggle_mute(mute)
        target_var.set(saved)
        set_bar("Pick a size on the wheel or the slider, then Shrink.")
        if result:
            set_panel_enabled(False)
            finish(*result)
    return choose


def gui(start_file=None):
    import tkinter as tk
    if os.name == "nt":
        import ctypes   # without this Windows stretches the window as a bitmap, which looks fuzzy
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    root.title("Crunchwheel")
    root.configure(bg=BG)
    icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.png")
    icon = tk.PhotoImage(file=icon_path) if os.path.exists(icon_path) else None
    if icon:
        root.iconphoto(True, icon)

    # start at the usual size for this screen's scaling; the window can only grow from there
    base = min(root.winfo_fpixels("1i") / 96, root.winfo_screenwidth() / 920, root.winfo_screenheight() / 660)
    size = round(900 * base), round(580 * base)
    root.geometry("%dx%d" % size)
    root.minsize(*size)
    cv = tk.Canvas(root, bg=BG, highlightthickness=0)
    cv.pack(fill="both", expand=True)

    st = {"file": None, "info": None, "busy": False, "mode": "idle", "ring": None, "pct": None,
          "mute": False, "target": "", "result": None, "fmt": "mp4", "unit": "mb"}
    ui = {"size": None, "job": None, "choose": None}

    def draw():
        ui["job"] = None
        if st["busy"]:   # don't tear down the progress ring mid-encode; try again shortly
            ui["job"] = root.after(300, draw)
            return
        w, h = ui["size"]
        z = min(w / 900, h / 580)
        ox, oy = round((w - 900 * z) / 2), round((h - 580 * z) / 2)
        for child in cv.winfo_children():
            child.destroy()
        cv.delete("all")
        cv.configure(scrollregion=(-ox, -oy, w - ox, h - oy), cursor="")
        cv.xview_moveto(0)
        cv.yview_moveto(0)
        root.tk.call("tk", "scaling", z * 96 / 72)   # point-size fonts grow with the window
        ui["choose"] = _build(root, cv, z, ox, oy, icon, st)

    def resized(e):
        if (e.width, e.height) != ui["size"]:
            ui["size"] = e.width, e.height
            if ui["job"]:
                root.after_cancel(ui["job"])
            ui["job"] = root.after(80, draw)

    if os.name == "nt":
        enable_file_drop(root, lambda files: ui["choose"](files[0]))   # also shows the window, so the frame exists
        on = ctypes.c_int(1)   # dark title bar on Windows 10/11 (attribute 20 = use immersive dark mode)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(root.wm_frame(), 16)), 20,
                                                   ctypes.byref(on), ctypes.sizeof(on))
    root.update()
    ui["size"] = cv.winfo_width(), cv.winfo_height()
    draw()
    cv.bind("<Configure>", resized)
    if start_file:
        ui["choose"](start_file)
    root.mainloop()


if __name__ == "__main__":
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        msg = "FFmpeg isn't installed or isn't on PATH. See README.md."
        if sys.stdout is None:   # windowed .exe has no console to print to
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, "Crunchwheel", 0x10)
        sys.exit(msg)
    if len(sys.argv) == 3:
        out, msg = shrink(sys.argv[1], float(sys.argv[2]),
                          lambda f: print(f"\r{f:5.0%}", end="", flush=True), print)
        print("\n" + msg + (f"\nSaved: {out}" if out else ""))
    else:
        gui(sys.argv[1] if len(sys.argv) == 2 else None)
