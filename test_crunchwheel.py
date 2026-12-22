"""Shrink small generated clips that used to fail. Needs FFmpeg.

    python test_crunchwheel.py
"""
import os, shutil, subprocess, tempfile

import crunchwheel as c

folder = tempfile.mkdtemp(prefix="crunchwheel-test-")
c.downloads_dir = lambda: folder   # keep test files out of the real Downloads


def clip(name, size, *extra):
    path = os.path.join(folder, name)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    f"testsrc2=s=1000x1000:d=3,format=yuv444p,noise=alls=12:allf=t,crop={size}:exact=1", "-f", "lavfi", "-i",
                    "sine=d=3", "-c:v", "libx264", "-crf", "12", *extra, path], check=True)
    return path


try:
    clips = [clip("title.mp4", "640:360", "-metadata", "title=\u4f60\u597d \u00c1\u0141"),
             clip("wide.mkv", "853:479"), clip("tall.mkv", "479:853")]
    for src in clips:
        for fmt in ("mp4", "webm"):
            for gpu in (False, True):   # without a GPU encoder, then with whatever this PC has
                c._gpu.clear()
                if not gpu:
                    c._gpu.update(h264=None, vp9=None)
                target = 0.4   # MB, about 1 Mbps
                out, msg = c.shrink(src, target, fmt=fmt)
                assert out and os.path.getsize(out) <= target * c.MB, (src, fmt, gpu, msg)
                assert c.probe(out)[1:] == (True, min(c.probe(src)[2] // 2 * 2, 480), True), c.probe(out)
                print("ok", os.path.basename(src), fmt, "GPU allowed" if gpu else "CPU")
    # an encode that fails must not leave a broken file behind
    real = c.run_ffmpeg
    def fail(args, *rest):
        real(args, *rest)
        if args[-1].startswith(folder):
            raise RuntimeError("made to fail")
    c.run_ffmpeg = fail
    for src in (clips[0], clip("tone.mkv", "640:360", "-vn", "-c:a", "pcm_s16le")):
        before = sorted(os.listdir(folder))
        try:
            c.shrink(src, 0.1 if "tone" in src else 0.4)
            assert False, "should have failed"
        except RuntimeError:
            pass
        assert sorted(os.listdir(folder)) == before, os.listdir(folder)
        print("ok", os.path.basename(src), "failed encode leaves nothing behind")
finally:
    shutil.rmtree(folder, ignore_errors=True)
